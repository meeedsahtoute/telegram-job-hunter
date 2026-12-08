"""Async fetchers for free direct-apply remote developer APIs and RSS feeds."""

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
ARBITNOW_API_URL = "https://www.arbeitnow.com/api/job-board-api"
WWR_RSS_URL = "https://weworkremotely.com/categories/remote-programming-jobs.rss"

DEV_ROLE_RE = re.compile(
    r"\b("
    r"software|developer|engineer|programming|programmer|full[\s-]?stack|fullstack|"
    r"frontend|front-end|backend|back-end|web\s+dev|react|next\.?js|typescript|"
    r"javascript|python|laravel|php|rust|kotlin|android|devops|api"
    r")\b",
    re.IGNORECASE,
)


def _headers() -> dict[str, str]:
    return {
        "User-Agent": USER_AGENT,
        "Accept": "application/json, application/rss+xml, application/xml, text/xml;q=0.9, */*;q=0.8",
    }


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
            prefix_parts = [
                f"Company: {company}" if company else "",
                f"Location: {loc}" if loc else "",
                f"Salary: {salary}" if salary else "",
                f"Tags: {', '.join(tags)}" if tags else "",
            ]
            prefix = "\n".join(p for p in prefix_parts if p)
            desc = clean_text(f"{prefix}\n{item.get('description') or ''}")
            url = str(item.get("url") or "").strip()
            email = extract_email(desc)
            title = f"{title_part} - {company}" if company else title_part

            jobs.append(
                JobListing(
                    id=make_stable_id("remotive", str(item.get("id") or url or title)),
                    title=title,
                    source="Remotive",
                    url=url,
                    apply_url=f"mailto:{email}" if email else url,
                    description=desc,
                    published=str(item.get("publication_date") or "").strip(),
                    author=company,
                    contact_method="email" if email else "direct_apply",
                    extracted_email=email,
                    budget=salary or extract_budget(desc),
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
        raw_jobs = resp.json().get("jobs") or []
        for item in raw_jobs[:25]:
            if not isinstance(item, dict):
                continue
            title_part = str(item.get("title") or "").strip()
            company = str(item.get("companyName") or "").strip()
            cats = " ".join(str(c) for c in (item.get("categories") or []) if c)
            if not title_part or not DEV_ROLE_RE.search(f"{title_part} {cats}"):
                continue

            min_sal = item.get("minSalary")
            max_sal = item.get("maxSalary")
            currency = str(item.get("currency") or "USD").strip()
            salary = ""
            if min_sal or max_sal:
                salary = f"{currency} {min_sal or '?'} - {max_sal or '?'}"

            locs = ", ".join(str(x) for x in (item.get("locationRestrictions") or []) if x)
            prefix = "\n".join(
                p
                for p in (
                    f"Company: {company}" if company else "",
                    f"Locations: {locs}" if locs else "",
                    f"Salary: {salary}" if salary else "",
                )
                if p
            )
            desc = clean_text(f"{prefix}\n{item.get('description') or item.get('excerpt') or ''}")
            apply_link = str(item.get("applicationLink") or item.get("guid") or "").strip()
            listing_url = str(item.get("guid") or apply_link).strip()
            if not listing_url:
                continue
            email = extract_email(desc)
            pub_ts = item.get("pubDate")
            published = (
                datetime.fromtimestamp(pub_ts, tz=timezone.utc).isoformat()
                if isinstance(pub_ts, (int, float)) and pub_ts > 0
                else ""
            )

            jobs.append(
                JobListing(
                    id=make_stable_id("himalayas", listing_url),
                    title=f"{title_part} - {company}" if company else title_part,
                    source="Himalayas",
                    url=listing_url,
                    apply_url=f"mailto:{email}" if email else (apply_link or listing_url),
                    description=desc,
                    published=published,
                    author=company,
                    contact_method="email" if email else "direct_apply",
                    extracted_email=email,
                    budget=salary or extract_budget(desc),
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
            sal_min = item.get("annualSalaryMin")
            sal_max = item.get("annualSalaryMax")
            sal_cur = str(item.get("salaryCurrency") or "USD").strip()
            salary = f"{sal_cur} {sal_min or '?'} - {sal_max or '?'}" if (sal_min or sal_max) else ""

            prefix = "\n".join(
                p
                for p in (
                    f"Company: {company}" if company else "",
                    f"Region: {geo}" if geo else "",
                    f"Salary: {salary}" if salary else "",
                )
                if p
            )
            desc = clean_text(f"{prefix}\n{item.get('jobDescription') or item.get('jobExcerpt') or ''}")
            url = str(item.get("url") or "").strip()
            if not url:
                continue
            email = extract_email(desc)

            jobs.append(
                JobListing(
                    id=make_stable_id("jobicy", str(item.get("id") or url)),
                    title=f"{title_part} - {company}" if company else title_part,
                    source="Jobicy",
                    url=url,
                    apply_url=f"mailto:{email}" if email else url,
                    description=desc,
                    published=str(item.get("pubDate") or "").strip(),
                    author=company,
                    contact_method="email" if email else "direct_apply",
                    extracted_email=email,
                    budget=salary or extract_budget(desc),
                    tags=[str(x) for x in (item.get("jobIndustry") or [])[:4] if x],
                )
            )
    except Exception as exc:
        print(f"[WARN] Jobicy fetch failed: {exc}")
    return jobs


async def _fetch_arbeitnow(client: httpx.AsyncClient) -> list[JobListing]:
    jobs: list[JobListing] = []
    try:
        resp = await client.get(ARBITNOW_API_URL, headers=_headers(), timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        for item in (resp.json().get("data") or [])[:35]:
            if not isinstance(item, dict):
                continue
            if not item.get("remote", False):
                continue
            title_part = str(item.get("title") or "").strip()
            company = str(item.get("company_name") or "").strip()
            tags = [str(t) for t in (item.get("tags") or []) if t]
            if not title_part or not DEV_ROLE_RE.search(f"{title_part} {' '.join(tags)}"):
                continue

            loc = str(item.get("location") or "").strip()
            prefix = "\n".join(
                p
                for p in (
                    f"Company: {company}" if company else "",
                    f"Location: {loc}" if loc else "",
                    f"Tags: {', '.join(tags)}" if tags else "",
                )
                if p
            )
            desc = clean_text(f"{prefix}\n{item.get('description') or ''}")
            url = str(item.get("url") or "").strip()
            if not url:
                continue
            email = extract_email(desc)

            jobs.append(
                JobListing(
                    id=make_stable_id("arbeitnow", str(item.get("slug") or url)),
                    title=f"{title_part} - {company}" if company else title_part,
                    source="Arbeitnow",
                    url=url,
                    apply_url=f"mailto:{email}" if email else url,
                    description=desc,
                    published=str(item.get("created_at") or "").strip(),
                    author=company,
                    contact_method="email" if email else "direct_apply",
                    extracted_email=email,
                    budget=extract_budget(desc),
                    tags=tags[:6],
                )
            )
    except Exception as exc:
        print(f"[WARN] Arbeitnow fetch failed: {exc}")
    return jobs


def _xml_child_text(element: ET.Element, *names: str) -> str:
    wanted = set(names)
    for child in element:
        tag = child.tag.rsplit("}", 1)[-1] if "}" in child.tag else child.tag
        if tag in wanted and child.text:
            return child.text.strip()
    return ""


async def _fetch_weworkremotely(client: httpx.AsyncClient) -> list[JobListing]:
    jobs: list[JobListing] = []
    try:
        resp = await client.get(WWR_RSS_URL, headers=_headers(), timeout=REQUEST_TIMEOUT)
        resp.raise_for_status()
        root = ET.fromstring(resp.text)
        count = 0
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
            email = extract_email(desc)
            jobs.append(
                JobListing(
                    id=make_stable_id("wwr", _xml_child_text(item, "guid", "id") or link),
                    title=title,
                    source="We Work Remotely",
                    url=link,
                    apply_url=f"mailto:{email}" if email else link,
                    description=desc,
                    published=_xml_child_text(item, "pubDate", "published"),
                    contact_method="email" if email else "direct_apply",
                    extracted_email=email,
                    budget=extract_budget(desc),
                    tags=["WWR", "Programming"],
                )
            )
            count += 1
            if count >= 25:
                break
    except Exception as exc:
        print(f"[WARN] WeWorkRemotely fetch failed: {exc}")
    return jobs


async def fetch_remote_api_jobs(client: httpx.AsyncClient) -> list[JobListing]:
    """Fetch remote developer jobs concurrently across 5 free direct-apply APIs."""
    results = await asyncio.gather(
        _fetch_remotive(client),
        _fetch_himalayas(client),
        _fetch_jobicy(client),
        _fetch_arbeitnow(client),
        _fetch_weworkremotely(client),
        return_exceptions=True,
    )
    jobs: list[JobListing] = []
    for res in results:
        if isinstance(res, list):
            jobs.extend(res)
    return jobs
