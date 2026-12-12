"""Tests for v5.0.0 features: Auto-Applier, Deep Recon Audit PDF, Voice Interviewer, and Gmail Sync."""

from __future__ import annotations

import asyncio
import http.server
import socketserver
import threading
from datetime import datetime, timedelta, timezone

import httpx

from bot.telegram_bot import build_lead_keyboard, format_pipeline_message
from core.auto_applier import (
    AutoApplyManager,
    _detect_blocker_from_text,
    answer_open_ended_question,
    load_apply_answers,
    match_deterministic_answer,
)
from core.cv_profile import load_master_cv
from core.db import (
    init_db,
    mark_stale_applied_as_ghosted,
    record_user_lead,
    update_user_lead_status,
)
from core.deep_recon import (
    detect_stack_signals,
    inspect_seo_and_security,
    resolve_company_domain,
    run_deep_recon,
)
from core.gmail_sync import (
    classify_email_reply,
    match_email_to_applied_lead,
    sync_gmail_and_ghosts,
)
from core.local_brain import score_and_analyze_job
from core.voice_interviewer import VoiceInterviewManager
from sources.models import JobListing


class _MockLLM:
    name = "mock-gemini-flash"

    def __init__(self, response: dict):
        self.response = response
        self.calls = 0

    async def generate_json(self, prompt: str, **kwargs):
        self.calls += 1
        return self.response


def test_auto_applier_deterministic_vs_ai_and_playwright_screenshot_gate(tmp_path):
    ans_path = tmp_path / "apply_answers.json"
    answers = load_apply_answers(path=ans_path, create_if_missing=True)
    assert ans_path.exists()
    assert match_deterministic_answer("Full Name *", answers)[0] == "full_name"
    assert match_deterministic_answer("Email Address", answers)[0] == "email"
    assert match_deterministic_answer("LinkedIn Profile", answers)[0] == "linkedin_url"
    assert match_deterministic_answer("Do you require visa sponsorship?", answers)[0] == "requires_sponsorship"
    assert match_deterministic_answer("Why do you want to work at Vercel?", answers) is None

    blocker = _detect_blocker_from_text("Please verify you are human (reCAPTCHA)", "https://apply.example.com")
    assert blocker is not None

    # Serve a local ATS-like HTML form over 127.0.0.1 to test real Playwright semantic fill + pre-submit pause
    form_html = """<!DOCTYPE html>
    <html><body>
      <h1>Apply to DemoCorp</h1>
      <form id="app-form" onsubmit="event.preventDefault(); document.getElementById('done').innerText='Application Submitted!';">
        <label for="name">Full Name *</label>
        <input id="name" name="name" type="text" required /><br/>
        <label for="email">Email *</label>
        <input id="email" name="email" type="email" required /><br/>
        <label for="resume">Resume/CV</label>
        <input id="resume" name="resume" type="file" /><br/>
        <label for="why">Why do you want to work here? *</label>
        <textarea id="why" name="why" required></textarea><br/>
        <button type="submit">Submit Application</button>
      </form>
      <div id="done"></div>
    </body></html>
    """

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(form_html.encode("utf-8"))

        def log_message(self, fmt, *args):
            pass

    server = socketserver.TCPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    try:
        mgr = AutoApplyManager(timeout_seconds=120)
        job = {
            "title": "Full-Stack Engineer - DemoCorp",
            "company": "DemoCorp",
            "apply_url": f"http://127.0.0.1:{port}/apply",
            "url": f"http://127.0.0.1:{port}/apply",
            "description": "Build Next.js and Python systems.",
        }
        mock_ai = _MockLLM({"answer": "I have shipped Next.js and async Python tooling in production."})

        async def _flow():
            sess = await mgr.start_session("100", "jobhash1", job, provider=mock_ai)
            assert sess.status == "awaiting_confirmation"
            assert sess.screenshot_bytes and sess.screenshot_bytes.startswith(b"\x89PNG")
            assert any(f["field"] == "full_name" for f in sess.filled_fields)
            assert any(f["field"] == "Resume / CV" for f in sess.filled_fields)
            assert mock_ai.calls == 2  # 1 tailored CV + 1 open-ended textarea (0 for static fields)

            submitted = await mgr.confirm_and_submit("100", "jobhash1")
            assert submitted is not None and submitted.status == "submitted"
            assert submitted.confirmation_screenshot_bytes is not None
            assert mgr.get_session("100", "jobhash1") is None

        asyncio.run(_flow())

        # Also test cancel cleans up session
        async def _cancel_flow():
            sess2 = await mgr.start_session("100", "jobhash2", job, provider=mock_ai)
            assert sess2.status == "awaiting_confirmation"
            assert await mgr.cancel_session("100", "jobhash2") is True
            assert mgr.get_session("100", "jobhash2") is None

        asyncio.run(_cancel_flow())
    finally:
        server.shutdown()
        server.server_close()


