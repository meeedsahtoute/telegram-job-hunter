"""Async Hacker News 'Who is Hiring?' fetcher via Algolia HN API."""

from __future__ import annotations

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
    r"react|next\.?js|typescript|javascript|python|laravel|php|mysql|rust|kotlin|"
    r"full[\s-]?stack|fullstack|frontend|front-end|backend|back-end|software\s+engineer|"
    r"web\s+dev(?:eloper)?|tailwind|node\.?js|api|webgl|android"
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
        lower = candidate.lower()
        if "news.ycombinator.com" in lower:
            continue
        return candidate
    return item_url


async def fetch_hackernews_jobs(client: httpx.AsyncClient) -> list[JobListing]:
    """Fetch remote developer posts from the latest 'Ask HN: Who is hiring?' thread."""
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    jobs: list[JobListing] = []

    try:
        story_resp = await client.get(
            HN_STORY_SEARCH_URL,
            params={
                "query": '"Ask HN: Who is hiring"',
                "tags": "story",
                "hitsPerPage": 6,
            },
            headers=headers,
            timeout=REQUEST_TIMEOUT,
        )
        story_resp.raise_for_status()
        stories = story_resp.json().get("hits") or []
    except Exception as exc:
        print(f"[WARN] Hacker News story search failed: {exc}")
        return jobs

    target_story = None
    for st in stories:
        title = str(st.get("title") or "")
        if "who is hiring" in title.lower():
            target_story = st
            break

    if not target_story:
        return jobs

    story_id = target_story.get("objectID")
    if not story_id:
        return jobs

    try:
        comments_resp = await client.get(
            HN_STORY_SEARCH_URL,
            params={
                "tags": f"comment,story_{story_id}",
                "hitsPerPage": 140,
            },
            headers=headers,
            timeout=REQUEST_TIMEOUT,
        )
        comments_resp.raise_for_status()
        hits = comments_resp.json().get("hits") or []
    except Exception as exc:
        print(f"[WARN] Hacker News comments fetch failed: {exc}")
        return jobs

    story_id_int = int(story_id) if str(story_id).isdigit() else None

    for hit in hits:
        if not isinstance(hit, dict):
            continue
        # Top-level comments in "Who is hiring" are actual job postings
        parent_id = hit.get("parent_id")
        if story_id_int is not None and parent_id not in (story_id_int, str(story_id)):
            continue

        raw_html = str(hit.get("comment_text") or "")
        if not raw_html:
            continue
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
