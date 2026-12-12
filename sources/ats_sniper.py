"""Direct ATS Company Sniper: unauthenticated Greenhouse, Lever & Ashby JSON boards."""

from __future__ import annotations

import asyncio
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from config import (
    ATS_ASHBY_SLUGS as DEFAULT_ASHBY_SLUGS,
    ATS_GREENHOUSE_SLUGS as DEFAULT_GREENHOUSE_SLUGS,
    ATS_LEVER_SLUGS as DEFAULT_LEVER_SLUGS,
    ATS_TIMEOUT,
    COMPANIES_WATCHLIST_PATH,
    USER_AGENT,
)
from sources.models import (
    JobListing,
    clean_text,
    extract_budget,
    extract_email,
    make_stable_id,
)


def load_watchlist(path: Path = COMPANIES_WATCHLIST_PATH) -> dict[str, tuple[str, ...]]:
    """Load Greenhouse/Lever/Ashby company slugs from companies_watchlist.json with config fallback."""
    defaults: dict[str, tuple[str, ...]] = {
        "greenhouse": tuple(DEFAULT_GREENHOUSE_SLUGS),
        "lever": tuple(DEFAULT_LEVER_SLUGS),
        "ashby": tuple(DEFAULT_ASHBY_SLUGS),
    }
    if not path.exists():
        return defaults
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return defaults
        out: dict[str, tuple[str, ...]] = {}
        for platform in ("greenhouse", "lever", "ashby"):
            env_key = f"ATS_{platform.upper()}_COMPANIES"
            if os.getenv(env_key, "").strip():
                out[platform] = defaults[platform]
                continue
            vals = raw.get(platform)
            if isinstance(vals, list):
                cleaned = tuple(
                    dict.fromkeys(str(s).strip().lower() for s in vals if str(s).strip())
                )
                out[platform] = cleaned
            else:
                out[platform] = defaults[platform]
        return out
    except (OSError, json.JSONDecodeError):
        return defaults


def save_watchlist(
    watchlist: dict[str, list[str] | tuple[str, ...]],
    path: Path = COMPANIES_WATCHLIST_PATH,
) -> dict[str, list[str]]:
    """Persist company watchlist cleanly to JSON."""
    normalized: dict[str, list[str]] = {}
    for platform in ("greenhouse", "lever", "ashby"):
        items = watchlist.get(platform) or []
        normalized[platform] = list(
            dict.fromkeys(str(s).strip().lower() for s in items if str(s).strip())
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(normalized, indent=2) + "\n", encoding="utf-8")
    return normalized


def update_watchlist(
    platform: str,
    slug: str,
    action: str = "add",
    path: Path = COMPANIES_WATCHLIST_PATH,
) -> tuple[bool, dict[str, list[str]]]:
    """Add or remove a company slug from companies_watchlist.json."""
    plat = platform.strip().lower()
    clean_slug = re.sub(r"[^a-z0-9._-]+", "-", slug.strip().lower()).strip("-")
    if plat not in ("greenhouse", "lever", "ashby") or not clean_slug:
        current = {k: list(v) for k, v in load_watchlist(path).items()}
        return False, current

    current = {k: list(v) for k, v in load_watchlist(path).items()}
    changed = False
    if action == "add":
        if clean_slug not in current[plat]:
            current[plat].append(clean_slug)
            changed = True
    elif action == "remove":
        if clean_slug in current[plat]:
            current[plat].remove(clean_slug)
            changed = True
    if changed:
        save_watchlist(current, path=path)
        _refresh_module_slugs(current)
    return changed, current


def _refresh_module_slugs(wl: dict[str, list[str]] | dict[str, tuple[str, ...]]) -> None:
    global GREENHOUSE_SLUGS, LEVER_SLUGS, ASHBY_SLUGS
    global _INITIAL_GREENHOUSE_SLUGS, _INITIAL_LEVER_SLUGS, _INITIAL_ASHBY_SLUGS
    GREENHOUSE_SLUGS = tuple(wl.get("greenhouse") or ())
    LEVER_SLUGS = tuple(wl.get("lever") or ())
    ASHBY_SLUGS = tuple(wl.get("ashby") or ())
    _INITIAL_GREENHOUSE_SLUGS = GREENHOUSE_SLUGS
    _INITIAL_LEVER_SLUGS = LEVER_SLUGS
    _INITIAL_ASHBY_SLUGS = ASHBY_SLUGS


_WL = load_watchlist()
GREENHOUSE_SLUGS: tuple[str, ...] = _WL["greenhouse"]
LEVER_SLUGS: tuple[str, ...] = _WL["lever"]
ASHBY_SLUGS: tuple[str, ...] = _WL["ashby"]
_INITIAL_GREENHOUSE_SLUGS = GREENHOUSE_SLUGS
_INITIAL_LEVER_SLUGS = LEVER_SLUGS
_INITIAL_ASHBY_SLUGS = ASHBY_SLUGS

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
                location=loc or "Remote",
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
                location=loc or "Remote",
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
                location=loc or "Remote",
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
        for attempt in range(2):
            try:
                resp = await client.get(
                    urls[platform],
                    headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                    timeout=ATS_TIMEOUT,
                )
                if resp.status_code in (429, 502, 503, 504) and attempt == 0:
                    await asyncio.sleep(0.8)
                    continue
                if resp.status_code != 200:
                    return []
                payload = resp.json()
                if platform == "greenhouse" and isinstance(payload, dict):
                    return parse_greenhouse_payload(slug, payload)
                if platform == "lever" and isinstance(payload, list):
                    return parse_lever_payload(slug, payload)
                if platform == "ashby" and isinstance(payload, dict):
                    return parse_ashby_payload(slug, payload)
                return []
            except Exception:
                if attempt == 0:
                    await asyncio.sleep(0.4)
                    continue
                return []
    return []


async def fetch_ats_sniper_jobs(client: httpx.AsyncClient) -> list[JobListing]:
    """Sweep verified remote-friendly Greenhouse/Lever/Ashby company boards concurrently."""
    wl = load_watchlist()
    gh_slugs = wl["greenhouse"] if GREENHOUSE_SLUGS == _INITIAL_GREENHOUSE_SLUGS else GREENHOUSE_SLUGS
    lv_slugs = wl["lever"] if LEVER_SLUGS == _INITIAL_LEVER_SLUGS else LEVER_SLUGS
    ab_slugs = wl["ashby"] if ASHBY_SLUGS == _INITIAL_ASHBY_SLUGS else ASHBY_SLUGS

    semaphore = asyncio.Semaphore(10)
    tasks = (
        [_fetch_board(client, semaphore, "greenhouse", s) for s in gh_slugs]
        + [_fetch_board(client, semaphore, "lever", s) for s in lv_slugs]
        + [_fetch_board(client, semaphore, "ashby", s) for s in ab_slugs]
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