def test_open_ended_qa_fallback():
    ans, src = asyncio.run(
        answer_open_ended_question(
            "Describe a challenging engineering problem you solved",
            job={"title": "Python Engineer", "company": "Acme"},
            common_qa="## Describe a challenging engineering problem you solved.\nBuilt resilient async pipelines.",
            master_cv=load_master_cv(),
            provider=None,
        )
    )
    assert "async pipelines" in ans
    assert src == "qa-fallback"


def test_deep_recon_and_quick_wins_audit_pdf():
    job = {
        "title": "Full-Stack Engineer - AcmeCloud",
        "company": "AcmeCloud",
        "apply_url": "https://job-boards.greenhouse.io/acmecloud/jobs/1",
        "url": "https://job-boards.greenhouse.io/acmecloud/jobs/1",
        "extracted_email": "talent@acmecloud.io",
        "description": "Build Next.js and Python services.",
    }
    assert resolve_company_domain(job) == "acmecloud.io"

    html_home = """
    <html><head>
      <title>AcmeCloud — Developer Platform</title>
      <meta name="viewport" content="width=device-width, initial-scale=1" />
    </head><body>
      <script id="__NEXT_DATA__" type="application/json">{}</script>
      <a href="mailto:careers@acmecloud.io">Careers</a>
    </body></html>
    """
    hdrs = {"Server": "cloudflare", "Strict-Transport-Security": "max-age=31536000"}
    signals = detect_stack_signals(hdrs, html_home)
    assert "Next.js" in signals and "Cloudflare" in signals
    present, missing, seo = inspect_seo_and_security(hdrs, html_home)
    assert "HSTS" in present and "CSP" in missing
    assert seo["has_title"] is True and seo["has_meta_description"] is False

    def handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if u == "https://acmecloud.io":
            return httpx.Response(200, headers=hdrs, text=html_home)
        if "/sitemap.xml" in u:
            return httpx.Response(404)
        if "/robots.txt" in u or "/careers" in u or "/contact" in u or "/about" in u:
            return httpx.Response(200, text="Contact hr@acmecloud.io")
        if "dns.google" in u:
            return httpx.Response(200, json={"Answer": [{"data": "10 mx.acmecloud.io."}]})
        if u.endswith("api.github.com/orgs/acmecloud"):
            return httpx.Response(200, json={"login": "acmecloud"})
        if "/orgs/acmecloud/repos" in u:
            return httpx.Response(200, json=[{"name": "sdk", "language": "TypeScript", "stargazers_count": 42, "open_issues_count": 2}])
        if "/repos/acmecloud/sdk/issues" in u:
            return httpx.Response(200, json=[{"title": "Improve async retry jitter", "html_url": "https://github.com/acmecloud/sdk/issues/1"}])
        return httpx.Response(404)

    async def _run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await run_deep_recon(job, client=client, provider=None)

    report, pdf_bytes, filename = asyncio.run(_run())
    assert filename == "Quick_Wins_Audit_AcmeCloud.pdf"
    assert pdf_bytes.startswith(b"%PDF-")
    assert (pdf_bytes.count(b"/Type /Page") - pdf_bytes.count(b"/Type /Pages")) == 1
    assert report.mx_valid is True
    assert "talent@acmecloud.io" in report.discovered_emails
    assert report.github_org == "acmecloud"
    assert len(report.quick_wins) == 3
    assert len(report.linkedin_dm) <= 300
    assert "acmecloud.io" in report.cold_email_body


def test_voice_interviewer_4_turn_state_machine_and_scorecard():
    mgr = VoiceInterviewManager()
    job = {
        "title": "Senior Python Engineer - Modal",
        "company": "Modal",
        "description": "Async Python, distributed job execution, FastAPI, Docker.",
    }

    async def _run():
        sess, q1, _ = await mgr.start_interview("777", "h1", job, with_audio=False)
        assert sess.current_turn == 1 and "?" in q1

        r1 = await mgr.process_answer("777", text_answer="I built Telegram Job Hunter using asyncio, httpx, and SQLite with fuzzy deduplication.", with_audio=False)
        assert r1["completed"] is False and r1["next_turn"] == 2

        r2 = await mgr.process_answer("777", text_answer="We use exponential backoff, structured timeouts, and connection pooling.", with_audio=False)
        assert r2["completed"] is False and r2["next_turn"] == 3

        r3 = await mgr.process_answer("777", text_answer="I inspect logs, isolate 429 spikes, and reproduce locally with MockTransport.", with_audio=False)
        assert r3["completed"] is False and r3["next_turn"] == 4

        r4 = await mgr.process_answer("777", text_answer="I add regression pytest cases and alerting metrics on latency.", with_audio=False)
        assert r4["completed"] is True
        sc = r4["scorecard"]
        assert 1 <= sc["technical_accuracy"] <= 10
        assert 1 <= sc["communication_clarity"] <= 10
        assert 1 <= sc["star_structure"] <= 10
        assert sc["verdict"] in ("Hire", "Lean Hire", "No-Hire")
        assert len(sc["actionable_fixes"]) == 3
        assert mgr.get_session("777") is None

    asyncio.run(_run())


