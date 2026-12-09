"""Intelligence layer: cross-source fuzzy deduplication & Ghost-Job risk scoring."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, timezone
from difflib import SequenceMatcher

try:
    from rapidfuzz import fuzz

    def _similarity_ratio(a: str, b: str) -> float:
        return float(fuzz.token_sort_ratio(a, b))
except ImportError:
    def _similarity_ratio(a: str, b: str) -> float:
        return SequenceMatcher(None, a, b).ratio() * 100.0

from sources.models import JobListing

EVERGREEN_COPY_RE = re.compile(
    r"\b("
    r"evergreen\s+requisition|always\s+accepting\s+applications|"
    r"talent\s+pool|future\s+opportunities|ongoing\s+pipeline|"
    r"general\s+interest\s+application|always\s+looking\s+for\s+great|"
    r"building\s+our\s+bench"
    r")\b",
    re.IGNORECASE,
)

SENIORITY_NOISE_RE = re.compile(r"\b(remote|worldwide|emea|global|full[\s-]?time)\b", re.IGNORECASE)


@dataclass
class GhostAssessment:
    level: str  # "Low" | "Medium" | "High"
    penalty: int
    reasons: list[str]

    @property
    def has_warning(self) -> bool:
        return self.level in ("Medium", "High")


def normalize_company(company: str) -> str:
    cleaned = re.sub(
        r"\b(inc|llc|ltd|corp|corporation|sarl|gmbh|labs|technologies|co)\b",
        "",
        (company or "").lower(),
    )
    return re.sub(r"[^a-z0-9]+", " ", cleaned).strip()


def normalize_title(title: str, company: str = "") -> str:
    cleaned = re.sub(r"^\s*\[[^\]]+\]\s*", "", (title or "").lower()).strip()
    if company:
        comp_l = company.strip().lower()
        if cleaned.endswith(f" - {comp_l}"):
            cleaned = cleaned[: -len(comp_l) - 3].strip()
    cleaned = SENIORITY_NOISE_RE.sub(" ", cleaned)
    return re.sub(r"[^a-z0-9]+", " ", cleaned).strip()


def _source_priority(job: JobListing) -> tuple[int, int]:
    """Higher tuple wins when deduplicating cross-source duplicates."""
    method_rank = {
        "email": 6,
        "reddit_dm": 5,
        "Direct ATS (Free)": 4,
        "direct_ats": 4,
        "github_issue": 3,
        "algora_bounty": 3,
        "direct_apply": 1,
    }.get(job.contact_method, 0)
    return (method_rank, len(job.description or ""))


def deduplicate_jobs_fuzzy(
    jobs: list[JobListing],
    threshold: float = 88.0,
) -> tuple[list[JobListing], int]:
    """
    Deduplicate cross-source duplicates by normalized company + fuzzy title ratio.

    Returns (deduped_jobs, duplicates_removed_count).
    """
    kept: list[JobListing] = []
    kept_meta: list[tuple[str, str]] = []
    removed = 0

    for job in jobs:
        comp = normalize_company(job.author)
        title = normalize_title(job.title, job.author)
        if not title:
            kept.append(job)
            kept_meta.append((comp, title))
            continue

        matched_idx: int | None = None
        for idx, (existing_comp, existing_title) in enumerate(kept_meta):
            if comp and existing_comp and comp != existing_comp:
                # Allow minor company suffix differences only when very close
                if _similarity_ratio(comp, existing_comp) < 85.0:
                    continue
            elif bool(comp) != bool(existing_comp):
                # Require stronger title similarity if one source omitted company
                if _similarity_ratio(title, existing_title) < 95.0:
                    continue

            if _similarity_ratio(title, existing_title) >= threshold:
                matched_idx = idx
                break

        if matched_idx is None:
            kept.append(job)
            kept_meta.append((comp, title))
        else:
            removed += 1
            if _source_priority(job) > _source_priority(kept[matched_idx]):
                kept[matched_idx] = job
                kept_meta[matched_idx] = (comp, title)

    return kept, removed


def assess_ghost_risk(
    job: JobListing,
    age_hours: float | None,
    pool_meta: tuple[str, int] | None = None,
    now: datetime | None = None,
) -> GhostAssessment:
    """Assess ghost-job probability (Low / Medium / High) from age, reposts & evergreen text."""
    points = 0
    reasons: list[str] = []

    if age_hours is not None:
        days = age_hours / 24.0
        if days > 30.0:
            points += 3
            reasons.append(f"Posted {int(days)}d ago (>30d)")
        elif days > 21.0:
            points += 2
            reasons.append(f"Posted {int(days)}d ago")

    combined = f"{job.title}\n{(job.description or '')[:1600]}"
    if EVERGREEN_COPY_RE.search(combined):
        points += 2
        reasons.append("Evergreen / talent-pool copy")

    if pool_meta:
        earliest_iso, seen_count = pool_meta
        try:
            earliest_dt = datetime.fromisoformat(earliest_iso.replace("Z", "+00:00"))
            if earliest_dt.tzinfo is None:
                earliest_dt = earliest_dt.replace(tzinfo=timezone.utc)
            ref = now or datetime.now(timezone.utc)
            span_days = (ref - earliest_dt.astimezone(timezone.utc)).total_seconds() / 86400.0
            if seen_count >= 2 and span_days >= 14.0:
                points += 2
                reasons.append(f"Reposted across {int(span_days)}d ({seen_count}x)")
            elif seen_count >= 5:
                points += 1
                reasons.append(f"Repeatedly seen ({seen_count}x)")
        except ValueError:
            pass

    if points >= 3:
        return GhostAssessment(level="High", penalty=20, reasons=reasons)
    if points == 2:
        return GhostAssessment(level="Medium", penalty=10, reasons=reasons)
    return GhostAssessment(level="Low", penalty=0, reasons=reasons)
