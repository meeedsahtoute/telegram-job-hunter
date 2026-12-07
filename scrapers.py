"""Multi-source scrapers for freelance gigs and remote developer jobs."""

from __future__ import annotations

import hashlib
import html
import re
import time
import xml.etree.ElementTree as ET
from typing import Any

import requests

from config import MAX_DESCRIPTION_CHARS, REQUEST_TIMEOUT, USER_AGENT

REDDIT_FEEDS = (
    ("Reddit r/forhire", "https://www.reddit.com/r/forhire/new/.rss", False),
    (
        "Reddit r/freelance_forhire",
        "https://www.reddit.com/r/freelance_forhire/new/.rss",
        False,
    ),
    ("Reddit r/slavelabour", "https://www.reddit.com/r/slavelabour/new/.rss", True),
)

REMOTEOK_API_URL = "https://remoteok.com/api"
REMOTIVE_API_URL = "https://remotive.com/api/remote-jobs?category=software-dev&limit=20"
WWR_RSS_URL = "https://weworkremotely.com/categories/remote-programming-jobs.rss"

SLAVELABOUR_DEV_RE = re.compile(
    r"\b("
    r"web|website|webapp|frontend|front-end|backend|back-end|full[\s-]?stack|"
    r"dev|developer|coding|code|script|scripts|scripting|python|javascript|"
    r"typescript|react|next\.?js|tailwind|html|css|php|laravel|mysql|prisma|"
    r"api|scrape|scraper|scraping|automation|automate|bot|bug|fix|landing\s*page|"
    r"wordpress|shopify|node\.?js|rust|sql|database|dashboard|ui|responsive"
    r")\b",
    re.IGNORECASE,
)

REMOTEOK_DEV_RE = re.compile(
    r"\b("
    r"dev|developer|software|engineer|engineering|frontend|front-end|backend|"
    r"back-end|full[\s-]?stack|web|react|next\.?js|typescript|javascript|"
    r"python|php|laravel|rust|node|api|sql|mysql|prisma|html|css|tailwind|"
    r"ui|junior|programming|programmer|code"
    r")\b",
    re.IGNORECASE,
)

HTML_TAG_RE = re.compile(r"<[^>]+>")
WHITESPACE_RE = re.compile(r"\s+")


def _headers() -> dict[str, str]:
    return {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, application/rss+xml, application/atom+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    }


def clean_text(raw: str | None, max_chars: int = MAX_DESCRIPTION_CHARS) -> str:
    """Strip HTML, decode entities, collapse whitespace, and trim length."""
    if not raw:
        return ""
    text = html.unescape(raw)
    text = re.sub(r"<(br|p|div|li|tr|h[1-6])\b[^>]*>", "\n", text, flags=re.IGNORECASE)
    text = HTML_TAG_RE.sub(" ", text)
    text = html.unescape(text)
    lines = [WHITESPACE_RE.sub(" ", line).strip() for line in text.splitlines()]
    cleaned = "\n".join(line for line in lines if line)
    if len(cleaned) > max_chars:
        return cleaned[: max_chars - 3].rstrip() + "..."
    return cleaned


def _stable_id(prefix: str, raw_id: str) -> str:
    value = raw_id.strip()
    if len(value) > 120 or any(ch.isspace() for ch in value):
        value = hashlib.sha256(value.encode("utf-8")).hexdigest()[:24]
    return f"{prefix}:{value}"


def _local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1] if "}" in tag else tag


def _child_text(element: ET.Element, *names: str) -> str:
    wanted = set(names)
    for child in element:
        if _local_name(child.tag) in wanted and child.text:
            return child.text.strip()
    return ""


def _atom_link(entry: ET.Element) -> str:
    fallback = ""
    for child in entry:
        if _local_name(child.tag) == "link":
            href = (child.attrib.get("href") or "").strip()
            rel = (child.attrib.get("rel") or "alternate").strip()
            if href:
                if rel == "alternate":
                    return href
                if not fallback:
                    fallback = href
            elif child.text and not fallback:
                fallback = child.text.strip()
    return fallback


def _parse_feed_entries(xml_text: str) -> list[dict[str, str]]:
    """Parse both Atom and RSS 2.0 XML feeds into raw entry dicts."""
    root = ET.fromstring(xml_text)
    entries: list[dict[str, str]] = []

    root_name = _local_name(root.tag).lower()
    if root_name == "feed":
        for child in root:
            if _local_name(child.tag) != "entry":
                continue
            entries.append(
                {
                    "id": _child_text(child, "id"),
                    "title": _child_text(child, "title"),
                    "url": _atom_link(child),
                    "description": _child_text(child, "content", "summary"),
                    "published": _child_text(child, "published", "updated"),
                }
            )
        return entries

    # RSS 2.0: <rss><channel><item>
    for item in root.iter():
        if _local_name(item.tag) != "item":
            continue
        entries.append(
            {
                "id": _child_text(item, "guid", "id", "link"),
                "title": _child_text(item, "title"),
                "url": _child_text(item, "link"),
                "description": _child_text(item, "encoded", "description"),
                "published": _child_text(item, "pubDate", "published", "updated"),
            }
        )
    return entries


def _is_reddit_match(title: str, description: str, is_slavelabour: bool) -> bool:
    lower_title = title.lower()
    if is_slavelabour:
        if "[task]" not in lower_title or "[offer]" in lower_title:
            return False
        combined = f"{title} {description}"
        return bool(SLAVELABOUR_DEV_RE.search(combined))

    if "[for hire]" in lower_title:
        return False
    return "[hiring]" in lower_title


