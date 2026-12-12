"""Login-Free LinkedIn Guest Jobs Sniper (First-Hour Sniper + Job Detail Extractor)."""

from __future__ import annotations

import asyncio
import html
import random
import re
from typing import Any
from urllib.parse import unquote

import httpx
from bs4 import BeautifulSoup

from config import LINKEDIN_KEYWORDS, LINKEDIN_TIME_WINDOW, REQUEST_TIMEOUT, ROTATING_USER_AGENTS
from sources.models import (
    JobListing,
    clean_text,
    extract_budget,
    extract_email,
    make_stable_id,
)

LINKEDIN_GUEST_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"
LINKEDIN_DETAIL_URL = "https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{job_id}"

LINKEDIN_QUERIES: tuple[str, ...] = LINKEDIN_KEYWORDS

JOB_ID_RE = re.compile(r"(?:jobPosting:|/jobs/view/(?:[^/?#]*-)?|-)(\d{6,15})(?:[/?#]|$)")
APPLICANT_EXACT_RE = re.compile(r"\b(\d+)\s+applicants?\b", re.IGNORECASE)
APPLICANT_FIRST_RE = re.compile(r"\bbe\s+among\s+the\s+first\s+(\d+)\s+applicants?\b", re.IGNORECASE)
APPLICANT_OVER_RE = re.compile(r"\bover\s+(\d+)\s+applicants?\b", re.IGNORECASE)
APPLY_URL_COMMENT_RE = re.compile(r'<!--\s*"?(https?://[^"\s<>]+)"?\s*-->')

try:
    from curl_cffi.requests import AsyncSession as _CurlAsyncSession  # type: ignore
except ImportError:
    _CurlAsyncSession = None


def _build_browser_headers(idx: int = 0) -> dict[str, str]:
    ua = ROTATING_USER_AGENTS[idx % len(ROTATING_USER_AGENTS)]
    is_firefox = "Firefox" in ua
    headers = {
        "User-Agent": ua,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "Referer": "https://www.linkedin.com/jobs/search/",
        "Sec-Fetch-Dest": "empty",
        "Sec-Fetch-Mode": "cors",
        "Sec-Fetch-Site": "same-origin",
    }
    if not is_firefox:
        headers["Sec-Ch-Ua"] = '"Chromium";v="132", "Google Chrome";v="132", "Not_A Brand";v="24"'
        headers["Sec-Ch-Ua-Mobile"] = "?0"
        headers["Sec-Ch-Ua-Platform"] = '"Windows"'
    return headers


def extract_linkedin_job_id(raw_url: str, entity_urn: str = "") -> str:
    """Extract numeric LinkedIn job posting ID from data-entity-urn or URL."""
    for candidate in (entity_urn, raw_url):
        if not candidate:
            continue
        match = JOB_ID_RE.search(candidate)
        if match:
            return match.group(1)
    return ""


def parse_applicant_count(text: str | None) -> tuple[int | None, bool]:
    """
    Parse applicant count text into (applicant_count, low_competition).

    Flags < 10 applicants as low_competition=True.
    """
    raw = (text or "").strip()
    if not raw:
        return None, False

    m_first = APPLICANT_FIRST_RE.search(raw)
    if m_first:
        count = int(m_first.group(1))
        return count, count < 10

    m_over = APPLICANT_OVER_RE.search(raw)
    if m_over:
        return int(m_over.group(1)), False

    m_exact = APPLICANT_EXACT_RE.search(raw)
    if m_exact:
        count = int(m_exact.group(1))
        return count, count < 10

    return None, False


def _extract_external_apply_url(soup: BeautifulSoup, fallback_url: str) -> str:
    code_el = soup.select_one("code#applyUrl")
    if code_el:
        raw_html = str(code_el)
        m = APPLY_URL_COMMENT_RE.search(raw_html)
        if m:
            candidate = html.unescape(unquote(m.group(1).strip()))
            if candidate.startswith(("http://", "https://")) and "linkedin.com" not in candidate.lower():
                return candidate

    apply_a = soup.select_one("a.apply-button, a[data-tracking-control-name*='apply']")
    if apply_a:
        href = str(apply_a.get("href") or "").strip()
        if href.startswith(("http://", "https://")) and "linkedin.com" not in href.lower():
            return href
    return fallback_url


