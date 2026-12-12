"""Unit tests for LocalBrain scoring, metadata sanitization, PDF CV, and Mini-CRM."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from bot.telegram_bot import (
    build_lead_keyboard,
    format_lead_message,
    format_pipeline_message,
)
from core.cv_generator import generate_tailored_cv_pdf, inspect_cv_adaptation
from core.db import (
    blacklist_company,
    get_blacklisted_company_norms,
    get_due_followups,
    get_pipeline_summary,
    init_db,
    mark_followup_sent,
    record_user_lead,
    update_user_lead_status,
)
from core.local_brain import check_hard_nuke, score_and_analyze_job
from sources.linkedin_guest import parse_linkedin_guest_html
from sources.models import JobListing


def test_outreach_pitch_strips_scraper_metadata():
    li_html = """<ul><li>
      <h3 class="base-search-card__title">Senior Frontend Engineer (React / TypeScript)</h3>
      <h4 class="base-search-card__subtitle">Hebbia</h4>
      <span class="job-search-card__location">Remote EMEA</span>
      <time datetime="2026-12-09"></time>
      <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/987654/?trk=abc">View</a>
    </li></ul>"""
    li_jobs = parse_linkedin_guest_html(li_html, "Next.js Developer")
    assert len(li_jobs) == 1
    ev = score_and_analyze_job(li_jobs[0])
    pitch = ev["custom_pitch"]

    for forbidden in ("Search Track:", "Title:", "Company:", "Location:", "From your note"):
        assert forbidden not in pitch
    assert "Hebbia" in pitch


def test_hard_nuke_and_scoring_priorities():
    assert check_hard_nuke(JobListing("1", "React Dev", "Web", "https://upwork.com/1", "https://upwork.com/1", "apply")) == "paywall"
    assert check_hard_nuke(JobListing("2", "Technical Recruiter", "Web", "https://ex.com/2", "https://ex.com/2", "hiring")) == "role_blacklist"
    assert check_hard_nuke(JobListing("3", "Python Dev", "Web", "https://ex.com/3", "https://ex.com/3", "Must be US Only")) == "geo_locked"

    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    direct_job = JobListing(
        id="d1",
        title="[Hiring] Next.js + Laravel Developer",
        source="Hacker News",
        url="https://news.ycombinator.com/item?id=10",
        apply_url="mailto:cto@acme.io",
        description="Remote Next.js, TypeScript, Laravel backend. Email cto@acme.io.",
        published=(now - timedelta(minutes=25)).isoformat(),
        author="Acme",
        contact_method="email",
        extracted_email="cto@acme.io",
        budget="$4,000",
    )
    ev = score_and_analyze_job(direct_job, now=now)
    assert ev["match_score"] >= 85
    assert ev["ghost_risk_level"] == "Low"


def test_pdf_cv_generation_across_tracks():
    py_job = {"title": "Python Scraping Engineer", "description": "Python asyncio BeautifulSoup automation"}
    plan = inspect_cv_adaptation(py_job)
    assert plan["track"] == "python"
    assert plan["ordered_projects"][0]["name"].startswith("Telegram Job Hunter")
    pdf_bytes = generate_tailored_cv_pdf(py_job)
    assert pdf_bytes.startswith(b"%PDF-") and len(pdf_bytes) > 1000


def test_mini_crm_recruiter_sniper_applied_5d_and_blacklist(tmp_path):
    db_path = tmp_path / "crm.db"
    init_db(db_path)

    now = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)
    job = JobListing(
        id="crm_1",
        title="Full-Stack Engineer - Vercel",
        source="Greenhouse (Vercel)",
        url="https://job-boards.greenhouse.io/vercel/jobs/1",
        apply_url="https://job-boards.greenhouse.io/vercel/jobs/1",
        description="Next.js and TypeScript engineering.",
        published=now.isoformat(),
        author="Vercel",
        contact_method="Direct ATS (Free)",
    )
    ev = score_and_analyze_job(job, now=now)
    j_hash = record_user_lead("555", job, ev, status="sent", db_path=db_path)

    # Mark applied -> schedules +5d follow_up_due and updates keyboard button
    applied = update_user_lead_status("555", j_hash, "applied", now_dt=now, db_path=db_path)
    assert applied and applied["follow_up_due"]

    kb_new = build_lead_keyboard(j_hash, job.title, job.url, job.apply_url, "Direct ATS (Free)", None, status="sent", company="Vercel")
    kb_app = build_lead_keyboard(j_hash, job.title, job.url, job.apply_url, "Direct ATS (Free)", None, status="applied", company="Vercel")
    assert "🎯 Find Recruiter" in str(kb_new)
    assert "linkedin.com/search/results/people/" in str(kb_new)
    assert "🚫 Blacklist Company" in str(kb_new)
    assert "📄 Tailor CV (PDF)" in str(kb_new)
    assert "✉️ Cold Email / DM" in str(kb_new)
    assert "✅ Applied (Follow-up scheduled)" in str(kb_app)

    msg = format_lead_message(job.to_dict(), ev, status_label="applied")
    assert "Ghost Risk" in msg and "Low" in msg

    # Follow-up not due yet on day 0, due on day +6
    assert get_due_followups(chat_id="555", days=5, now=now, db_path=db_path) == []
    due = get_due_followups(chat_id="555", days=5, now=now + timedelta(days=6), db_path=db_path)
    assert len(due) == 1 and due[0]["job_hash"] == j_hash

    mark_followup_sent("555", j_hash, db_path=db_path)
    assert get_due_followups(chat_id="555", days=5, now=now + timedelta(days=6), db_path=db_path) == []

    # Company blacklist & pipeline view
    norm = blacklist_company("555", "Vercel", db_path=db_path)
    assert norm == "vercel"
    assert "vercel" in get_blacklisted_company_norms("555", db_path=db_path)

    summary = get_pipeline_summary("555", db_path=db_path)
    assert len(summary["applied_jobs"]) == 1
    assert len(summary["blacklisted_companies"]) == 1
    # Test default DB helper smoke formatting without error
    assert "Mini-CRM Pipeline" in format_pipeline_message("555")
