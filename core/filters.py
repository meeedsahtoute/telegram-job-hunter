"""Pre-scoring anti-paywall, anti-middleman, role blacklist, and stack pre-filter."""

from __future__ import annotations

import re
from dataclasses import dataclass

from core.local_brain import check_hard_nuke
from core.xray import XRayStats, xray_candidates
from sources.models import JobListing

STACK_MATCH_RE = re.compile(
    r"\b("
    r"next\.?js|react(?:\.?js)?|typescript|javascript|laravel|php|mysql|postgres(?:ql)?|"
    r"python|tailwind(?:\s*css)?|rust|kotlin|android(?:\s+tv)?|flutter|dart|react\s+native|"
    r"webgl|automation|full[\s-]?stack|fullstack|frontend|front-end|backend|back-end|"
    r"web\s+dev(?:eloper|elopment)?|software\s+engineer|software\s+developer|"
    r"api|scrap(?:e|er|ing)|telegram\s+bot|bug\s+fix|bounty|algora|"
    r"ui/ux|figma|design\s+system|llm|rag|machine\s+learning|data\s+engineer"
    r")\b",
    re.IGNORECASE,
)


@dataclass
class FilterStats:
    total_checked: int = 0
    kept: int = 0
    paywalls_blocked: int = 0
    role_blacklisted: int = 0
    geo_locked: int = 0
    off_stack: int = 0
    xray_stats: XRayStats | None = None


def matches_developer_stack(job: JobListing) -> bool:
    combined = f"{job.title}\n{' '.join(job.tags)}\n{job.description}"
    return bool(STACK_MATCH_RE.search(combined))


async def filter_candidates(
    jobs: list[JobListing],
    follow_redirects: bool = True,
    xray_limit: int = 15,
) -> tuple[list[JobListing], list[tuple[JobListing, str]], FilterStats]:
    """
    Apply hard-nuke filters, stack relevance check, and Deep Link X-Ray on top links.

    Returns (kept_jobs, rejected_pairs[(job, reason)], stats).
    """
    stats = FilterStats(total_checked=len(jobs))
    stage1_passed: list[JobListing] = []
    rejected: list[tuple[JobListing, str]] = []

    for job in jobs:
        reason = check_hard_nuke(job)
        if reason == "paywall":
            stats.paywalls_blocked += 1
            rejected.append((job, "paywall"))
            continue
        if reason == "role_blacklist":
            stats.role_blacklisted += 1
            rejected.append((job, "role_blacklist"))
            continue
        if reason == "geo_locked":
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

    passed, nuked, xray_stats = await xray_candidates(stage1_passed, max_candidates=xray_limit)
    stats.xray_stats = xray_stats
    for rej in nuked:
        stats.paywalls_blocked += 1
        rejected.append((rej, "paywall_redirect"))

    stats.kept = len(passed)
    return passed, rejected, stats
