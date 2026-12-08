"""Async fetchers for 8+ free direct-apply remote developer APIs and RSS feeds."""

from __future__ import annotations

import asyncio
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from typing import Any

import httpx

from config import REQUEST_TIMEOUT, USER_AGENT
from sources.models import (
    JobListing,
    clean_text,
    extract_budget,
    extract_email,
    make_stable_id,
)

REMOTIVE_API_URL = "https://remotive.com/api/remote-jobs?category=software-dev&limit=25"
HIMALAYAS_API_URL = "https://himalayas.app/jobs/api?limit=25"
JOBICY_API_URL = "https://jobicy.com/api/v2/remote-jobs?count=25&tag=dev"
ARBEITNOW_API_URL = "https://www.arbeitnow.com/api/job-board-api"
WORKINGNOMADS_API_URL = "https://www.workingnomads.com/api/exposed_jobs/"
REMOTEOK_API_URL = "https://remoteok.com/api"
WWR_PROG_RSS_URL = "https://weworkremotely.com/categories/remote-programming-jobs.rss"
WWR_FULLSTACK_RSS_URL = "https://weworkremotely.com/categories/remote-full-stack-programming-jobs.rss"
DEVTO_HIRING_RSS_URL = "https://dev.to/feed/tag/hiring"

DEV_ROLE_RE = re.compile(
    r"\b("
    r"software|developer|engineer|programming|programmer|full[\s-]?stack|fullstack|"
    r"frontend|front-end|backend|back-end|web\s+dev|react|next\.?js|typescript|"
    r"javascript|python|laravel|php|rust|kotlin|android|flutter|dart|devops|api|ui/ux|figma|data"
    r")\b",
    re.IGNORECASE,
)

DEVTO_SEEKING_JOB_RE = re.compile(
    r"\b(for\s+hire|looking\s+for\s+(?:a\s+)?job|open\s+to\s+work|hire\s+me|my\s+portfolio|"
    r"how\s+to\s+(?:start|get|land|find)|beginner'?s\s+guide|career\s+advice|interview\s+tips)\b",
    re.IGNORECASE,
)
DEVTO_HIRING_INTENT_RE = re.compile(
    r"\b(hiring|we(?:'re|\s+are)\s+looking\s+for|seeking\s+(?:a\s+)?(?:dev|developer|engineer)|"
    r"join\s+our\s+team|apply\s+(?:now|here|at)|send\s+your\s+(?:resume|cv))\b",
    re.IGNORECASE,
)


def _headers() -> dict[str, str]:
    return {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    }


def _make_remote_job(
    *,
    prefix: str,
    raw_id: str,
    title: str,
    source: str,
    url: str,
    apply_url: str,
    description: str,
    published: str = "",
    author: str = "",
    budget: str = "",
    tags: list[str] | None = None,
) -> JobListing:
    email = extract_email(description)
    final_apply = f"mailto:{email}" if email else (apply_url or url)
    return JobListing(
        id=make_stable_id(prefix, raw_id or url or title),
        title=title,
        source=source,
        url=url,
        apply_url=final_apply,
        description=description,
        published=published,
        author=author,
        contact_method="email" if email else "direct_apply",
        extracted_email=email,
        budget=budget or extract_budget(description),
        tags=tags or [],
    )