def parse_linkedin_guest_html(html_text: str, query_label: str = "") -> list[JobListing]:
    """Parse LinkedIn guest search fragment HTML into JobListing items."""
    jobs: list[JobListing] = []
    if not html_text:
        return jobs

    soup = BeautifulSoup(html_text, "html.parser")
    for card in soup.select("li"):
        title_el = card.select_one("h3.base-search-card__title")
        comp_el = card.select_one("h4.base-search-card__subtitle")
        loc_el = card.select_one("span.job-search-card__location")
        time_el = card.select_one("time")
        link_el = card.select_one("a.base-card__full-link") or card.select_one("a[href*='/jobs/view/']")
        urn_el = card.select_one("[data-entity-urn]")

        title = clean_text(title_el.get_text(" ", strip=True) if title_el else "", max_chars=220)
        company = clean_text(comp_el.get_text(" ", strip=True) if comp_el else "", max_chars=120)
        location = clean_text(loc_el.get_text(" ", strip=True) if loc_el else "", max_chars=120)
        raw_url = str(link_el.get("href") or "").strip() if link_el else ""
        if "?" in raw_url:
            raw_url = raw_url.split("?", 1)[0]

        if not title or not raw_url:
            continue

        entity_urn = str(urn_el.get("data-entity-urn") or "") if urn_el else ""
        li_job_id = extract_linkedin_job_id(raw_url, entity_urn)
        published = str(time_el.get("datetime") or "").strip() if time_el else ""
        posted_ago = clean_text(time_el.get_text(" ", strip=True) if time_el else "", max_chars=40)
        display_title = f"{title} - {company}" if company else title
        loc_note = f" ({location})" if location else ""
        desc = (
            f"Remote {title} role at {company}{loc_note}."
            if company
            else f"Remote {title} role{loc_note}."
        )

        tags = ["LinkedIn", "Remote"]
        if query_label:
            tags.append(query_label)
        if li_job_id:
            tags.append(f"li_id:{li_job_id}")

        jobs.append(
            JobListing(
                id=make_stable_id("li_guest", raw_url),
                title=display_title,
                source="LinkedIn Guest",
                url=raw_url,
                apply_url=raw_url,
                description=desc,
                published=published,
                author=company,
                contact_method="direct_apply",
                tags=tags[:5],
                location=location or "Remote",
                posted_ago=posted_ago,
            )
        )
    return jobs


def parse_linkedin_job_detail_html(html_text: str, fallback_url: str = "") -> dict[str, Any]:
    """Parse LinkedIn guest jobPosting/{id} detail HTML for full JD, applicants & apply link."""
    if not html_text:
        return {}
    soup = BeautifulSoup(html_text, "html.parser")

    title_el = soup.select_one("h2.top-card-layout__title, h1.top-card-layout__title, h1")
    comp_el = soup.select_one("a.topcard__org-name-link, span.topcard__flavor")
    loc_el = soup.select_one("span.topcard__flavor--bullet")
    posted_el = soup.select_one("span.posted-time-ago__text")
    applicants_el = soup.select_one(
        "span.num-applicants__caption, figcaption.num-applicants__caption"
    )
    desc_el = soup.select_one(
        "div.show-more-less-html__markup, div.description__text, section.description"
    )

    title = clean_text(title_el.get_text(" ", strip=True) if title_el else "", max_chars=220)
    company = clean_text(comp_el.get_text(" ", strip=True) if comp_el else "", max_chars=120)
    location = clean_text(loc_el.get_text(" ", strip=True) if loc_el else "", max_chars=120)
    posted_ago = clean_text(posted_el.get_text(" ", strip=True) if posted_el else "", max_chars=40)
    applicants_text = clean_text(
        applicants_el.get_text(" ", strip=True) if applicants_el else "", max_chars=60
    )
    applicant_count, low_competition = parse_applicant_count(applicants_text)
    description = clean_text(str(desc_el) if desc_el else "")
    apply_url = _extract_external_apply_url(soup, fallback_url)
    extracted_email = extract_email(description)
    budget = extract_budget(description)

    return {
        "title": title,
        "company": company,
        "location": location,
        "posted_ago": posted_ago,
        "applicants_text": applicants_text,
        "applicant_count": applicant_count,
        "low_competition": low_competition,
        "description": description,
        "apply_url": apply_url,
        "extracted_email": extracted_email,
        "budget": budget,
    }


