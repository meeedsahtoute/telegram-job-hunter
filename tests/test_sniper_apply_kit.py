"""Tests for Sniper + One-Click Apply Kit (LinkedIn detail/low-comp, Watchlist, AI scorer, Anti-hallucination PDF, Outreach)."""

from __future__ import annotations

import asyncio
import json

import httpx

from bot.telegram_bot import build_lead_keyboard, format_lead_message
from core.ai_scorer import (
    evaluate_job_with_ai,
    generate_outreach_kit,
    normalize_ai_score_payload,
    validate_tailored_cv_against_master,
)
from core.cv_generator import (
    build_cv_filename,
    generate_tailored_cv_pdf_async,
    render_jakes_resume_html,
)
from core.cv_profile import load_master_cv
from core.local_brain import score_and_analyze_job
from sources.ats_sniper import load_watchlist, update_watchlist
from sources.linkedin_guest import (
    fetch_linkedin_guest_jobs,
    parse_applicant_count,
    parse_linkedin_job_detail_html,
)
from sources.models import JobListing


class _FakeLLMProvider:
    name = "fake-gemini-flash"

    def __init__(self, payload: dict):
        self.payload = payload

    async def generate_json(self, prompt: str, **kwargs):
        return self.payload


def test_linkedin_applicant_count_and_detail_parser():
    assert parse_applicant_count("5 applicants") == (5, True)
    assert parse_applicant_count("1 applicant") == (1, True)
    assert parse_applicant_count("14 applicants") == (14, False)
    assert parse_applicant_count("Be among the first 25 applicants") == (25, False)
    assert parse_applicant_count("Over 200 applicants") == (200, False)

    detail_html = """
    <html><body>
      <h2 class="top-card-layout__title">Senior Python Engineer</h2>
      <a class="topcard__org-name-link">Modal Labs</a>
      <span class="topcard__flavor--bullet">Remote - Worldwide</span>
      <span class="posted-time-ago__text">32 minutes ago</span>
      <span class="num-applicants__caption">4 applicants</span>
      <code id="applyUrl"><!--"https://jobs.ashbyhq.com/modal/abc-123"--></code>
      <div class="show-more-less-html__markup">
        Build async Python pipelines. Salary: $130k - $160k. Reach out to jobs@modal.com.
      </div>
    </body></html>
    """
    parsed = parse_linkedin_job_detail_html(
        detail_html, fallback_url="https://www.linkedin.com/jobs/view/999"
    )
    assert parsed["applicant_count"] == 4
    assert parsed["low_competition"] is True
    assert parsed["posted_ago"] == "32 minutes ago"
    assert parsed["apply_url"] == "https://jobs.ashbyhq.com/modal/abc-123"
    assert parsed["extracted_email"] == "jobs@modal.com"
    assert "$130k" in parsed["budget"]