def scrape_reddit_rss() -> list[dict[str, str]]:
    """Fetch and filter [Hiring] / [Task] dev posts from target Reddit RSS feeds."""
    jobs: list[dict[str, str]] = []
    for idx, (source_name, url, is_slavelabour) in enumerate(REDDIT_FEEDS):
        if idx > 0:
            time.sleep(1.0)
        try:
            resp = requests.get(url, headers=_headers(), timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
            raw_entries = _parse_feed_entries(resp.text)
            for entry in raw_entries:
                title = clean_text(entry.get("title"), max_chars=300)
                description = clean_text(entry.get("description"))
                if not title or not _is_reddit_match(title, description, is_slavelabour):
                    continue
                item_url = entry.get("url", "").strip()
                raw_id = entry.get("id") or item_url or title
                jobs.append(
                    {
                        "id": _stable_id("reddit", raw_id),
                        "title": title,
                        "source": source_name,
                        "url": item_url,
                        "description": description,
                        "published": entry.get("published", "").strip(),
                    }
                )
        except Exception as exc:
            print(f"[WARN] {source_name} scrape failed: {exc}")
    return jobs


def scrape_remoteok() -> list[dict[str, str]]:
    """Fetch latest dev jobs from RemoteOK JSON API (skipping index 0 metadata)."""
    jobs: list[dict[str, str]] = []
    try:
        resp = requests.get(
            REMOTEOK_API_URL, headers=_headers(), timeout=REQUEST_TIMEOUT
        )
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, list) or len(payload) <= 1:
            return jobs

        for item in payload[1:]:
            if not isinstance(item, dict):
                continue
            position = str(item.get("position") or "").strip()
            if not position:
                continue

            tags = item.get("tags") or []
            tags_str = " ".join(str(tag) for tag in tags if tag)
            company = str(item.get("company") or "").strip()
            if not REMOTEOK_DEV_RE.search(f"{position} {tags_str}"):
                continue

            salary_min = item.get("salary_min")
            salary_max = item.get("salary_max")
            salary_note = ""
            if salary_min or salary_max:
                salary_note = f"Salary range: ${salary_min or '?'} - ${salary_max or '?'}\n"

            raw_desc = str(item.get("description") or "")
            meta_prefix = f"Company: {company}\n" if company else ""
            if tags_str:
                meta_prefix += f"Tags: {tags_str}\n"
            meta_prefix += salary_note

            description = clean_text(f"{meta_prefix}\n{raw_desc}")
            item_url = str(item.get("url") or item.get("apply_url") or "").strip()
            raw_id = str(item.get("id") or item.get("slug") or item_url or position)
            title = f"{position} - {company}" if company else position

            jobs.append(
                {
                    "id": _stable_id("remoteok", raw_id),
                    "title": title,
                    "source": "RemoteOK",
                    "url": item_url,
                    "description": description,
                    "published": str(item.get("date") or "").strip(),
                }
            )
            if len(jobs) >= 20:
                break
    except Exception as exc:
        print(f"[WARN] RemoteOK scrape failed: {exc}")
    return jobs


def scrape_remotive() -> list[dict[str, str]]:
    """Fetch latest software-dev jobs from Remotive JSON API."""
    jobs: list[dict[str, str]] = []
    try:
        resp = requests.get(
            REMOTIVE_API_URL, headers=_headers(), timeout=REQUEST_TIMEOUT
        )
        resp.raise_for_status()
        payload: dict[str, Any] = resp.json()
        raw_jobs = payload.get("jobs") or []
        for item in raw_jobs[:20]:
            if not isinstance(item, dict):
                continue
            title_part = str(item.get("title") or "").strip()
            company = str(item.get("company_name") or "").strip()
            if not title_part:
                continue

            salary = str(item.get("salary") or "").strip()
            tags = item.get("tags") or []
            tags_str = ", ".join(str(t) for t in tags if t)
            prefix = ""
            if company:
                prefix += f"Company: {company}\n"
            if salary:
                prefix += f"Salary: {salary}\n"
            if tags_str:
                prefix += f"Tags: {tags_str}\n"

            description = clean_text(f"{prefix}\n{item.get('description') or ''}")
            item_url = str(item.get("url") or "").strip()
            raw_id = str(item.get("id") or item_url or title_part)
            title = f"{title_part} - {company}" if company else title_part

            jobs.append(
                {
                    "id": _stable_id("remotive", raw_id),
                    "title": title,
                    "source": "Remotive",
                    "url": item_url,
                    "description": description,
                    "published": str(item.get("publication_date") or "").strip(),
                }
            )
    except Exception as exc:
        print(f"[WARN] Remotive scrape failed: {exc}")
    return jobs


def scrape_weworkremotely() -> list[dict[str, str]]:
    """Fetch remote programming jobs from We Work Remotely RSS."""
    jobs: list[dict[str, str]] = []
    try:
        resp = requests.get(WWR_RSS_URL, headers=_headers(), timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        raw_entries = _parse_feed_entries(resp.text)
        for entry in raw_entries[:25]:
            title = clean_text(entry.get("title"), max_chars=300)
            if not title:
                continue
            item_url = entry.get("url", "").strip()
            raw_id = entry.get("id") or item_url or title
            jobs.append(
                {
                    "id": _stable_id("wwr", raw_id),
                    "title": title,
                    "source": "We Work Remotely",
                    "url": item_url,
                    "description": clean_text(entry.get("description")),
                    "published": entry.get("published", "").strip(),
                }
            )
    except Exception as exc:
        print(f"[WARN] We Work Remotely scrape failed: {exc}")
    return jobs


def scrape_all() -> list[dict[str, str]]:
    """Run all scrapers independently and return normalized listings."""
    listings: list[dict[str, str]] = []
    listings.extend(scrape_reddit_rss())
    listings.extend(scrape_remoteok())
    listings.extend(scrape_remotive())
    listings.extend(scrape_weworkremotely())
    return listings