def test_gmail_sync_classification_and_30d_ghosting(tmp_path):
    assert classify_email_reply(
        subject="Invitation: Technical Interview with Vercel",
        sender="recruiting@vercel.com",
        snippet="Hi, we would love to schedule a call via Calendly next week.",
    ) == "interview"
    assert classify_email_reply(
        subject="Update on your application",
        sender="jobs@stripe.com",
        snippet="Unfortunately, we are not moving forward with your application at this time.",
    ) == "rejected"
    assert classify_email_reply(
        subject="Immediate Hire - Registration Fee Required",
        sender="hr@gmail.com",
        snippet="Please send money via crypto wallet USDT for equipment onboarding.",
        matched_company="Stripe",
    ) == "scam"
    assert classify_email_reply(
        subject="We received your application",
        sender="no-reply@ashbyhq.com",
        snippet="Thank you for applying to Linear.",
    ) == "ignore"

    db_path = tmp_path / "gmail_test.db"
    init_db(db_path)
    now = datetime.now(timezone.utc)

    job1 = JobListing("g1", "Backend Engineer - Vercel", "Greenhouse (Vercel)", "https://vercel.com/1", "https://vercel.com/1", "Python & Next.js", author="Vercel")
    job2 = JobListing("g2", "Frontend Engineer - Linear", "Ashby (Linear)", "https://linear.app/2", "https://linear.app/2", "React & TypeScript", author="Linear")
    job3 = JobListing("g3", "Old Role - GhostCorp", "Web", "https://ghostcorp.io/3", "https://ghostcorp.io/3", "Python", author="GhostCorp")

    for j, applied_dt in ((job1, now - timedelta(days=2)), (job2, now - timedelta(days=3)), (job3, now - timedelta(days=35))):
        ev = score_and_analyze_job(j, now=now)
        jh = record_user_lead("888", j, ev, status="applied", now_dt=applied_dt, db_path=db_path)
        assert jh

    def fake_imap_fetcher(user_email, app_pw):
        return [
            {"subject": "Interview invite at Vercel", "sender": "talent@vercel.com", "snippet": "Let's schedule a technical interview."},
            {"subject": "Your Linear application", "sender": "no-reply@linear.app", "snippet": "Unfortunately we decided to move forward with other candidates."},
        ]

    res = asyncio.run(
        sync_gmail_and_ghosts(
            chat_id="888",
            gmail_email="me@gmail.com",
            gmail_app_password="app-password",
            db_path=db_path,
            imap_fetcher=fake_imap_fetcher,
        )
    )
    assert res["enabled"] is True
    assert len(res["interviews"]) == 1 and res["interviews"][0]["company"] == "Vercel"
    assert len(res["rejected"]) == 1 and res["rejected"][0]["company"] == "Linear"
    assert len(res["ghosted"]) == 1 and res["ghosted"][0]["company"] == "GhostCorp"

    stale = mark_stale_applied_as_ghosted(chat_id="888", days=30, db_path=db_path)
    assert stale == []  # Already marked ghosted


def test_v5_telegram_keyboard_layout():
    kb = build_lead_keyboard(
        "hash1",
        "Full-Stack Engineer - Vercel",
        "https://vercel.com/jobs/1",
        "https://vercel.com/jobs/1",
        "Direct ATS (Free)",
        None,
        company="Vercel",
    )
    flat_texts = [btn["text"] for row in kb["inline_keyboard"] for btn in row]
    for expected in (
        "📄 Tailor CV (PDF)",
        "⚡ Auto-Fill Form",
        "🩻 Deep Recon",
        "✉️ Cold Email / DM",
        "✅ Mark Applied",
        "🎙️ Mock Interview",
        "🚫 Blacklist Company",
        "⭐ Save",
        "🎯 Find Recruiter",
    ):
        assert expected in flat_texts
    assert "Mini-CRM Pipeline" in format_pipeline_message("888")
