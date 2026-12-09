"""Unit tests for core.intelligence (fuzzy deduplication & ghost-job scoring)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from core.intelligence import assess_ghost_risk, deduplicate_jobs_fuzzy
from sources.models import JobListing


def test_fuzzy_dedup_prefers_direct_ats_over_linkedin():
    li_job = JobListing(
        id="li_1",
        title="Senior Full-Stack Engineer (Remote) - Vercel Inc.",
        source="LinkedIn Guest",
        url="https://www.linkedin.com/jobs/view/12345",
        apply_url="https://www.linkedin.com/jobs/view/12345",
        description="Remote Senior Full-Stack Engineer role at Vercel Inc.",
        author="Vercel Inc.",
        contact_method="direct_apply",
    )
    ats_job = JobListing(
        id="gh_1",
        title="Senior Full-Stack Engineer - Vercel",
        source="Greenhouse (Vercel)",
        url="https://job-boards.greenhouse.io/vercel/jobs/999",
        apply_url="https://job-boards.greenhouse.io/vercel/jobs/999",
        description="Join Vercel engineering to build Next.js edge developer infrastructure worldwide.",
        author="Vercel",
        contact_method="Direct ATS (Free)",
    )
    distinct_job = JobListing(
        id="gh_2",
        title="Staff Rust Systems Engineer - Vercel",
        source="Greenhouse (Vercel)",
        url="https://job-boards.greenhouse.io/vercel/jobs/888",
        apply_url="https://job-boards.greenhouse.io/vercel/jobs/888",
        description="Build Rust build tooling.",
        author="Vercel",
        contact_method="Direct ATS (Free)",
    )

    deduped, removed = deduplicate_jobs_fuzzy([li_job, ats_job, distinct_job])
    assert removed == 1
    assert len(deduped) == 2
    urls = {j.url for j in deduped}
    assert "https://job-boards.greenhouse.io/vercel/jobs/999" in urls
    assert "https://www.linkedin.com/jobs/view/12345" not in urls
    assert "https://job-boards.greenhouse.io/vercel/jobs/888" in urls


def test_fuzzy_dedup_prefers_direct_email_over_aggregator():
    agg = JobListing(
        id="agg_1",
        title="Python Backend Developer - Neon",
        source="RemoteOK",
        url="https://remoteok.com/1",
        apply_url="https://remoteok.com/1",
        description="Python Backend Developer",
        author="Neon",
        contact_method="direct_apply",
    )
    hn_email = JobListing(
        id="hn_1",
        title="Python Backend Developer",
        source="Hacker News",
        url="https://news.ycombinator.com/item?id=555",
        apply_url="mailto:founders@neon.tech",
        description="Neon is hiring a Python Backend Developer remotely. Email founders@neon.tech.",
        author="Neon Labs",
        contact_method="email",
        extracted_email="founders@neon.tech",
    )

    deduped, removed = deduplicate_jobs_fuzzy([agg, hn_email])
    assert removed == 1
    assert len(deduped) == 1
    assert deduped[0].contact_method == "email"


def test_ghost_risk_low_medium_high():
    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    fresh = JobListing("1", "Next.js Engineer", "Greenhouse", "https://ex.com/1", "https://ex.com/1", "Build Next.js app.")
    low = assess_ghost_risk(fresh, age_hours=4.0, now=now)
    assert low.level == "Low" and low.penalty == 0

    evergreen = JobListing(
        "2",
        "Software Engineer",
        "RemoteOK",
        "https://ex.com/2",
        "https://ex.com/2",
        "Evergreen requisition: join our talent pool for future opportunities.",
    )
    med = assess_ghost_risk(evergreen, age_hours=10.0, now=now)
    assert med.level == "Medium" and med.penalty == 10

    stale_repost = JobListing(
        "3",
        "Backend Engineer",
        "Lever",
        "https://ex.com/3",
        "https://ex.com/3",
        "Join our always accepting applications pipeline.",
    )
    high = assess_ghost_risk(
        stale_repost,
        age_hours=34 * 24,
        pool_meta=((now - timedelta(days=18)).isoformat(), 4),
        now=now,
    )
    assert high.level == "High" and high.penalty == 20
