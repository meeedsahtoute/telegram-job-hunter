"""Deep Link X-Ray: fast async redirect inspection, ATS detection, and email harvesting."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from config import REDIRECT_CHECK_TIMEOUT, USER_AGENT
from core.local_brain import FREE_ATS_DOMAINS, PAYWALL_DOMAINS
from sources.models import JobListing, extract_email

SKIP_XRAY_HOSTS = frozenset(
    {
        "reddit.com",
        "www.reddit.com",
        "old.reddit.com",
        "news.ycombinator.com",
        "github.com",
        "console.algora.io",
        "algora.io",
    }
)

MAILTO_RE = re.compile(r"mailto:([a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,24})", re.IGNORECASE)


@dataclass
class XRayStats:
    inspected: int = 0
    paywalls_killed: int = 0
    ats_detected: int = 0
    emails_harvested: int = 0


def _contains_paywall(url: str) -> bool:
    lower = (url or "").lower()
    return any(dom in lower for dom in PAYWALL_DOMAINS)


def _detect_free_ats(url: str) -> str | None:
    lower = (url or "").lower()
    for dom in FREE_ATS_DOMAINS:
        if dom in lower:
            return dom
    return None


async def _probe_single_job(
    client: httpx.AsyncClient,
    job: JobListing,
    semaphore: asyncio.Semaphore,
    stats: XRayStats,
) -> bool:
    """Return True if job passes X-Ray (mutating job with harvested email/final URL), False if paywall."""
    target = (job.apply_url or job.url or "").strip()
    if not target or target.startswith("mailto:"):
        return True

    parsed = urlparse(target)
    host = (parsed.hostname or "").lower()
    if not host or parsed.scheme not in ("http", "https"):
        return True

    if _contains_paywall(target):
        stats.paywalls_killed += 1
        return False

    if any(host == safe or host.endswith(f".{safe}") for safe in SKIP_XRAY_HOSTS):
        return True

    async with semaphore:
        stats.inspected += 1
        try:
            resp = await client.get(
                target,
                headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8"},
                follow_redirects=True,
                timeout=REDIRECT_CHECK_TIMEOUT,
            )
            final_url = str(resp.url)
            if _contains_paywall(final_url):
                stats.paywalls_killed += 1
                return False

            if _detect_free_ats(final_url):
                stats.ats_detected += 1
                job.apply_url = final_url
                if job.contact_method == "direct_apply":
                    job.contact_method = "direct_ats"

            # Harvest hidden mailto: or direct contact email from HTML landing page
            if not job.extracted_email and "text/html" in (resp.headers.get("content-type") or "").lower():
                html_chunk = resp.text[:160_000]
                harvested = None
                mailto_match = MAILTO_RE.search(html_chunk)
                if mailto_match:
                    harvested = extract_email(mailto_match.group(1))
                if not harvested:
                    soup = BeautifulSoup(html_chunk, "html.parser")
                    for anchor in soup.select("a[href^='mailto:']"):
                        href = str(anchor.get("href") or "")
                        cand = extract_email(href.replace("mailto:", "", 1).split("?")[0])
                        if cand:
                            harvested = cand
                            break
                    if not harvested:
                        body_text = soup.get_text(" ", strip=True)[:5000]
                        harvested = extract_email(body_text)

                if harvested:
                    job.extracted_email = harvested
                    job.contact_method = "email"
                    job.apply_url = f"mailto:{harvested}"
                    stats.emails_harvested += 1
        except Exception:
            # Never drop a potentially legitimate remote job on a slow landing page
            return True

    return True


async def xray_candidates(
    jobs: list[JobListing],
    max_candidates: int = 15,
) -> tuple[list[JobListing], list[JobListing], XRayStats]:
    """
    Inspect top candidate links via fast async GET:
    - Nuke paywall redirect traps
    - Detect direct free ATS portals (Greenhouse, Lever, Ashby, Workable)
    - Harvest hidden mailto/founder emails on landing pages
    """
    stats = XRayStats()
    if not jobs:
        return [], [], stats

    head = jobs[:max_candidates]
    tail = jobs[max_candidates:]
    semaphore = asyncio.Semaphore(6)

    async with httpx.AsyncClient(follow_redirects=True, timeout=REDIRECT_CHECK_TIMEOUT) as client:
        outcomes = await asyncio.gather(
            *[_probe_single_job(client, job, semaphore, stats) for job in head],
            return_exceptions=True,
        )

    passed: list[JobListing] = []
    nuked: list[JobListing] = []
    for job, ok in zip(head, outcomes):
        if ok is False:
            nuked.append(job)
        else:
            passed.append(job)

    passed.extend(tail)
    return passed, nuked, stats
