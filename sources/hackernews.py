"""Async Hacker News fetcher via public Algolia HN API."""

from __future__ import annotations

import asyncio
import re

import httpx

from config import REQUEST_TIMEOUT, USER_AGENT
from sources.models import (
    JobListing,
    clean_text,
    extract_budget,
    extract_email,
    make_stable_id,
)

HN_STORY_SEARCH_URL = "https://hn.algolia.com/api/v1/search_by_date"
HN_URL_RE = re.compile(r"https?://[^\s<>\"')]+", re.IGNORECASE)

REMOTE_HINT_RE = re.compile(
    r"\b(remote|worldwide|anywhere|global|distributed|async)\b",
    re.IGNORECASE,
)
DEV_STACK_RE = re.compile(
    r"\b("
    r"react|next\.?js|typescript|javascript|python|laravel|php|mysql|postgres|rust|kotlin|"
    r"flutter|dart|full[\s-]?stack|fullstack|frontend|front-end|backend|back-end|"
    r"software\s+engineer|web\s+dev(?:eloper)?|tailwind|node\.?js|api|webgl|android|llm|ui/ux"
    r")\b",
    re.IGNORECASE,
)


def _extract_hn_title(clean_comment: str) -> str:
    first_line = clean_comment.splitlines()[0].strip() if clean_comment else ""
    if len(first_line) > 150:
        first_line = first_line[:147].rstrip() + "..."
    return first_line or "Hacker News — Who is Hiring?"


def _extract_apply_url(clean_comment: str, item_url: str) -> str:
    for match in HN_URL_RE.finditer(clean_comment):
        candidate = match.group(0).rstrip(".,;:")
        if "news.ycombinator.com" in candidate.lower():
            continue
        return candidate
    return item_url


async def _fetch_who_is_hiring(client: httpx.AsyncClient, headers: dict[str, str]) -> list[JobListing]:
    jobs: list[JobListing] = []
    try:
        story_resp = await client.get(
            HN_STORY_SEARCH_URL,
            params={"query": '"Ask HN: Who is hiring"', "tags": "story", "hitsPerPage": 5},
            headers=headers,
            timeout=REQUEST_TIMEOUT,
        )
        story_resp.raise_for_status()
        stories = story_resp.json().get("hits") or []
    except Exception as exc:
        print(f"[WARN] Hacker News story search failed: {exc}")
        return jobs

    target_story = next(
        (st for st in stories if "who is hiring" in str(st.get("title") or "").lower()),
        None,
    )
    if not target_story or not target_story.get("objectID"):
        return jobs

    story_id = str(target_story["objectID"])
    try:
        comments_resp = await client.get(
            HN_STORY_SEARCH_URL,
            params={"tags": f"comment,story_{story_id}", "hitsPerPage": 150},
            headers=headers,
            timeout=REQUEST_TIMEOUT,
        )
        comments_resp.raise_for_status()
        hits = comments_resp.json().get("hits") or []
    except Exception as exc:
        print(f"[WARN] Hacker News comments fetch failed: {exc}")
        return jobs

    story_id_int = int(story_id) if story_id.isdigit() else None
    for hit in hits:
        if not isinstance(hit, dict):
            continue
        parent_id = hit.get("parent_id")
        if story_id_int is not None and parent_id not in (story_id_int, story_id):
            continue

        raw_html = str(hit.get("comment_text") or "")
        desc = clean_text(raw_html)
        if not desc or len(desc) < 40:
            continue
        if not REMOTE_HINT_RE.search(desc) or not DEV_STACK_RE.search(desc):
            continue

        comment_id = str(hit.get("objectID") or "").strip()
        item_url = (
            f"https://news.ycombinator.com/item?id={comment_id}"
            if comment_id
            else f"https://news.ycombinator.com/item?id={story_id}"
        )
        email = extract_email(desc)
        contact_method = "email" if email else "direct_apply"
        apply_url = f"mailto:{email}" if email else _extract_apply_url(desc, item_url)

        jobs.append(
            JobListing(
                id=make_stable_id("hn", comment_id or desc[:80]),
                title=_extract_hn_title(desc),
                source="Hacker News",
                url=item_url,
                apply_url=apply_url,
                description=desc,
                published=str(hit.get("created_at") or "").strip(),
                author=str(hit.get("author") or "").strip(),
                contact_method=contact_method,
                extracted_email=email,
                budget=extract_budget(desc),
                tags=["HN", "Who is Hiring"],
            )
        )
        if len(jobs) >= 30:
            break
    return jobs


async def _fetch_hn_is_hiring_posts(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> list[JobListing]:
    """Fetch standalone 'is hiring' HN job posts (YC startup direct postings)."""
    jobs: list[JobListing] = []
    try:
        resp = await client.get(
            HN_STORY_SEARCH_URL,
            params={"query": "is hiring", "tags": "job", "hitsPerPage": 15},
            headers=headers,
            timeout=REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        hits = resp.json().get("hits") or []
    except Exception:
        return jobs

    for hit in hits:
        if not isinstance(hit, dict):
            continue
        title = clean_text(str(hit.get("title") or ""), max_chars=220)
        story_text = clean_text(str(hit.get("story_text") or ""))
        item_url = str(hit.get("url") or "").strip() or (
            f"https://news.ycombinator.com/item?id={hit.get('objectID')}"
        )
        combined = f"{title}\n{story_text}"
        if not title or not DEV_STACK_RE.search(combined):
            continue
        email = extract_email(combined)
        jobs.append(
            JobListing(
                id=make_stable_id("hn_job", str(hit.get("objectID") or item_url)),
                title=title,
                source="Hacker News Jobs",
                url=f"https://news.ycombinator.com/item?id={hit.get('objectID')}",
                apply_url=f"mailto:{email}" if email else item_url,
                description=story_text or title,
                published=str(hit.get("created_at") or "").strip(),
                author=str(hit.get("author") or "").strip(),
                contact_method="email" if email else "direct_apply",
                extracted_email=email,
                budget=extract_budget(combined),
                tags=["HN", "Startup"],
            )
        )
    return jobs


async def fetch_hackernews_jobs(client: httpx.AsyncClient) -> list[JobListing]:
    """Fetch remote developer jobs across Hacker News threads and startup posts."""
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    thread_jobs, post_jobs = await asyncio.gather(
        _fetch_who_is_hiring(client, headers),
        _fetch_hn_is_hiring_posts(client, headers),
        return_exceptions=True,
    )
    merged: list[JobListing] = []
    seen: set[str] = set()
    for batch in (thread_jobs, post_jobs):
        if not isinstance(batch, list):
            continue
        for job in batch:
            if job.id not in seen:
                seen.add(job.id)
                merged.append(job)
    return merged
