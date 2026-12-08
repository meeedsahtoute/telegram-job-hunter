"""Async Reddit direct-client fetcher with anti-429 ETag caching & polite jitter."""

from __future__ import annotations

import asyncio
import random
import re
import xml.etree.ElementTree as ET
from urllib.parse import quote_plus

import httpx

from config import REQUEST_TIMEOUT, ROTATING_USER_AGENTS
from sources.models import (
    JobListing,
    clean_text,
    extract_budget,
    extract_email,
    make_stable_id,
)

STRICT_HIRING_SUBS = frozenset({"forhire", "freelance_forhire", "hiring", "jobs4bitcoins"})
TARGET_SUBREDDITS: tuple[str, ...] = (
    "forhire",
    "freelance_forhire",
    "hiring",
    "remotejs",
    "Jobs4Bitcoins",
    "laravel",
    "nextjs",
)
SUBREDDIT_RSS_FEEDS: tuple[tuple[str, str], ...] = tuple(
    (sub, f"https://www.reddit.com/r/{sub}/new/.rss") for sub in TARGET_SUBREDDITS
)

# In-memory ETag / Last-Modified cache across periodic bot scans
_FEED_CACHE: dict[str, dict[str, object]] = {}

FOR_HIRE_RE = re.compile(
    r"\[\s*for\s*hire\s*\]|\bfor\s+hire\b|\[\s*offer(?:ing)?\s*\]",
    re.IGNORECASE,
)
HIRING_TAG_RE = re.compile(
    r"\[\s*hiring\s*\]|\[\s*task\s*\]|\bhiring\b|"
    r"\blooking\s+(?:for|to\s+hire)\b|\bneed\s+(?:a\s+)?(?:dev|developer|freelancer|engineer)\b",
    re.IGNORECASE,
)
HIRING_CONTEXT_RE = re.compile(
    r"\[\s*hiring\s*\]|\bhiring\b|\blooking\s+to\s+hire\b|\bpaid\s+(?:gig|project|task|work)\b|"
    r"\bseeking\s+(?:a\s+)?(?:freelance|full[\s-]?stack|laravel|next\.?js|react|developer|engineer)\b",
    re.IGNORECASE,
)


def _is_valid_client_post(title: str, body: str, subreddit: str) -> bool:
    if not title:
        return False
    if FOR_HIRE_RE.search(title):
        return False
    body_head = body[:250].lower()
    if "[for hire]" in body_head or "i am available for hire" in body_head:
        return False

    if subreddit.lower() in STRICT_HIRING_SUBS:
        return bool(HIRING_TAG_RE.search(title))
    return bool(HIRING_CONTEXT_RE.search(f"{title}\n{body[:500]}"))


def _build_reddit_pm_url(author: str, title: str) -> str:
    clean_subject = re.sub(r"^\s*\[[^\]]+\]\s*", "", title).strip()[:90]
    subject = quote_plus(f"Re: {clean_subject or 'Your project post'}")
    return f"https://www.reddit.com/message/compose/?to={quote_plus(author)}&subject={subject}"


