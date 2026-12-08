"""Async Reddit direct-client fetcher using individual per-subreddit RSS feeds."""

from __future__ import annotations

import asyncio
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from urllib.parse import quote_plus

import httpx

from config import REDDIT_USER_AGENT, REQUEST_TIMEOUT
from sources.models import (
    JobListing,
    clean_text,
    extract_budget,
    extract_email,
    make_stable_id,
)

# Subreddits requiring explicit [Hiring] / hiring-intent tag vs remote dev board posts
STRICT_HIRING_SUBS = frozenset({"forhire", "freelance_forhire", "hiring", "jobs4bitcoins"})
TARGET_SUBREDDITS: tuple[str, ...] = (
    "forhire",
    "freelance_forhire",
    "hiring",
    "remotejs",
    "Jobs4Bitcoins",
)
SUBREDDIT_RSS_FEEDS: tuple[tuple[str, str], ...] = tuple(
    (sub, f"https://www.reddit.com/r/{sub}/new/.rss") for sub in TARGET_SUBREDDITS
)
BROWSER_RSS_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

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


def _parse_json_entries(payload: dict) -> list[JobListing]:
    listings: list[JobListing] = []
    for child in payload.get("data", {}).get("children", []):
        if not isinstance(child, dict):
            continue
        post = child.get("data") or {}
        if not isinstance(post, dict):
            continue

        subreddit = str(post.get("subreddit") or "forhire").strip()
        title = clean_text(str(post.get("title") or ""), max_chars=280)
        selftext = clean_text(str(post.get("selftext") or ""))
        author = str(post.get("author") or "").strip()

        if not author or author in {"[deleted]", "AutoModerator"}:
            continue
        if not _is_valid_client_post(title, selftext, subreddit):
            continue

        permalink = str(post.get("permalink") or "").strip()
        post_url = (
            f"https://www.reddit.com{permalink}"
            if permalink.startswith("/")
            else str(post.get("url") or "").strip()
        )
        external_url = str(post.get("url") or "").strip()
        combined_desc = selftext
        if external_url and "reddit.com" not in external_url.lower():
            combined_desc = f"{selftext}\nExternal link: {external_url}".strip()

        email = extract_email(f"{title}\n{combined_desc}")
        pm_url = _build_reddit_pm_url(author, title)
        created_utc = post.get("created_utc")
        published = ""
        if isinstance(created_utc, (int, float)) and created_utc > 0:
            published = datetime.fromtimestamp(created_utc, tz=timezone.utc).isoformat()

        raw_id = str(post.get("id") or post_url or title)
        listings.append(
            JobListing(
                id=make_stable_id("reddit", f"{subreddit}:{raw_id}"),
                title=title,
                source=f"Reddit r/{subreddit}",
                url=post_url,
                apply_url=pm_url,
                description=combined_desc or title,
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
    client: httpx.AsyncClient, subreddit: str, primary_rss_url: str
) -> tuple[list[JobListing], str | None]:
    """Fetch one subreddit RSS feed with realistic headers and polite 429 retry."""
    rss_headers = {
        "User-Agent": BROWSER_RSS_USER_AGENT,
        "Accept": "application/atom+xml, application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }
    json_headers = {
        "User-Agent": REDDIT_USER_AGENT,
        "Accept": "application/json",
    }

    candidates = [
        ("rss", primary_rss_url, rss_headers),
        ("rss", f"https://www.reddit.com/r/{subreddit}/new.rss", rss_headers),
        ("json", f"https://www.reddit.com/r/{subreddit}/new.json?limit=25&raw_json=1", json_headers),
    ]

    last_error: str | None = None
    for kind, url, headers in candidates:
        try:
            resp = await client.get(url, headers=headers, timeout=REQUEST_TIMEOUT)
            if resp.status_code == 429:
                reset_hdr = resp.headers.get("retry-after") or resp.headers.get("x-ratelimit-reset") or "3"
                try:
                    wait_s = min(max(float(reset_hdr), 1.5), 10.0)
                except ValueError:
                    wait_s = 3.0
                await asyncio.sleep(wait_s)
                resp = await client.get(url, headers=headers, timeout=REQUEST_TIMEOUT)

            if resp.status_code == 200:
                if kind == "rss":
                    return _parse_atom_entries(resp.text, default_subreddit=subreddit), None
                return _parse_json_entries(resp.json()), None

            last_error = f"HTTP {resp.status_code} ({url})"
            if resp.status_code == 429:
                # Avoid hammering subsequent endpoints for the same subreddit while rate-limited
                break
        except Exception as exc:
            last_error = str(exc)

    return [], last_error


async def fetch_reddit_jobs(client: httpx.AsyncClient) -> list[JobListing]:
    """Fetch [Hiring] direct-client posts across individual per-subreddit RSS feeds."""
    all_listings: list[JobListing] = []
    seen_ids: set[str] = set()
    failures: list[str] = []

    for idx, (subreddit, rss_url) in enumerate(SUBREDDIT_RSS_FEEDS):
        if idx > 0:
            await asyncio.sleep(1.1)
        items, err = await _fetch_single_subreddit(client, subreddit, rss_url)
        if err:
            failures.append(f"r/{subreddit}: {err}")
            continue
        for item in items:
            if item.id not in seen_ids:
                seen_ids.add(item.id)
                all_listings.append(item)

    if failures and not all_listings:
        print(f"[WARN] Reddit RSS fetch returned no items ({'; '.join(failures[:3])})")
    elif failures:
        print(f"[WARN] Partial Reddit RSS warnings ({'; '.join(failures[:2])})")

    return all_listings
