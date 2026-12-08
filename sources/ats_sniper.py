"""Direct ATS Company Sniper: unauthenticated Greenhouse, Lever & Ashby JSON boards."""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timezone
from typing import Any

import httpx

from config import ATS_TIMEOUT, USER_AGENT
from sources.models import (
    JobListing,
    clean_text,
    extract_budget,
    extract_email,
    make_stable_id,
)

# Verified active remote-friendly tech company slugs (~40 companies)
GREENHOUSE_SLUGS: tuple[str, ...] = (
    "vercel",
    "cloudflare",
    "gitlab",
    "canonical",
    "planetscale",
    "tailscale",
    "grafanalabs",
    "datadog",
    "figma",
    "airtable",
    "netlify",
    "mongodb",
    "cockroachlabs",
    "fastly",
    "brex",
    "discord",
    "reddit",
    "coinbase",
    "twilio",
    "scaleai",
)

LEVER_SLUGS: tuple[str, ...] = (
    "neon",
    "outreach",
    "spotify",
    "binance",
    "veeva",
    "palantir",
)

ASHBY_SLUGS: tuple[str, ...] = (
    "linear",
    "replit",
    "posthog",
    "modal",
    "vanta",
    "supabase",
    "elevenlabs",
    "perplexity",
    "resend",
    "clerk",
    "mintlify",
    "ashby",
    "cohere",
    "deepgram",
)

DEV_TITLE_RE = re.compile(
    r"\b("
    r"software|developer|engineer|full[\s-]?stack|fullstack|frontend|front-end|"
    r"backend|back-end|web|react|next\.?js|typescript|python|laravel|php|"
    r"rust|kotlin|android|flutter|mobile|platform|systems|api|ui/ux|product\s+design"
    r")\b",
    re.IGNORECASE,
)

REMOTE_LOC_RE = re.compile(
    r"\b(remote|worldwide|anywhere|global|distributed|emea|europe|international)\b",
    re.IGNORECASE,
)

STRICT_REGION_LOCK_RE = re.compile(
    r"\b("
    r"u\.?s\.?\s*only|united\s+states\s*only|usa\s*only|us\s+citizens?\s*only|"
    r"remote\s*[-–—(]?\s*(?:us|usa|u\.s\.|north\s+america|americas|canada|uk|u\.k\.)\b|"
    r"north\s+america\s+only|americas\s+only|canada\s+only|on[\s-]?site\s+only|in[\s-]?office"
    r")\b",
    re.IGNORECASE,
)


def _is_remote_worldwide_or_emea(location_text: str, is_remote: bool = False) -> bool:
    loc = (location_text or "").strip()
    if STRICT_REGION_LOCK_RE.search(loc):
        return False
    if is_remote:
        # Even if marked isRemote=True, block explicit US-only state/country strings like "Remote - San Francisco" or "US"
        if re.search(r"\b(united\s+states|u\.?s\.?a?)\b", loc, re.IGNORECASE) and not re.search(
            r"\b(emea|europe|global|worldwide|anywhere|international)\b", loc, re.IGNORECASE
        ):
            return False
        return True
    return bool(REMOTE_LOC_RE.search(loc))


def parse_greenhouse_payload(slug: str, data: dict[str, Any]) -> list[JobListing]:
    jobs: list[JobListing] = []
    company = slug.replace("-", " ").title()
    for item in (data.get("jobs") or [])[:60]:
        if not isinstance(item, dict):
            continue
        title = clean_text(str(item.get("title") or ""), max_chars=220)
        if not title or not DEV_TITLE_RE.search(title):
            continue
        loc = str((item.get("location") or {}).get("name") or "").strip()
        if not _is_remote_worldwide_or_emea(loc):
            continue
        url = str(item.get("absolute_url") or "").strip()
        if not url:
            continue
        body = clean_text(str(item.get("content") or ""))
        full_desc = clean_text(f"Company: {company}\nLocation: {loc}\n{body}")
        jobs.append(
            JobListing(
                id=make_stable_id("gh_ats", f"{slug}:{item.get('id') or url}"),
                title=f"{title} - {company}",
                source=f"Greenhouse ({company})",
                url=url,
                apply_url=url,
                description=full_desc or title,
                published=str(item.get("updated_at") or "").strip(),
                author=company,
                contact_method="Direct ATS (Free)",
                extracted_email=extract_email(full_desc),
                budget=extract_budget(full_desc),
                tags=["ATS:Greenhouse", slug, loc[:40]],
            )
        )
        if len(jobs) >= 6:
            break
    return jobs