async def _fetch_remotive(client: httpx.AsyncClient) -> list[JobListing]:
    jobs: list[JobListing] = []
    try:
        resp = await client.get(REMOTIVE_API_URL, headers=_headers(), timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        for item in (resp.json().get("jobs") or [])[:25]:
            if not isinstance(item, dict):
                continue
            title_part = str(item.get("title") or "").strip()
            company = str(item.get("company_name") or "").strip()
            if not title_part or not DEV_ROLE_RE.search(title_part):
                continue
            salary = str(item.get("salary") or "").strip()
            tags = [str(t) for t in (item.get("tags") or []) if t]
            loc = str(item.get("candidate_required_location") or "").strip()
            prefix_txt = "\n".join(
                p
                for p in (
                    f"Company: {company}" if company else "",
                    f"Location: {loc}" if loc else "",
                    f"Salary: {salary}" if salary else "",
                    f"Tags: {', '.join(tags)}" if tags else "",
                )
                if p
            )
            desc = clean_text(f"{prefix_txt}\n{item.get('description') or ''}")
            url = str(item.get("url") or "").strip()
            if not url:
                continue
            jobs.append(
                _make_remote_job(
                    prefix="remotive",
                    raw_id=str(item.get("id") or url),
                    title=f"{title_part} - {company}" if company else title_part,
                    source="Remotive",
                    url=url,
                    apply_url=url,
                    description=desc,
                    published=str(item.get("publication_date") or "").strip(),
                    author=company,
                    budget=salary,
                    tags=tags[:6],
                )
            )
    except Exception as exc:
        print(f"[WARN] Remotive fetch failed: {exc}")
    return jobs


async def _fetch_himalayas(client: httpx.AsyncClient) -> list[JobListing]:
    jobs: list[JobListing] = []
    try:
        resp = await client.get(HIMALAYAS_API_URL, headers=_headers(), timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        for item in (resp.json().get("jobs") or [])[:25]:
            if not isinstance(item, dict):
                continue
            title_part = str(item.get("title") or "").strip()
            company = str(item.get("companyName") or "").strip()
            cats = " ".join(str(c) for c in (item.get("categories") or []) if c)
            if not title_part or not DEV_ROLE_RE.search(f"{title_part} {cats}"):
                continue
            min_sal, max_sal = item.get("minSalary"), item.get("maxSalary")
            currency = str(item.get("currency") or "USD").strip()
            salary = f"{currency} {min_sal or '?'} - {max_sal or '?'}" if (min_sal or max_sal) else ""
            locs = ", ".join(str(x) for x in (item.get("locationRestrictions") or []) if x)
            prefix_txt = "\n".join(
                p
                for p in (
                    f"Company: {company}" if company else "",
                    f"Locations: {locs}" if locs else "",
                    f"Salary: {salary}" if salary else "",
                )
                if p
            )
            desc = clean_text(f"{prefix_txt}\n{item.get('description') or item.get('excerpt') or ''}")
            apply_link = str(item.get("applicationLink") or item.get("guid") or "").strip()
            listing_url = str(item.get("guid") or apply_link).strip()
            if not listing_url:
                continue
            pub_ts = item.get("pubDate")
            published = (
                datetime.fromtimestamp(pub_ts, tz=timezone.utc).isoformat()
                if isinstance(pub_ts, (int, float)) and pub_ts > 0
                else ""
            )
            jobs.append(
                _make_remote_job(
                    prefix="himalayas",
                    raw_id=listing_url,
                    title=f"{title_part} - {company}" if company else title_part,
                    source="Himalayas",
                    url=listing_url,
                    apply_url=apply_link or listing_url,
                    description=desc,
                    published=published,
                    author=company,
                    budget=salary,
                    tags=[str(c) for c in (item.get("categories") or [])[:5] if c],
                )
            )
    except Exception as exc:
        print(f"[WARN] Himalayas fetch failed: {exc}")
    return jobs


async def _fetch_jobicy(client: httpx.AsyncClient) -> list[JobListing]:
    jobs: list[JobListing] = []
    try:
        resp = await client.get(JOBICY_API_URL, headers=_headers(), timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        for item in (resp.json().get("jobs") or [])[:25]:
            if not isinstance(item, dict):
                continue
            title_part = clean_text(str(item.get("jobTitle") or ""), max_chars=220)
            company = str(item.get("companyName") or "").strip()
            if not title_part or not DEV_ROLE_RE.search(title_part):
                continue
            geo = str(item.get("jobGeo") or "").strip()
            sal_min, sal_max = item.get("annualSalaryMin"), item.get("annualSalaryMax")
            sal_cur = str(item.get("salaryCurrency") or "USD").strip()
            salary = f"{sal_cur} {sal_min or '?'} - {sal_max or '?'}" if (sal_min or sal_max) else ""
            prefix_txt = "\n".join(
                p
                for p in (
                    f"Company: {company}" if company else "",
                    f"Region: {geo}" if geo else "",
                    f"Salary: {salary}" if salary else "",
                )
                if p
            )
            desc = clean_text(f"{prefix_txt}\n{item.get('jobDescription') or item.get('jobExcerpt') or ''}")
            url = str(item.get("url") or "").strip()
            if not url:
                continue
            jobs.append(
                _make_remote_job(
                    prefix="jobicy",
                    raw_id=str(item.get("id") or url),
                    title=f"{title_part} - {company}" if company else title_part,
                    source="Jobicy",
                    url=url,
                    apply_url=url,
                    description=desc,
                    published=str(item.get("pubDate") or "").strip(),
                    author=company,
                    budget=salary,
                    tags=[str(x) for x in (item.get("jobIndustry") or [])[:4] if x],
                )
            )
    except Exception as exc:
        print(f"[WARN] Jobicy fetch failed: {exc}")
    return jobs


async def _fetch_arbeitnow(client: httpx.AsyncClient) -> list[JobListing]:
    jobs: list[JobListing] = []
    try:
        resp = await client.get(ARBEITNOW_API_URL, headers=_headers(), timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        for item in (resp.json().get("data") or [])[:35]:
            if not isinstance(item, dict) or not item.get("remote", False):
                continue
            title_part = str(item.get("title") or "").strip()
            company = str(item.get("company_name") or "").strip()
            tags = [str(t) for t in (item.get("tags") or []) if t]
            if not title_part or not DEV_ROLE_RE.search(f"{title_part} {' '.join(tags)}"):
                continue
            loc = str(item.get("location") or "").strip()
            prefix_txt = "\n".join(
                p
                for p in (
                    f"Company: {company}" if company else "",
                    f"Location: {loc}" if loc else "",
                    f"Tags: {', '.join(tags)}" if tags else "",
                )
                if p
            )
            desc = clean_text(f"{prefix_txt}\n{item.get('description') or ''}")
            url = str(item.get("url") or "").strip()
            if not url:
                continue
            jobs.append(
                _make_remote_job(
                    prefix="arbeitnow",
                    raw_id=str(item.get("slug") or url),
                    title=f"{title_part} - {company}" if company else title_part,
                    source="Arbeitnow",
                    url=url,
                    apply_url=url,
                    description=desc,
                    published=str(item.get("created_at") or "").strip(),
                    author=company,
                    tags=tags[:6],
                )
            )
    except Exception as exc:
        print(f"[WARN] Arbeitnow fetch failed: {exc}")
    return jobs


async def _fetch_workingnomads(client: httpx.AsyncClient) -> list[JobListing]:
    jobs: list[JobListing] = []
    try:
        resp = await client.get(WORKINGNOMADS_API_URL, headers=_headers(), timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, list):
            return jobs
        for item in data[:40]:
            if not isinstance(item, dict):
                continue
            title_part = str(item.get("title") or "").strip()
            company = str(item.get("company_name") or "").strip()
            cat = str(item.get("category_name") or "").strip()
            tags_raw = item.get("tags") or ""
            tags_str = ", ".join(tags_raw) if isinstance(tags_raw, list) else str(tags_raw)
            if not title_part or not DEV_ROLE_RE.search(f"{title_part} {cat} {tags_str}"):
                continue
            loc = str(item.get("location") or "").strip()
            prefix_txt = "\n".join(
                p
                for p in (
                    f"Company: {company}" if company else "",
                    f"Location: {loc}" if loc else "",
                    f"Tags: {tags_str}" if tags_str else "",
                )
                if p
            )
            desc = clean_text(f"{prefix_txt}\n{item.get('description') or ''}")
            url = str(item.get("url") or "").strip()
            if not url:
                continue
            tags = [t.strip() for t in tags_str.split(",") if t.strip()][:5]
            jobs.append(
                _make_remote_job(
                    prefix="wn",
                    raw_id=url,
                    title=f"{title_part} - {company}" if company else title_part,
                    source="WorkingNomads",
                    url=url,
                    apply_url=url,
                    description=desc,
                    published=str(item.get("pub_date") or "").strip(),
                    author=company,
                    tags=tags,
                )
            )
            if len(jobs) >= 25:
                break
    except Exception as exc:
        print(f"[WARN] WorkingNomads fetch failed: {exc}")
    return jobs


async def _fetch_remoteok(client: httpx.AsyncClient) -> list[JobListing]:
    jobs: list[JobListing] = []
    try:
        resp = await client.get(REMOTEOK_API_URL, headers=_headers(), timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, list):
            return jobs
        for item in data[1:45]:
            if not isinstance(item, dict):
                continue
            title_part = str(item.get("position") or "").strip()
            company = str(item.get("company") or "").strip()
            tags = [str(t) for t in (item.get("tags") or []) if t]
            if not title_part or not DEV_ROLE_RE.search(f"{title_part} {' '.join(tags)}"):
                continue
            sal_min, sal_max = item.get("salary_min"), item.get("salary_max")
            salary = f"${sal_min}–${sal_max}" if (sal_min and sal_max) else ""
            loc = str(item.get("location") or "").strip()
            prefix_txt = "\n".join(
                p
                for p in (
                    f"Company: {company}" if company else "",
                    f"Location: {loc}" if loc else "",
                    f"Salary: {salary}" if salary else "",
                    f"Tags: {', '.join(tags)}" if tags else "",
                )
                if p
            )
            desc = clean_text(f"{prefix_txt}\n{item.get('description') or ''}")
            listing_url = str(item.get("url") or "").strip()
            apply_url = str(item.get("apply_url") or listing_url).strip()
            if not listing_url:
                continue
            jobs.append(
                _make_remote_job(
                    prefix="remoteok",
                    raw_id=str(item.get("id") or listing_url),
                    title=f"{title_part} - {company}" if company else title_part,
                    source="RemoteOK",
                    url=listing_url,
                    apply_url=apply_url,
                    description=desc,
                    published=str(item.get("date") or "").strip(),
                    author=company,
                    budget=salary,
                    tags=tags[:6],
                )
            )
            if len(jobs) >= 25:
                break
    except Exception as exc:
        print(f"[WARN] RemoteOK fetch failed: {exc}")
    return jobs


def _xml_child_text(element: ET.Element, *names: str) -> str:
    wanted = set(names)
    for child in element:
        tag = child.tag.rsplit("}", 1)[-1] if "}" in child.tag else child.tag
        if tag in wanted and child.text:
            return child.text.strip()
    return ""


async def _fetch_wwr_feed(
    client: httpx.AsyncClient, url: str, source_tag: str
) -> list[JobListing]:
    jobs: list[JobListing] = []
    try:
        resp = await client.get(url, headers=_headers(), timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        root = ET.fromstring(resp.text)
        for item in root.iter():
            tag = item.tag.rsplit("}", 1)[-1] if "}" in item.tag else item.tag
            if tag != "item":
                continue
            title = clean_text(_xml_child_text(item, "title"), max_chars=240)
            link = _xml_child_text(item, "link")
            desc = clean_text(_xml_child_text(item, "encoded", "description"))
            if not title or not link:
                continue
            if not DEV_ROLE_RE.search(f"{title}\n{desc[:400]}"):
                continue
            jobs.append(
                _make_remote_job(
                    prefix="wwr",
                    raw_id=_xml_child_text(item, "guid", "id") or link,
                    title=title,
                    source="We Work Remotely",
                    url=link,
                    apply_url=link,
                    description=desc,
                    published=_xml_child_text(item, "pubDate", "published"),
                    tags=["WWR", source_tag],
                )
            )
            if len(jobs) >= 20:
                break
    except Exception as exc:
        print(f"[WARN] WeWorkRemotely ({source_tag}) fetch failed: {exc}")
    return jobs


async def _fetch_devto_hiring(client: httpx.AsyncClient) -> list[JobListing]:
    jobs: list[JobListing] = []
    try:
        resp = await client.get(DEVTO_HIRING_RSS_URL, headers=_headers(), timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        root = ET.fromstring(resp.text)
        for item in root.iter():
            tag = item.tag.rsplit("}", 1)[-1] if "}" in item.tag else item.tag
            if tag != "item":
                continue
            title = clean_text(_xml_child_text(item, "title"), max_chars=240)
            link = _xml_child_text(item, "link")
            desc = clean_text(_xml_child_text(item, "description", "encoded"))
            author = _xml_child_text(item, "creator", "author")
            if not title or not link or DEVTO_SEEKING_JOB_RE.search(f"{title}\n{desc[:300]}"):
                continue
            if not DEVTO_HIRING_INTENT_RE.search(f"{title}\n{desc[:700]}"):
                continue
            if not DEV_ROLE_RE.search(f"{title}\n{desc[:500]}"):
                continue
            jobs.append(
                _make_remote_job(
                    prefix="devto",
                    raw_id=_xml_child_text(item, "guid", "id") or link,
                    title=title,
                    source="Dev.to #hiring",
                    url=link,
                    apply_url=link,
                    description=desc,
                    published=_xml_child_text(item, "pubDate", "published"),
                    author=author,
                    tags=["Dev.to", "Hiring"],
                )
            )
            if len(jobs) >= 18:
                break
    except Exception as exc:
        print(f"[WARN] Dev.to #hiring fetch failed: {exc}")
    return jobs


async def fetch_remote_api_jobs(client: httpx.AsyncClient) -> list[JobListing]:
    """Fetch remote developer jobs concurrently across 9 free direct-apply JSON & RSS feeds."""
    results = await asyncio.gather(
        _fetch_remotive(client),
        _fetch_himalayas(client),
        _fetch_jobicy(client),
        _fetch_arbeitnow(client),
        _fetch_workingnomads(client),
        _fetch_remoteok(client),
        _fetch_wwr_feed(client, WWR_PROG_RSS_URL, "Programming"),
        _fetch_wwr_feed(client, WWR_FULLSTACK_RSS_URL, "Full-Stack"),
        _fetch_devto_hiring(client),
        return_exceptions=True,
    )
    jobs: list[JobListing] = []
    seen_urls: set[str] = set()
    for res in results:
        if not isinstance(res, list):
            continue
        for job in res:
            norm = job.url.rstrip("/").lower()
            if norm in seen_urls:
                continue
            seen_urls.add(norm)
            jobs.append(job)
    return jobs