async def _stealth_get(
    client: httpx.AsyncClient,
    url: str,
    *,
    params: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 10.0,
    retries: int = 2,
) -> tuple[int, str]:
    """Fetch URL with polite retries, optional curl_cffi TLS impersonation, and httpx fallback."""
    use_curl = (
        _CurlAsyncSession is not None
        and isinstance(getattr(client, "_transport", None), httpx.AsyncHTTPTransport)
    )
    for attempt in range(retries + 1):
        try:
            if use_curl:
                async with _CurlAsyncSession(impersonate="chrome") as session:
                    resp = await session.get(url, params=params, headers=headers, timeout=timeout)
                    status = int(resp.status_code)
                    text = str(resp.text or "")
            else:
                resp = await client.get(url, params=params, headers=headers, timeout=timeout)
                status = int(resp.status_code)
                text = resp.text

            if status == 429 or status >= 500:
                if attempt < retries:
                    await asyncio.sleep((1.2 * (attempt + 1)) + random.uniform(0.3, 0.9))
                    continue
            return status, text
        except Exception:
            if attempt < retries:
                await asyncio.sleep(0.8 * (attempt + 1))
                continue
            return 0, ""
    return 0, ""


async def _enrich_job_detail(
    client: httpx.AsyncClient,
    semaphore: asyncio.Semaphore,
    job: JobListing,
    idx: int,
) -> None:
    """Fetch full JD, apply URL, and applicant count from LinkedIn guest jobPosting endpoint."""
    li_id = extract_linkedin_job_id(job.url)
    if not li_id:
        for tag in job.tags:
            if tag.startswith("li_id:"):
                li_id = tag.split(":", 1)[1]
                break
    if not li_id:
        return

    async with semaphore:
        if idx > 0:
            await asyncio.sleep(random.uniform(0.45, 0.95))
        detail_url = LINKEDIN_DETAIL_URL.format(job_id=li_id)
        status, html_text = await _stealth_get(
            client,
            detail_url,
            headers=_build_browser_headers(idx),
            timeout=min(REQUEST_TIMEOUT, 10.0),
            retries=1,
        )
        if status != 200 or not html_text:
            return

        detail = parse_linkedin_job_detail_html(html_text, fallback_url=job.apply_url)
        if detail.get("description"):
            job.description = detail["description"]
        if detail.get("location"):
            job.location = detail["location"]
        if detail.get("posted_ago"):
            job.posted_ago = detail["posted_ago"]
        if detail.get("applicant_count") is not None:
            job.applicant_count = detail["applicant_count"]
        job.low_competition = bool(detail.get("low_competition"))
        if detail.get("apply_url") and detail["apply_url"] != job.apply_url:
            job.apply_url = detail["apply_url"]
            if any(d in job.apply_url.lower() for d in ("greenhouse.io", "lever.co", "ashbyhq.com")):
                job.contact_method = "Direct ATS (Free)"
        if detail.get("extracted_email") and not job.extracted_email:
            job.extracted_email = detail["extracted_email"]
            job.contact_method = "email"
            job.apply_url = f"mailto:{detail['extracted_email']}"
        if detail.get("budget") and detail["budget"] != "Not specified":
            job.budget = detail["budget"]
        job.tags = [t for t in job.tags if not t.startswith("li_id:")]
        if job.low_competition and "Low Competition" not in job.tags:
            job.tags.append("Low Competition")


async def fetch_linkedin_guest_jobs(
    client: httpx.AsyncClient,
    fresh_only: bool = False,
    time_window: str | None = None,
    fetch_details: bool = True,
    max_detail_fetches: int = 12,
) -> list[JobListing]:
    """Fetch remote developer jobs from LinkedIn's unauthenticated guest endpoint."""
    effective_window = "r3600" if fresh_only else (time_window or LINKEDIN_TIME_WINDOW or "r3600")
    jobs: list[JobListing] = []
    seen_urls: set[str] = set()

    for idx, query in enumerate(LINKEDIN_QUERIES):
        if idx > 0:
            await asyncio.sleep(random.uniform(0.9, 1.7))

        params = {
            "keywords": query,
            "f_WT": "2",
            "f_TPR": effective_window,
            "start": "0",
        }
        status, html_text = await _stealth_get(
            client,
            LINKEDIN_GUEST_URL,
            params=params,
            headers=_build_browser_headers(idx),
            timeout=min(REQUEST_TIMEOUT, 10.0),
            retries=2,
        )
        if status == 429:
            print("[WARN] LinkedIn guest rate limit (429) hit; gracefully preserving fetched leads.")
            break
        if status != 200 or not html_text:
            continue

        for job in parse_linkedin_guest_html(html_text, query_label=query):
            norm = job.url.rstrip("/").lower()
            if norm not in seen_urls:
                seen_urls.add(norm)
                jobs.append(job)

    if fetch_details and jobs:
        sem = asyncio.Semaphore(2)
        targets = jobs[:max_detail_fetches]
        await asyncio.gather(
            *[_enrich_job_detail(client, sem, job, i) for i, job in enumerate(targets)],
            return_exceptions=True,
        )

    for job in jobs:
        job.tags = [t for t in job.tags if not t.startswith("li_id:")]

    return jobs