def _local_tag(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _parse_atom_entries(
    xml_text: str, default_subreddit: str = "forhire"
) -> list[JobListing]:
    listings: list[JobListing] = []
    root = ET.fromstring(xml_text)
    for entry in root:
        if _local_tag(entry.tag) != "entry":
            continue

        title = ""
        post_url = ""
        raw_content = ""
        published = ""
        author = ""
        raw_id = ""
        subreddit = default_subreddit

        for child in entry:
            tag = _local_tag(child.tag)
            if tag == "title" and child.text:
                title = clean_text(child.text, max_chars=280)
            elif tag == "id" and child.text:
                raw_id = child.text.strip()
            elif tag == "link":
                href = (child.attrib.get("href") or "").strip()
                if href and (child.attrib.get("rel", "alternate") == "alternate" or not post_url):
                    post_url = href
            elif tag in ("content", "summary") and child.text:
                raw_content = child.text
            elif tag in ("published", "updated") and child.text and not published:
                published = child.text.strip()
            elif tag == "category":
                term = (child.attrib.get("term") or "").strip()
                if term:
                    subreddit = term
            elif tag == "author":
                for sub in child:
                    if _local_tag(sub.tag) == "name" and sub.text:
                        author = sub.text.strip().lstrip("/").removeprefix("u/")

        if not author or author in {"[deleted]", "AutoModerator"}:
            continue

        selftext = clean_text(raw_content)
        if not _is_valid_client_post(title, selftext, subreddit):
            continue

        email = extract_email(f"{title}\n{selftext}")
        pm_url = _build_reddit_pm_url(author, title)
        listings.append(
            JobListing(
                id=make_stable_id("reddit", f"{subreddit}:{raw_id or post_url or title}"),
                title=title,
                source=f"Reddit r/{subreddit}",
                url=post_url,
                apply_url=pm_url,
                description=selftext or title,
                published=published,
                author=f"u/{author}",
                contact_method="reddit_dm",
                extracted_email=email,
                budget=extract_budget(f"{title}\n{selftext}"),
                tags=[f"r/{subreddit}"],
            )
        )
    return listings


async def _fetch_single_subreddit(
    client: httpx.AsyncClient, subreddit: str, rss_url: str, ua: str
) -> tuple[list[JobListing], str | None]:
    """Fetch one subreddit RSS feed with ETag caching, rotating UA, and polite 429 handling."""
    headers: dict[str, str] = {
        "User-Agent": ua,
        "Accept": "application/atom+xml, application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    cached = _FEED_CACHE.get(rss_url)
    if cached:
        if cached.get("etag"):
            headers["If-None-Match"] = str(cached["etag"])
        if cached.get("last_modified"):
            headers["If-Modified-Since"] = str(cached["last_modified"])

    for candidate_url in (rss_url, f"https://www.reddit.com/r/{subreddit}/new.rss"):
        try:
            resp = await client.get(candidate_url, headers=headers, timeout=REQUEST_TIMEOUT)
            if resp.status_code == 304 and cached:
                cached_items = cached.get("items")
                if isinstance(cached_items, list):
                    return list(cached_items), None

            if resp.status_code == 429:
                reset_hdr = resp.headers.get("retry-after") or resp.headers.get("x-ratelimit-reset") or "3"
                try:
                    wait_s = min(max(float(reset_hdr), 1.2), 6.0)
                except ValueError:
                    wait_s = 2.5
                await asyncio.sleep(wait_s)
                resp = await client.get(candidate_url, headers=headers, timeout=REQUEST_TIMEOUT)

            if resp.status_code == 200:
                items = _parse_atom_entries(resp.text, default_subreddit=subreddit)
                _FEED_CACHE[rss_url] = {
                    "etag": resp.headers.get("etag") or "",
                    "last_modified": resp.headers.get("last-modified") or "",
                    "items": items,
                }
                return items, None

            if resp.status_code == 429:
                return [], f"HTTP 429 ({candidate_url})"
        except Exception as exc:
            return [], str(exc)

    return [], f"No RSS feed available for r/{subreddit}"


async def fetch_reddit_jobs(client: httpx.AsyncClient) -> list[JobListing]:
    """Fetch [Hiring] direct-client posts across per-subreddit RSS feeds."""
    all_listings: list[JobListing] = []
    seen_ids: set[str] = set()
    failures: list[str] = []

    for idx, (subreddit, rss_url) in enumerate(SUBREDDIT_RSS_FEEDS):
        if idx > 0:
            await asyncio.sleep(random.uniform(0.75, 1.35))
        ua = ROTATING_USER_AGENTS[idx % len(ROTATING_USER_AGENTS)]
        items, err = await _fetch_single_subreddit(client, subreddit, rss_url, ua)
        if err:
            failures.append(f"r/{subreddit}: {err}")
            if "429" in err and idx >= 2 and not all_listings:
                # Stop hammering remaining subs cleanly when IP bucket is throttled
                break
            continue
        for item in items:
            if item.id not in seen_ids:
                seen_ids.add(item.id)
                all_listings.append(item)

    if failures and not all_listings:
        print(f"[WARN] Reddit RSS throttled/unavailable ({failures[0]})")
    elif failures:
        print(f"[WARN] Partial Reddit RSS warnings ({failures[0]})")

    return all_listings