def test_linkedin_guest_first_hour_sniper_fetch_mock(monkeypatch):
    import sources.linkedin_guest as li_mod

    monkeypatch.setattr(li_mod, "LINKEDIN_QUERIES", ("Python Automation Engineer",))
    captured_params = []

    search_html = """<ul><li>
      <div data-entity-urn="urn:li:jobPosting:44556677"></div>
      <h3 class="base-search-card__title">Python Automation Engineer</h3>
      <h4 class="base-search-card__subtitle">Acme AI</h4>
      <span class="job-search-card__location">Remote Worldwide</span>
      <time datetime="2026-12-12">18 minutes ago</time>
      <a class="base-card__full-link" href="https://www.linkedin.com/jobs/view/python-automation-44556677?trk=x">View</a>
    </li></ul>"""

    detail_html = """
    <span class="num-applicants__caption">6 applicants</span>
    <span class="posted-time-ago__text">18 minutes ago</span>
    <div class="show-more-less-html__markup">Async Python, httpx, Playwright, SQLite.</div>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "seeMoreJobPostings" in url:
            captured_params.append(dict(request.url.params))
            return httpx.Response(200, text=search_html)
        if "jobPosting/44556677" in url:
            return httpx.Response(200, text=detail_html)
        return httpx.Response(404)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await fetch_linkedin_guest_jobs(client)

    jobs = asyncio.run(run())
    assert len(jobs) == 1
    assert captured_params[0]["f_TPR"] == "r3600"
    assert jobs[0].applicant_count == 6
    assert jobs[0].low_competition is True
    assert "Playwright" in jobs[0].description


def test_watchlist_load_and_update(tmp_path):
    wl_path = tmp_path / "companies_watchlist.json"
    wl_path.write_text(
        json.dumps({"greenhouse": ["vercel"], "lever": ["neon"], "ashby": ["linear"]}),
        encoding="utf-8",
    )
    loaded = load_watchlist(wl_path)
    assert loaded["greenhouse"] == ("vercel",)

    changed, updated = update_watchlist("greenhouse", "stripe", action="add", path=wl_path)
    assert changed is True
    assert "stripe" in updated["greenhouse"]

    changed2, updated2 = update_watchlist("greenhouse", "vercel", action="remove", path=wl_path)
    assert changed2 is True
    assert "vercel" not in updated2["greenhouse"]


def test_master_cv_sample_template_generation(tmp_path):
    cv_path = tmp_path / "master_cv.json"
    assert not cv_path.exists()
    cv = load_master_cv(path=cv_path, create_if_missing=True)
    assert cv_path.exists()
    assert cv["profile"]["full_name"]
    assert len(cv["projects"]) >= 1


def test_ai_scorer_strict_json_and_fallback():
    job = JobListing(
        id="ai_1",
        title="Full-Stack Engineer (Next.js / Python) - Linear",
        source="Ashby (Linear)",
        url="https://jobs.ashbyhq.com/linear/1",
        apply_url="https://jobs.ashbyhq.com/linear/1",
        description="Remote worldwide. Build Next.js, TypeScript, and Python tooling. $120k-$150k.",
        author="Linear",
        contact_method="Direct ATS (Free)",
        location="Worldwide",
        applicant_count=5,
        low_competition=True,
        posted_ago="25 minutes ago",
    )
    local_ev = score_and_analyze_job(job)
    fake_llm = _FakeLLMProvider(
        {
            "match_score": 91,
            "fit_summary": "Strong match across Next.js, TypeScript, and Python automation projects.",
            "missing_skills": ["Kubernetes", "Go"],
            "salary_extracted": "$120k-$150k",
            "remote_eligibility": "Worldwide",
        }
    )
    verdict = asyncio.run(evaluate_job_with_ai(job, local_ev, provider=fake_llm))
    assert verdict["match_score"] == 91
    assert verdict["missing_skills"] == ["Kubernetes", "Go"]
    assert verdict["salary_extracted"] == "$120k-$150k"
    assert verdict["remote_eligibility"] == "Worldwide"
    assert verdict["ai_engine"] == "fake-gemini-flash"

    # Also test fallback when provider returns None / invalid
    norm = normalize_ai_score_payload({"match_score": 999, "missing_skills": ["A", "B", "C", "D"]}, verdict)
    assert norm["match_score"] == 100
    assert len(norm["missing_skills"]) == 3


def test_anti_hallucination_cv_tailoring_and_pdf_generation():
    master_cv = load_master_cv()
    hallucinated_llm_output = {
        "headline": "Senior Next.js & Python Engineer",
        "summary": "Delivered scalable Next.js, TypeScript, and Python automation applications.",
        "ordered_skills": ["TypeScript", "Python", "FakeQuantumTool", "Next.js"],
        "experience_bullets": [
            {
                "company": "Google (INVENTED)",
                "bullets": ["Invented role that must be rejected."],
            },
            {
                "company": "Joepify",
                "bullets": ["Shipped Next.js, TypeScript, and Laravel production features remotely."],
            },
        ],
        "projects_order": [
            {"name": "Fake Blockchain Unicorn", "bullets": ["Must be ignored"]},
            {"name": "Telegram Job Hunter - Autonomous Job Intelligence Engine", "bullets": ["Built async Python scraper."]},
        ],
    }
    validated = validate_tailored_cv_against_master(
        hallucinated_llm_output, master_cv, "Next.js TypeScript Python"
    )
    companies = [e["company"] for e in validated["experience"]]
    assert companies == ["Joepify"]
    assert "FakeQuantumTool" not in validated["ordered_skills"]
    assert all(p["name"] != "Fake Blockchain Unicorn" for p in validated["projects"])

    html_out = render_jakes_resume_html(validated)
    assert "<table" not in html_out.lower()
    assert "Joepify" in html_out

    job = {
        "title": "Python Engineer - Vercel",
        "company": "Vercel",
        "description": "Python, Playwright, TypeScript, Next.js",
    }
    assert build_cv_filename(job) == "CV_Vercel_Python_Engineer.pdf"

    pdf_bytes, meta = asyncio.run(
        generate_tailored_cv_pdf_async(
            job,
            master_cv=master_cv,
            provider=_FakeLLMProvider(hallucinated_llm_output),
        )
    )
    assert pdf_bytes.startswith(b"%PDF-")
    assert len(pdf_bytes) > 1500
    assert meta["filename"] == "CV_Vercel_Python_Engineer.pdf"


def test_outreach_kit_constraints_and_telegram_card():
    job = {
        "title": "Full-Stack Engineer - Supabase",
        "company": "Supabase",
        "source": "Ashby (Supabase)",
        "location": "Remote Worldwide",
        "applicant_count": 7,
        "low_competition": True,
        "posted_ago": "19m ago",
        "description": "Next.js, TypeScript, PostgreSQL, Python.",
    }
    kit = asyncio.run(generate_outreach_kit(job, provider=None))
    assert kit["email_subject"]
    assert len(kit["cold_email"].splitlines()) <= 5
    assert len(kit["linkedin_dm"]) <= 300

    analysis = {
        "match_score": 88,
        "freshness_label": "19m ago",
        "remote_eligibility": "Worldwide",
        "salary_extracted": "$140k",
        "fit_summary": "Direct match on Next.js, TypeScript, and async Python.",
        "missing_skills": ["PostgreSQL"],
        "ghost_risk_level": "Low",
        "ghost_reason": "",
    }
    card = format_lead_message(job, analysis)
    assert "Low Competition" in card
    assert "7 applicants" in card
    assert "Worldwide" in card
    assert "AI Fit:" in card
    assert "Missing Skills:" in card
    assert "$140k" in card

    kb = build_lead_keyboard(
        "hash123",
        job["title"],
        "https://jobs.ashbyhq.com/supabase/1",
        "https://jobs.ashbyhq.com/supabase/1",
        "Direct ATS (Free)",
        None,
        company="Supabase",
    )
    kb_str = str(kb)
    assert "📄 Tailor CV (PDF)" in kb_str
    assert "✉️ Cold Email / DM" in kb_str
    assert "✅ Mark Applied" in kb_str
    assert "🚫 Blacklist Company" in kb_str