def parse_lever_payload(slug: str, data: list[dict[str, Any]]) -> list[JobListing]:
    jobs: list[JobListing] = []
    company = slug.replace("-", " ").title()
    for item in data[:60]:
        if not isinstance(item, dict):
            continue
        title = clean_text(str(item.get("text") or ""), max_chars=220)
        if not title or not DEV_TITLE_RE.search(title):
            continue
        cats = item.get("categories") or {}
        loc = str(cats.get("location") or "").strip()
        workplace = str(item.get("workplaceType") or "").strip().lower()
        if not _is_remote_worldwide_or_emea(loc, is_remote=(workplace == "remote")):
            continue
        url = str(item.get("hostedUrl") or item.get("applyUrl") or "").strip()
        apply_url = str(item.get("applyUrl") or url).strip()
        if not url:
            continue
        created_ms = item.get("createdAt")
        published = ""
        if isinstance(created_ms, (int, float)) and created_ms > 0:
            published = datetime.fromtimestamp(created_ms / 1000.0, tz=timezone.utc).isoformat()
        body = clean_text(str(item.get("descriptionPlain") or item.get("description") or ""))
        full_desc = clean_text(f"Company: {company}\nLocation: {loc}\n{body}")
        jobs.append(
            JobListing(
                id=make_stable_id("lever_ats", f"{slug}:{item.get('id') or url}"),
                title=f"{title} - {company}",
                source=f"Lever ({company})",
                url=url,
                apply_url=apply_url,
                description=full_desc or title,
                published=published,
                author=company,
                contact_method="Direct ATS (Free)",
                extracted_email=extract_email(full_desc),
                budget=extract_budget(full_desc),
                tags=["ATS:Lever", slug, loc[:40]],
            )
        )
        if len(jobs) >= 6:
            break
    return jobs


def parse_ashby_payload(slug: str, data: dict[str, Any]) -> list[JobListing]:
    jobs: list[JobListing] = []
    company = slug.replace("-", " ").title()
    for item in (data.get("jobs") or [])[:60]:
        if not isinstance(item, dict):
            continue
        title = clean_text(str(item.get("title") or ""), max_chars=220)
        if not title or not DEV_TITLE_RE.search(title):
            continue
        loc = str(item.get("location") or "").strip()
        is_remote = bool(item.get("isRemote", False))
        if not _is_remote_worldwide_or_emea(loc, is_remote=is_remote):
            continue
        url = str(item.get("jobUrl") or item.get("applyUrl") or "").strip()
        apply_url = str(item.get("applyUrl") or url).strip()
        if not url:
            continue
        body = clean_text(str(item.get("descriptionPlain") or item.get("descriptionHtml") or ""))
        full_desc = clean_text(f"Company: {company}\nLocation: {loc}\n{body}")
        jobs.append(
            JobListing(
                id=make_stable_id("ashby_ats", f"{slug}:{item.get('id') or url}"),
                title=f"{title} - {company}",
                source=f"Ashby ({company})",
                url=url,
                apply_url=apply_url,
                description=full_desc or title,
                published=str(item.get("publishedAt") or "").strip(),
                author=company,
                contact_method="Direct ATS (Free)",
                extracted_email=extract_email(full_desc),
                budget=extract_budget(full_desc),
                tags=["ATS:Ashby", slug, loc[:40]],
            )
        )
        if len(jobs) >= 6:
            break
    return jobs


async def _fetch_board(
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    platform: str,
    slug: str,
) -> list[JobListing]:
    urls = {
        "greenhouse": f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true",
        "lever": f"https://api.lever.co/v0/postings/{slug}?mode=json",
        "ashby": f"https://api.ashbyhq.com/posting-api/job-board/{slug}",
    }
    async with semaphore:
        try:
            resp = await client.get(
                urls[platform],
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                timeout=ATS_TIMEOUT,
            )
            if resp.status_code != 200:
                return []
            payload = resp.json()
            if platform == "greenhouse" and isinstance(payload, dict):
                return parse_greenhouse_payload(slug, payload)
            if platform == "lever" and isinstance(payload, list):
                return parse_lever_payload(slug, payload)
            if platform == "ashby" and isinstance(payload, dict):
                return parse_ashby_payload(slug, payload)
        except Exception:
            return []
    return []


async def fetch_ats_sniper_jobs(client: httpx.AsyncClient) -> list[JobListing]:
    """Sweep 40 verified remote-friendly Greenhouse/Lever/Ashby company boards concurrently."""
    semaphore = asyncio.Semaphore(10)
    tasks = (
        [_fetch_board(client, semaphore, "greenhouse", s) for s in GREENHOUSE_SLUGS]
        + [_fetch_board(client, semaphore, "lever", s) for s in LEVER_SLUGS]
        + [_fetch_board(client, semaphore, "ashby", s) for s in ASHBY_SLUGS]
    )
    results = await asyncio.gather(*tasks, return_exceptions=True)

    jobs: list[JobListing] = []
    seen_urls: set[str] = set()
    for batch in results:
        if not isinstance(batch, list):
            continue
        for job in batch:
            norm = job.url.rstrip("/").lower()
            if norm not in seen_urls:
                seen_urls.add(norm)
                jobs.append(job)
    return jobs
