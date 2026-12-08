"""Strict anti-paywall, anti-middleman, role blacklist, and stack relevance filter."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

from config import REDIRECT_CHECK_TIMEOUT, USER_AGENT
from sources.models import JobListing

PAYWALL_DOMAINS: tuple[str, ...] = (
    "upwork.com",
    "freelancer.com",
    "fiverr.com",
    "toptal.com",
    "flexjobs.com",
    "bark.com",
    "thumbtack.com",
    "guru.com",
    "peopleperhour.com",
)

PAYWALL_PHRASES_RE = re.compile(
    r"("
    r"connects\s+required|paid\s+membership|subscribe\s+to\s+apply|"
    r"upgrade\s+to\s+apply|buy\s+connects|pay\s+to\s+(?:apply|bid|contact)|"
    r"membership\s+required\s+to\s+contact|upwork\.com|freelancer\.com|fiverr\.com|"
    r"toptal\.com|flexjobs\.com|bark\.com|thumbtack\.com|guru\.com"
    r")",
    re.IGNORECASE,
)

# Hard non-engineering role blacklist checked strictly against listing title
ROLE_BLACKLIST_RE = re.compile(
    r"\b("
    r"recruiter|talent\s+acquisition|sales|account\s+executive|marketing|"
    r"hr|human\s+resources|customer\s+support|customer\s+service|copywriter|"
    r"video\s+editor|virtual\s+assistant|tutor|nurse|"
    r"sdr|bdr|business\s+development|bookkeeper|accountant|content\s+writer|"
    r"social\s+media\s+manager|community\s+manager|data\s+entry"
    r")\b",
    re.IGNORECASE,
)

FOR_HIRE_TITLE_RE = re.compile(
    r"\[\s*for\s*hire\s*\]|\bfor\s+hire\b|\[\s*offer(?:ing)?\s*\]",
    re.IGNORECASE,
)

GEO_LOCK_RE = re.compile(
    r"\b("
    r"u\.?s\.?\s*only|u\.?s\.?\s*citizens?\s*only|must\s+be\s+based\s+in\s+(?:the\s+)?u\.?s\.?a?|"
    r"must\s+reside\s+in\s+(?:the\s+)?(?:u\.?s\.?a?|united\s+states)|"
    r"w[\s-]?2\s*only|uk\s+only|u\.?k\.?\s*only|security\s+clearance|"
    r"us\s+citizenship\s+required|canada\s+only|eu\s+citizens?\s+only|"
    r"authorized\s+to\s+work\s+in\s+(?:the\s+)?u\.?s\.?\s+only"
    r")\b",
    re.IGNORECASE,
)

# Mohammed Assahtout's developer stack + core engineering signals
STACK_MATCH_RE = re.compile(
    r"\b("
    r"next\.?js|react(?:\.?js)?|typescript|javascript|laravel|php|mysql|"
    r"python|tailwind(?:\s*css)?|rust|kotlin|android\s+tv|webgl|automation|"
    r"full[\s-]?stack|fullstack|frontend|front-end|backend|back-end|"
    r"web\s+dev(?:eloper|elopment)?|software\s+engineer|software\s+developer|"
    r"api\s+integration|scrap(?:e|er|ing)|telegram\s+bot|bug\s+fix|bounty"
    r")\b",
    re.IGNORECASE,
)

SAFE_DIRECT_HOSTS = frozenset(
    {
        "reddit.com",
        "www.reddit.com",
        "old.reddit.com",
        "news.ycombinator.com",
        "github.com",
    }
)


@dataclass
class FilterStats:
    total_checked: int = 0
    kept: int = 0
    paywalls_blocked: int = 0
    role_blacklisted: int = 0
    geo_locked: int = 0
    off_stack: int = 0


def _contains_paywall_domain(url_or_text: str) -> bool:
    lower = (url_or_text or "").lower()
    if any(dom in lower for dom in PAYWALL_DOMAINS):
        return True
    return False


def _has_paywall_signal(job: JobListing) -> bool:
    combined = f"{job.url}\n{job.apply_url}\n{job.title}\n{job.description}"
    if _contains_paywall_domain(combined):
        return True
    return bool(PAYWALL_PHRASES_RE.search(combined))


def has_blacklisted_role(title: str) -> bool:
    if not title:
        return True
    if FOR_HIRE_TITLE_RE.search(title):
        return True
    return bool(ROLE_BLACKLIST_RE.search(title))


def is_geo_locked(job: JobListing) -> bool:
    combined = f"{job.title}\n{job.description}"
    return bool(GEO_LOCK_RE.search(combined))


def matches_developer_stack(job: JobListing) -> bool:
    # Require stack signal in title or description; for Reddit/Bounties/APIs, check combined text
    combined = f"{job.title}\n{' '.join(job.tags)}\n{job.description}"
    return bool(STACK_MATCH_RE.search(combined))


async def _resolves_to_paywall(
    client: httpx.AsyncClient,
    url: str,
    semaphore: asyncio.Semaphore,
) -> bool:
    """Follow redirects briefly to ensure URL does not land on a paywalled platform."""
    if not url or url.startswith("mailto:"):
        return False

    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if not host or parsed.scheme not in ("http", "https"):
        return False
    if _contains_paywall_domain(host):
        return True
    if any(host == safe or host.endswith(f".{safe}") for safe in SAFE_DIRECT_HOSTS):
        return False

    headers = {"User-Agent": USER_AGENT}
    async with semaphore:
        try:
            resp = await client.head(
                url,
                headers=headers,
                follow_redirects=True,
                timeout=REDIRECT_CHECK_TIMEOUT,
            )
            final_url = str(resp.url)
            if _contains_paywall_domain(final_url):
                return True
            if resp.status_code in (403, 405):
                async with client.stream(
                    "GET",
                    url,
                    headers=headers,
                    follow_redirects=True,
                    timeout=REDIRECT_CHECK_TIMEOUT,
                ) as get_resp:
                    if _contains_paywall_domain(str(get_resp.url)):
                        return True
        except Exception:
            # Network hiccup on redirect probe shouldn't drop a potentially valid lead
            return False

    return False


async def filter_candidates(
    jobs: list[JobListing], follow_redirects: bool = True
) -> tuple[list[JobListing], list[tuple[JobListing, str]], FilterStats]:
    """
    Apply strict paywall killer, role blacklist, geo-lock filter, and stack check.

    Returns (kept_jobs, rejected_pairs[(job, reason)], stats).
    """
    stats = FilterStats(total_checked=len(jobs))
    stage1_passed: list[JobListing] = []
    rejected: list[tuple[JobListing, str]] = []

    for job in jobs:
        if _has_paywall_signal(job):
            stats.paywalls_blocked += 1
            rejected.append((job, "paywall"))
            continue
        if has_blacklisted_role(job.title):
            stats.role_blacklisted += 1
            rejected.append((job, "role_blacklist"))
            continue
        if is_geo_locked(job):
            stats.geo_locked += 1
            rejected.append((job, "geo_locked"))
            continue
        if not matches_developer_stack(job):
            stats.off_stack += 1
            rejected.append((job, "off_stack"))
            continue
        stage1_passed.append(job)

    if not follow_redirects or not stage1_passed:
        stats.kept = len(stage1_passed)
        return stage1_passed, rejected, stats

    # Follow redirects concurrently on external apply/listing URLs
    semaphore = asyncio.Semaphore(8)
    kept: list[JobListing] = []
    async with httpx.AsyncClient(follow_redirects=True) as client:
        checks = await asyncio.gather(
            *[
                _resolves_to_paywall(client, job.apply_url or job.url, semaphore)
                for job in stage1_passed
            ],
            return_exceptions=True,
        )

    for job, is_paywall in zip(stage1_passed, checks):
        if is_paywall is True:
            stats.paywalls_blocked += 1
            rejected.append((job, "paywall_redirect"))
        else:
            kept.append(job)

    stats.kept = len(kept)
    return kept, rejected, stats
