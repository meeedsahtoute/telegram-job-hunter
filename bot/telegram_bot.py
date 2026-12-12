"""Multi-user Interactive Telegram Command Center & Zero-API-Key Sniper Broadcaster."""

from __future__ import annotations

import asyncio
import html
import os
import re
from typing import Any
from urllib.parse import quote_plus

import httpx

from config import (
    AUTO_APPLY_TIMEOUT_SECONDS,
    BOT_SCAN_INTERVAL_MINUTES,
    FOLLOWUP_DAYS,
    GMAIL_SYNC_INTERVAL_MINUTES,
    LINKEDIN_TIME_WINDOW,
    MIN_MATCH_SCORE,
    MODE_OPTIONS,
    PORTFOLIO_URL,
    REQUEST_TIMEOUT,
    SKILL_OPTIONS,
)
from core.ai_scorer import (
    enrich_ranked_with_ai,
    generate_outreach_kit,
    infer_remote_eligibility,
)
from core.auto_applier import AUTO_APPLY_MANAGER
from core.cv_generator import (
    generate_tailored_cv_pdf,
    generate_tailored_cv_pdf_async,
    inspect_cv_adaptation,
)
from core.cv_profile import load_master_cv
from core.db import (
    blacklist_company,
    compute_job_hash,
    find_job_for_interview,
    get_blacklisted_companies,
    get_blacklisted_company_norms,
    get_due_followups,
    get_job_for_cv,
    get_or_create_user,
    get_pipeline_summary,
    get_pool_ghost_history,
    get_saved_leads,
    get_stats,
    get_unseen_jobs_for_user,
    increment_metric,
    init_db,
    list_alert_users,
    mark_followup_sent,
    record_user_lead,
    set_user_linkedin_window,
    set_user_min_score,
    set_user_mode,
    set_user_portfolio,
    set_user_profile,
    sync_seen_json,
    toggle_user_ai_enabled,
    toggle_user_alerts,
    toggle_user_skill,
    unblacklist_company,
    update_user_lead_status,
    upsert_job_pool,
)
from core.deep_recon import run_deep_recon
from core.filters import FilterStats, filter_candidates
from core.gmail_sync import sync_gmail_and_ghosts
from core.intelligence import deduplicate_jobs_fuzzy, normalize_company
from core.local_brain import rank_and_analyze_jobs
from core.voice_interviewer import VOICE_INTERVIEW_MANAGER
from sources import JobListing, fetch_all_sources
from sources.ats_sniper import load_watchlist, update_watchlist

TELEGRAM_API_BASE = "https://api.telegram.org/bot{token}/{method}"
MAX_TELEGRAM_TEXT_LEN = 3900
MAX_LEADS_PER_SCAN = 10


def _truncate(text: str, max_len: int) -> str:
    clean = (text or "").strip()
    if len(clean) <= max_len:
        return clean
    return clean[: max(0, max_len - 3)].rsplit(" ", 1)[0].rstrip() + "..."


def _clean_subject(title: str) -> str:
    return re.sub(r"^\s*\[[^\]]+\]\s*", "", title or "Job Inquiry").strip()[:90]


def _gmail_compose_url(email: str, title: str, subject_prefix: str = "Application") -> str:
    subject = f"{subject_prefix}: {_clean_subject(title)}"
    return (
        f"https://mail.google.com/mail/?view=cm&fs=1"
        f"&to={quote_plus(email)}&su={quote_plus(subject)}"
    )


def _score_badge(score: int) -> str:
    if score >= 88:
        return f"🔥 {score}/100"
    if score >= 75:
        return f"⚡ {score}/100"
    return f"✨ {score}/100"


def _contact_badge(contact_method: str) -> str:
    return {
        "email": "🟢 Direct Email",
        "reddit_dm": "🟢 Reddit DM",
        "github_issue": "💰 Paid Bounty (GitHub)",
        "algora_bounty": "💰 Paid Bounty (Algora)",
        "direct_ats": "🟢 Direct ATS (Free)",
        "Direct ATS (Free)": "🟢 Direct ATS (Free)",
    }.get(contact_method, "🟢 Free Direct Apply")


def _extract_company_target(company: str, title: str) -> str:
    clean_comp = (company or "").strip()
    if clean_comp and not clean_comp.startswith("u/"):
        return clean_comp
    if " - " in (title or ""):
        return title.rsplit(" - ", 1)[-1].strip()
    return _clean_subject(title)


def _recruiter_search_url(company: str, title: str) -> str:
    target = _extract_company_target(company, title)
    query = quote_plus(f"{target} Technical Recruiter OR Hiring Manager")
    return f"https://www.linkedin.com/search/results/people/?keywords={query}"


def _ghost_badge(level: str, reason: str) -> str:
    icon = {"High": "🔴", "Medium": "🟡"}.get(level, "🟢")
    suffix = f" — <i>{html.escape(reason)}</i>" if reason else ""
    return f"👻 <b>Ghost Risk:</b> {icon} <code>{html.escape(level)}</code>{suffix}"


def format_lead_message(
    job: dict[str, Any],
    analysis: dict[str, Any],
    status_label: str | None = None,
) -> str:
    """Format a scannable HTML Sniper job card with metrics, AI verdict, and ghost risk."""
    score = int(analysis.get("match_score", 0))
    posted_ago = html.escape(
        str(job.get("posted_ago") or analysis.get("freshness_label") or "Recent")
    )
    source = html.escape(str(job.get("source") or "Unknown"))
    contact_method = str(
        analysis.get("contact_method") or job.get("contact_method") or "direct_apply"
    )
    contact_label = html.escape(_contact_badge(contact_method))

    raw_title = str(job.get("title") or "Untitled")
    company = str(job.get("company") or job.get("author") or "").strip()
    if company and raw_title.lower().endswith(f" - {company.lower()}"):
        clean_title = raw_title[: -len(company) - 3].strip()
    else:
        clean_title = raw_title
    title = html.escape(_truncate(clean_title, 160))
    company_disp = html.escape(company) if company else ""

    location = str(job.get("location") or "").strip()
    remote_tag = str(
        analysis.get("remote_eligibility") or infer_remote_eligibility(job) or ""
    ).strip()
    loc_parts = [p for p in (location, remote_tag if remote_tag and remote_tag.lower() not in location.lower() else "") if p]
    loc_line = html.escape(" • ".join(loc_parts)) if loc_parts else "Remote"

    salary = str(
        analysis.get("salary_extracted") or analysis.get("budget") or job.get("budget") or ""
    ).strip()
    if salary == "Not specified":
        salary = ""

    applicant_count = job.get("applicant_count")
    low_comp = bool(job.get("low_competition")) or (
        isinstance(applicant_count, int) and applicant_count < 10
    )

    email = str(
        analysis.get("extracted_email") or job.get("extracted_email") or ""
    ).strip()
    fit_summary = html.escape(_truncate(str(analysis.get("fit_summary") or ""), 240))
    missing_raw = analysis.get("missing_skills") or []
    missing_str = html.escape(
        ", ".join(str(m) for m in missing_raw[:3] if str(m).strip())
    )

    banner = {
        "applied": "✅ <b>STATUS: APPLIED (5d follow-up scheduled)</b>\n",
        "saved": "⭐ <b>STATUS: SAVED</b>\n",
        "skipped": "❌ <b>STATUS: SKIPPED</b>\n",
        "blacklisted": "🚫 <b>COMPANY BLACKLISTED (Removed from future scans)</b>\n",
    }.get(status_label or "", "")

    # Header
    header = f"<b>{title}</b>" + (f" — <b>{company_disp}</b>" if company_disp else "")
    lines = [
        banner + header,
        f"📍 <code>{loc_line}</code> | <code>{source}</code> | {contact_label}",
    ]

    # Metrics line
    metrics_parts = [
        f"<b>{html.escape(_score_badge(score))}</b>",
        f"⏱️ <code>{posted_ago}</code>",
    ]
    if applicant_count is not None:
        comp_badge = " 🔥 <b>Low Competition</b>" if low_comp else ""
        metrics_parts.append(f"👥 <code>{applicant_count} applicants</code>{comp_badge}")
    elif low_comp:
        metrics_parts.append("🔥 <b>Low Competition</b>")
    if salary:
        metrics_parts.append(f"💰 <code>{html.escape(_truncate(salary, 45))}</code>")
    lines.append(" | ".join(metrics_parts))

    # Ghost Risk
    ghost_level = str(
        analysis.get("ghost_risk_level")
        or ("Medium" if analysis.get("ghost_risk") else "Low")
    )
    ghost_reason = str(analysis.get("ghost_reason") or "")
    lines.append(_ghost_badge(ghost_level, ghost_reason))

    # AI Verdict
    if fit_summary:
        lines.append(f"🤖 <b>AI Fit:</b> {fit_summary}")
    if missing_str:
        lines.append(f"🧩 <b>Missing Skills:</b> <code>{missing_str}</code>")
    if email:
        lines.append(f"✉️ <b>Direct Email:</b> <code>{html.escape(email)}</code>")

    msg = "\n".join(lines)
    if len(msg) > MAX_TELEGRAM_TEXT_LEN:
        msg = msg[: MAX_TELEGRAM_TEXT_LEN - 3] + "..."
    return msg


def build_lead_keyboard(
    job_hash: str,
    title: str,
    listing_url: str,
    apply_url: str,
    contact_method: str,
    extracted_email: str | None,
    status: str = "sent",
    company: str = "",
) -> dict[str, Any]:
    """Build inline v5.0.0 Autonomous Sniper + Deep Recon + Voice Copilot buttons."""
    row_links: list[dict[str, str]] = []

    if contact_method == "email" and extracted_email:
        row_links.append(
            {
                "text": "✉️ Gmail Compose",
                "url": _gmail_compose_url(extracted_email, title),
            }
        )
    elif contact_method == "reddit_dm" and apply_url.startswith("http"):
        row_links.append({"text": "💬 DM on Reddit", "url": apply_url})
    elif contact_method in ("github_issue", "algora_bounty") and apply_url.startswith("http"):
        row_links.append({"text": "💰 Paid Bounty", "url": apply_url})
    elif contact_method in ("direct_ats", "Direct ATS (Free)") and apply_url.startswith("http"):
        row_links.append({"text": "🔗 Direct ATS (Free)", "url": apply_url})
    elif apply_url.startswith("http"):
        row_links.append({"text": "🔗 Direct Apply Free", "url": apply_url})

    if listing_url.startswith("http") and (
        not row_links or row_links[0].get("url") != listing_url
    ):
        row_links.append({"text": "🔗 Open Post", "url": listing_url})
    row_links.append({"text": "🎯 Find Recruiter", "url": _recruiter_search_url(company, title)})

    row1 = [
        {"text": "📄 Tailor CV (PDF)", "callback_data": f"cv:{job_hash}"},
        {"text": "⚡ Auto-Fill Form", "callback_data": f"autofill:{job_hash}"},
    ]
    row2 = [
        {"text": "🩻 Deep Recon", "callback_data": f"recon:{job_hash}"},
        {"text": "✉️ Cold Email / DM", "callback_data": f"outreach:{job_hash}"},
    ]
    row3 = [
        {
            "text": "✅ Applied (Follow-up scheduled)" if status == "applied" else "✅ Mark Applied",
            "callback_data": f"status:applied:{job_hash}",
        },
        {"text": "🎙️ Mock Interview", "callback_data": f"interview:{job_hash}"},
    ]
    row4 = [
        {"text": "🚫 Blacklist Company", "callback_data": f"blacklist:{job_hash}"},
        {
            "text": "⭐ Saved ✓" if status == "saved" else "⭐ Save",
            "callback_data": f"status:saved:{job_hash}",
        },
    ]

    keyboard: list[list[dict[str, str]]] = []
    if row_links:
        keyboard.append(row_links)
    keyboard.extend([row1, row2, row3, row4])
    return {"inline_keyboard": keyboard}


def format_start_dashboard(user: dict[str, Any]) -> str:
    label_map = dict(SKILL_OPTIONS)
    selected = [label_map.get(k, k) for k in user.get("skills", [])]
    skills_str = ", ".join(selected) if selected else "All Dev Tracks"
    mode_map = dict(MODE_OPTIONS)
    mode_str = mode_map.get(str(user.get("mode", "all")), "⚡ All Free Leads")
    alerts_str = "ON ✅" if user.get("alerts_enabled", True) else "OFF 🔕"
    portfolio = html.escape(str(user.get("portfolio_url") or PORTFOLIO_URL))

    return (
        "🎯 <b>Zero-Paywall Direct-Contact Job Sniper</b>\n"
        "<i>100% Free Direct Clients, Founder Emails &amp; Paid Bounties — Zero Paywalls, Zero API Keys.</i>\n\n"
        f"🛠️ <b>Your Stack:</b> <code>{html.escape(skills_str)}</code>\n"
        f"📡 <b>Scan Mode:</b> {html.escape(mode_str)}\n"
        f"🎯 <b>Min Score:</b> <b>{int(user.get('min_score', MIN_MATCH_SCORE))}/100</b> | 🔔 <b>Auto-Alerts:</b> {alerts_str}\n"
        f"🌐 <b>Portfolio:</b> <code>{portfolio}</code>\n\n"
        "<b>Tap your skills &amp; mode below, then press 🚀 Start Hunting Now:</b>\n"
        "<i>Commands:</i> /scan • /fresh • /direct • /bounties • /pipeline • /interview • /syncgmail • /watchlist • /blacklist • /settings"
    )


def build_onboarding_keyboard(user: dict[str, Any]) -> dict[str, Any]:
    selected_skills = set(user.get("skills") or [])
    current_mode = str(user.get("mode") or "all")

    rows: list[list[dict[str, str]]] = []
    # 2 skill toggle buttons per row
    for i in range(0, len(SKILL_OPTIONS), 2):
        pair = SKILL_OPTIONS[i : i + 2]
        rows.append(
            [
                {
                    "text": f"{'✅ ' if key in selected_skills else ''}{label}",
                    "callback_data": f"skill:{key}",
                }
                for key, label in pair
            ]
        )

    # Mode selector row
    rows.append(
        [
            {
                "text": f"{'• ' if current_mode == key else ''}{label}",
                "callback_data": f"mode:{key}",
            }
            for key, label in MODE_OPTIONS
        ]
    )

    rows.append([{"text": "🚀 Start Hunting Now", "callback_data": "cmd:scan"}])
    rows.append(
        [
            {"text": "⚙️ Settings", "callback_data": "cmd:settings"},
            {"text": "📊 Stats", "callback_data": "cmd:stats"},
            {"text": "⭐ Saved", "callback_data": "cmd:saved"},
        ]
    )
    return {"inline_keyboard": rows}


def format_settings_message(user: dict[str, Any]) -> str:
    alerts_str = "ON ✅" if user.get("alerts_enabled", True) else "OFF 🔕"
    ai_str = "ON 🤖" if user.get("ai_enabled", True) else "OFF (Local Fallback)"
    win_map = {"r3600": "1h (First-Hour Sniper)", "r21600": "6h", "r86400": "24h"}
    win_str = win_map.get(str(user.get("linkedin_window") or LINKEDIN_TIME_WINDOW), "1h")
    portfolio = html.escape(str(user.get("portfolio_url") or PORTFOLIO_URL))
    return (
        "⚙️ <b>Sniper Settings</b>\n\n"
        f"🔔 <b>Periodic Auto-Alerts:</b> {alerts_str}\n"
        f"🤖 <b>AI Quick Filter (Gemini):</b> {ai_str}\n"
        f"🎯 <b>Minimum Match Score:</b> <b>{int(user.get('min_score', MIN_MATCH_SCORE))}/100</b>\n"
        f"⏱️ <b>LinkedIn Sniper Window:</b> <code>{html.escape(win_str)}</code>\n"
        f"🌐 <b>Pitch Portfolio Link:</b> <code>{portfolio}</code>\n\n"
        "Quick commands:\n"
        "<code>/settings 75</code> — set exact min score (40–95)\n"
        "<code>/setportfolio https://your-portfolio.dev</code>\n"
        "<code>/setprofile Name | Email | Portfolio | GitHub</code>"
    )


def build_settings_keyboard(user: dict[str, Any]) -> dict[str, Any]:
    alerts_label = "🔔 Alerts: ON" if user.get("alerts_enabled", True) else "🔕 Alerts: OFF"
    ai_label = "🤖 AI Filter: ON" if user.get("ai_enabled", True) else "🤖 AI Filter: OFF"
    min_score = int(user.get("min_score", MIN_MATCH_SCORE))
    win = str(user.get("linkedin_window") or LINKEDIN_TIME_WINDOW)
    return {
        "inline_keyboard": [
            [
                {"text": alerts_label, "callback_data": "cfg:toggle_alerts"},
                {"text": ai_label, "callback_data": "cfg:toggle_ai"},
            ],
            [
                {
                    "text": f"{'✅ ' if min_score == s else ''}Score {s}+",
                    "callback_data": f"cfg:score:{s}",
                }
                for s in (60, 70, 80, 85)
            ],
            [
                {
                    "text": f"{'✅ ' if win == w else ''}{lbl}",
                    "callback_data": f"cfg:win:{w}",
                }
                for w, lbl in (("r3600", "LI 1h"), ("r21600", "LI 6h"), ("r86400", "LI 24h"))
            ],
            [
                {"text": "🛠️ Edit Skills", "callback_data": "cmd:start"},
                {"text": "🚀 Scan Now", "callback_data": "cmd:scan"},
            ],
        ]
    }


def format_stats_message(chat_id: str | None = None) -> str:
    st = get_stats(chat_id=chat_id)
    return (
        "📊 <b>Job Sniper — Live Radar Stats</b>\n\n"
        f"🔎 <b>Total Listings Scanned:</b> {st['total_scanned']}\n"
        f"🛡️ <b>Paywalls Destroyed:</b> {st['paywalls_filtered']}\n"
        f"🚫 <b>Off-Target / Geo-Locked Dropped:</b> {st['non_dev_filtered']}\n"
        f"🗂️ <b>Deduplicated Job Pool:</b> {st['total_tracked']}\n"
        f"👥 <b>Active Hunters:</b> {st['total_users']}\n\n"
        f"📨 <b>Your Leads Received:</b> {st['sent_count'] + st['applied_count'] + st['saved_count']}\n"
        f"✅ <b>Applied:</b> {st['applied_count']} | ⭐ <b>Saved:</b> {st['saved_count']} | ❌ <b>Skipped:</b> {st['skipped_count']}"
    )


async def tg_api(
    client: httpx.AsyncClient,
    token: str,
    method: str,
    payload: dict[str, Any],
    timeout: float = REQUEST_TIMEOUT,
) -> dict[str, Any] | None:
    url = TELEGRAM_API_BASE.format(token=token, method=method)
    for attempt in range(2):
        try:
            resp = await client.post(url, json=payload, timeout=timeout)
            if resp.status_code == 429 and attempt == 0:
                retry_after = int(resp.json().get("parameters", {}).get("retry_after", 4))
                await asyncio.sleep(max(1, min(retry_after, 25)) + 1)
                continue
            data = resp.json()
            if not resp.is_success or not data.get("ok"):
                print(f"[ERROR] Telegram {method} failed ({resp.status_code}): {resp.text[:250]}")
                return None
            return data
        except Exception as exc:
            print(f"[WARN] Telegram {method} error: {exc}")
            return None
    return None


async def send_telegram_message(
    client: httpx.AsyncClient,
    token: str,
    chat_id: str,
    text: str,
    reply_markup: dict[str, Any] | None = None,
) -> int | None:
    payload: dict[str, Any] = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    if reply_markup:
        payload["reply_markup"] = reply_markup
    res = await tg_api(client, token, "sendMessage", payload)
    if res and isinstance(res.get("result"), dict):
        return res["result"].get("message_id")
    return None


async def send_telegram_document(
    client: httpx.AsyncClient,
    token: str,
    chat_id: str,
    filename: str,
    pdf_bytes: bytes,
    caption: str = "",
) -> int | None:
    """Upload an in-memory PDF directly to Telegram via sendDocument."""
    url = TELEGRAM_API_BASE.format(token=token, method="sendDocument")
    data: dict[str, Any] = {"chat_id": chat_id}
    if caption:
        data["caption"] = caption[:1024]
        data["parse_mode"] = "HTML"
    files = {"document": (filename, pdf_bytes, "application/pdf")}
    try:
        resp = await client.post(url, data=data, files=files, timeout=30.0)
        res = resp.json()
        if not resp.is_success or not res.get("ok"):
            print(f"[ERROR] Telegram sendDocument failed ({resp.status_code}): {resp.text[:250]}")
            return None
        if isinstance(res.get("result"), dict):
            return res["result"].get("message_id")
    except Exception as exc:
        print(f"[WARN] Telegram sendDocument error: {exc}")
    return None


async def send_telegram_photo(
    client: httpx.AsyncClient,
    token: str,
    chat_id: str,
    filename: str,
    png_bytes: bytes,
    caption: str = "",
    reply_markup: dict[str, Any] | None = None,
) -> int | None:
    """Upload an in-memory PNG screenshot directly to Telegram via sendPhoto."""
    import json as _json

    url = TELEGRAM_API_BASE.format(token=token, method="sendPhoto")
    data: dict[str, Any] = {"chat_id": chat_id}
    if caption:
        data["caption"] = caption[:1024]
        data["parse_mode"] = "HTML"
    if reply_markup:
        data["reply_markup"] = _json.dumps(reply_markup)
    files = {"photo": (filename, png_bytes, "image/png")}
    try:
        resp = await client.post(url, data=data, files=files, timeout=30.0)
        res = resp.json()
        if not resp.is_success or not res.get("ok"):
            print(f"[ERROR] Telegram sendPhoto failed ({resp.status_code}): {resp.text[:250]}")
            return None
        if isinstance(res.get("result"), dict):
            return res["result"].get("message_id")
    except Exception as exc:
        print(f"[WARN] Telegram sendPhoto error: {exc}")
    return None


async def send_telegram_voice(
    client: httpx.AsyncClient,
    token: str,
    chat_id: str,
    filename: str,
    audio_bytes: bytes,
    caption: str = "",
    reply_markup: dict[str, Any] | None = None,
) -> int | None:
    """Upload an in-memory neural TTS voice note to Telegram via sendVoice."""
    import json as _json

    url = TELEGRAM_API_BASE.format(token=token, method="sendVoice")
    data: dict[str, Any] = {"chat_id": chat_id}
    if caption:
        data["caption"] = caption[:1024]
        data["parse_mode"] = "HTML"
    if reply_markup:
        data["reply_markup"] = _json.dumps(reply_markup)
    mime = "audio/ogg" if filename.endswith(".ogg") else "audio/mpeg"
    files = {"voice": (filename, audio_bytes, mime)}
    try:
        resp = await client.post(url, data=data, files=files, timeout=30.0)
        res = resp.json()
        if not resp.is_success or not res.get("ok"):
            print(f"[ERROR] Telegram sendVoice failed ({resp.status_code}): {resp.text[:250]}")
            return None
        if isinstance(res.get("result"), dict):
            return res["result"].get("message_id")
    except Exception as exc:
        print(f"[WARN] Telegram sendVoice error: {exc}")
    return None


async def download_telegram_file(
    client: httpx.AsyncClient,
    token: str,
    file_id: str,
) -> bytes | None:
    """Download a voice note or file from Telegram servers by file_id."""
    res = await tg_api(client, token, "getFile", {"file_id": file_id})
    file_path = str(((res or {}).get("result") or {}).get("file_path") or "").strip()
    if not file_path:
        return None
    dl_url = f"https://api.telegram.org/file/bot{token}/{file_path}"
    try:
        resp = await client.get(dl_url, timeout=25.0)
        if resp.status_code == 200:
            return resp.content
    except Exception:
        pass
    return None


def format_followup_message(row: dict[str, Any]) -> str:
    """Format a 4-day CRM follow-up reminder with a ready-to-copy 2-sentence follow-up email."""
    title = html.escape(_truncate(str(row.get("title") or "Role"), 120))
    source = html.escape(str(row.get("source") or ""))
    company = str(row.get("company") or "").strip()
    recipient = f"{company} team" if company else "there"
    name = str(row.get("full_name") or "Mohammed Assahtout").strip()
    portfolio = str(row.get("portfolio_url") or PORTFOLIO_URL).strip()
    clean_title = _clean_subject(str(row.get("title") or "your open role"))

    followup_text = (
        f"Hi {recipient}, following up on my application for {clean_title} sent a few days ago — "
        f"I'd still love to contribute and you can review my work at {portfolio}. "
        f"Let me know if you'd like to schedule a quick chat. Best, {name}"
    )
    return (
        f"⏰ <b>{FOLLOWUP_DAYS}-Day Follow-Up Reminder</b>\n"
        f"You marked this lead as Applied {FOLLOWUP_DAYS}+ days ago (<code>{source}</code>):\n"
        f"<b>{title}</b>\n\n"
        "📋 <b>Quick Follow-Up Message (tap to copy):</b>\n"
        f"<pre>{html.escape(followup_text)}</pre>"
    )


def format_pipeline_message(chat_id: str) -> str:
    """Render user's Mini-CRM pipeline: interviews, applied, ghosted, follow-ups & blacklist."""
    pipe = get_pipeline_summary(chat_id)
    st = get_stats(chat_id=chat_id)
    applied = pipe["applied_jobs"]
    pending = pipe["pending_followups"]
    blacklisted = pipe["blacklisted_companies"]

    lines = [
        "📋 <b>Mini-CRM Pipeline</b>",
        (
            f"🎉 Interviews: <b>{st.get('interview_count', 0)}</b> | "
            f"✅ Applied: <b>{st['applied_count']}</b> | "
            f"👻 Ghosted: <b>{st.get('ghosted_count', 0)}</b> | "
            f"⏰ Follow-ups: <b>{len(pending)}</b> | "
            f"🚫 Blacklisted: <b>{len(blacklisted)}</b>\n"
        ),
    ]
    if applied:
        lines.append("<b>Tracked Applications:</b>")
        icon_map = {
            "interview": "🎉",
            "applied": "✅",
            "ghosted": "👻",
            "rejected": "❌",
            "scam_flagged": "⚠️",
        }
        for row in applied[:8]:
            title = html.escape(_truncate(str(row.get("title") or "Role"), 50))
            st_name = str(row.get("status") or "applied")
            icon = icon_map.get(st_name, "•")
            due = str(row.get("follow_up_due") or "")[:10]
            if st_name == "applied":
                flag = "✓ followed up" if row.get("followup_sent") else f"follow-up {due}"
            else:
                flag = st_name
            lines.append(f"{icon} {title} (<code>{html.escape(flag)}</code>)")
    else:
        lines.append("<i>No applied leads tracked yet. Tap ✅ Mark Applied on any job card.</i>")

    if blacklisted:
        names = ", ".join(html.escape(b["company_display"]) for b in blacklisted[:8])
        lines.extend(["", f"🚫 <b>Blacklisted Companies:</b> <code>{names}</code>"])

    return "\n".join(lines)


def build_followup_keyboard(row: dict[str, Any]) -> dict[str, Any]:
    buttons: list[dict[str, str]] = []
    contact_method = str(row.get("contact_method") or "")
    contact_value = str(row.get("contact_value") or "").strip()
    if contact_method == "email" and "@" in contact_value:
        buttons.append(
            {
                "text": "✉️ Send Follow-Up (Gmail)",
                "url": _gmail_compose_url(
                    contact_value, str(row.get("title") or "Application"), subject_prefix="Follow-up"
                ),
            }
        )
    open_url = str(row.get("url") or row.get("apply_url") or "")
    if open_url.startswith("http"):
        buttons.append({"text": "🔗 Open Post", "url": open_url})
    return {"inline_keyboard": [buttons]} if buttons else {"inline_keyboard": []}


async def process_due_followups(
    client: httpx.AsyncClient | None = None,
    token: str = "",
    chat_id: str | None = None,
    days: int = FOLLOWUP_DAYS,
) -> int:
    """Send due 5-day follow-up CRM reminders and mark followup_sent = 1."""
    due = get_due_followups(chat_id=chat_id, days=days)
    if not due or not token:
        return 0

    sent = 0
    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(timeout=REQUEST_TIMEOUT)
    try:
        for row in due:
            cid = str(row["chat_id"])
            j_hash = str(row["job_hash"])
            msg_id = await send_telegram_message(
                client,
                token,
                cid,
                format_followup_message(row),
                build_followup_keyboard(row),
            )
            if msg_id is not None:
                mark_followup_sent(cid, j_hash)
                sent += 1
                await asyncio.sleep(0.35)
    finally:
        if owns_client:
            await client.aclose()
    return sent


async def _register_bot_commands(client: httpx.AsyncClient, token: str) -> None:
    await tg_api(
        client,
        token,
        "setMyCommands",
        {
            "commands": [
                {"command": "start", "description": "Onboarding wizard: skills, mode & launch"},
                {"command": "scan", "description": "Live scan across ATS, LinkedIn & 10+ free feeds"},
                {"command": "fresh", "description": "First-mover leads posted in last 6 hours"},
                {"command": "direct", "description": "Direct client emails & Reddit DMs only"},
                {"command": "bounties", "description": "Live paid open-source bounties"},
                {"command": "saved", "description": "View your bookmarked opportunities"},
                {"command": "pipeline", "description": "Mini-CRM: interviews, applied, ghosted & blacklist"},
                {"command": "followups", "description": "Check 5-day applied leads needing follow-up"},
                {"command": "interview", "description": "Start 4-turn Voice Mock Interview (/interview <job>)"},
                {"command": "syncgmail", "description": "Sync Gmail replies & mark 30d ghosted apps"},
                {"command": "watchlist", "description": "Manage Greenhouse/Lever/Ashby company watchlist"},
                {"command": "blacklist", "description": "Manage blacklisted companies"},
                {"command": "setprofile", "description": "Set CV profile: Name | Email | Portfolio | GitHub"},
                {"command": "settings", "description": "Configure alerts, AI filter, min score & window"},
                {"command": "stats", "description": "Personal & global sniper radar stats"},
            ]
        },
    )


async def run_scan_cycle(
    *,
    target_chat_id: str | None = None,
    bounties_only: bool = False,
    fresh_only: bool = False,
    direct_only: bool = False,
    notify: bool = True,
) -> dict[str, Any]:
    """Fetch 12+ free sources -> filter + X-Ray + fuzzy dedup -> AI/Local scoring + Ghost -> Telegram."""
    init_db()
    if target_chat_id:
        users = [get_or_create_user(target_chat_id)]
        li_window = str(users[0].get("linkedin_window") or LINKEDIN_TIME_WINDOW)
    else:
        users = list_alert_users()
        if not users:
            default_cid = os.getenv("TELEGRAM_CHAT_ID", "").strip()
            if default_cid:
                users = [get_or_create_user(default_cid)]
        li_window = LINKEDIN_TIME_WINDOW

    all_jobs: list[JobListing] = await fetch_all_sources(
        bounties_only=bounties_only,
        fresh_only=fresh_only,
        linkedin_time_window=li_window,
    )
    increment_metric("total_scanned", len(all_jobs))

    kept, rejected, fstats = await filter_candidates(
        all_jobs, follow_redirects=True, xray_limit=15
    )
    for rej_job, reason in rejected:
        upsert_job_pool(rej_job, status=f"rejected_{reason}")

    kept, fuzzy_dups = deduplicate_jobs_fuzzy(kept)
    increment_metric("paywalls_filtered", fstats.paywalls_blocked)
    increment_metric(
        "non_dev_filtered", fstats.role_blacklisted + fstats.geo_locked + fstats.off_stack
    )
    ghost_history = get_pool_ghost_history(kept)

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    total_sent = 0
    evaluated_count = 0

    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
        for user in users:
            cid = str(user["chat_id"])
            blacklisted_norms = get_blacklisted_company_norms(cid)
            unseen = [
                j
                for j in get_unseen_jobs_for_user(cid, kept)
                if not (j.author and normalize_company(j.author) in blacklisted_norms)
            ]
            if not unseen:
                continue

            effective_bounties = bounties_only or (
                user.get("mode") == "bounties" and not fresh_only and not direct_only
            )
            effective_direct = direct_only or (
                user.get("mode") == "direct" and not bounties_only
            )
            min_score = int(user.get("min_score") or MIN_MATCH_SCORE)

            ranked = rank_and_analyze_jobs(
                unseen,
                user_skills=user.get("skills"),
                portfolio_url=str(user.get("portfolio_url") or PORTFOLIO_URL),
                min_score=min_score,
                ghost_history=ghost_history,
            )
            if user.get("ai_enabled", True):
                user_cv = load_master_cv(user_profile=user)
                await enrich_ranked_with_ai(
                    ranked,
                    min_score=min_score,
                    master_cv=user_cv,
                )
            evaluated_count = max(evaluated_count, len(ranked))

            user_sent = 0
            for item in ranked:
                job: JobListing = item["job"]
                analysis: dict[str, Any] = item["analysis"]

                if analysis.get("ghost_risk"):
                    increment_metric("ghost_flagged", 1)

                if not analysis.get("should_alert", False):
                    continue
                if effective_bounties and analysis.get("contact_method") not in (
                    "github_issue",
                    "algora_bounty",
                ):
                    continue
                if effective_direct and analysis.get("contact_method") not in (
                    "email",
                    "reddit_dm",
                ):
                    continue
                if fresh_only:
                    age_h = analysis.get("age_hours")
                    if age_h is None or age_h > 6.0:
                        continue

                msg_id: int | None = None
                if notify:
                    if not token:
                        raise RuntimeError("TELEGRAM_BOT_TOKEN must be set to send alerts.")
                    j_hash = compute_job_hash(job.url, job.id)
                    text = format_lead_message(job.to_dict(), analysis)
                    markup = build_lead_keyboard(
                        job_hash=j_hash,
                        title=job.title,
                        listing_url=job.url,
                        apply_url=job.apply_url,
                        contact_method=str(analysis.get("contact_method") or job.contact_method),
                        extracted_email=analysis.get("extracted_email") or job.extracted_email,
                        status="sent",
                        company=job.author,
                    )
                    msg_id = await send_telegram_message(client, token, cid, text, markup)
                    if msg_id is not None:
                        total_sent += 1
                        user_sent += 1
                        increment_metric("leads_sent", 1)
                        await asyncio.sleep(0.45)

                record_user_lead(
                    cid,
                    job,
                    analysis,
                    status="sent" if msg_id is not None else "evaluated",
                    telegram_message_id=msg_id,
                )
                if user_sent >= MAX_LEADS_PER_SCAN:
                    break

        if notify and token:
            await process_due_followups(client=client, token=token, chat_id=target_chat_id)

    sync_seen_json()
    return {
        "fetched": len(all_jobs),
        "kept": len(kept),
        "fuzzy_dups": fuzzy_dups,
        "filter_stats": fstats,
        "evaluated": evaluated_count,
        "sent": total_sent,
    }


def _format_scan_report(label: str, summary: dict[str, Any]) -> str:
    fs: FilterStats = summary["filter_stats"]
    xray = fs.xray_stats
    xray_line = (
        f"• Deep X-Ray: inspected <b>{xray.inspected}</b>, ATS found <b>{xray.ats_detected}</b>, emails harvested <b>{xray.emails_harvested}</b>\n"
        if xray
        else ""
    )
    return (
        f"✅ <b>{html.escape(label)} Complete</b>\n"
        f"• Fetched Live: <b>{summary['fetched']}</b> | Passed Pre-Filter: <b>{summary['kept']}</b>\n"
        f"• Paywalls Killed: <b>{fs.paywalls_blocked}</b> | Off-Target: <b>{fs.role_blacklisted + fs.geo_locked + fs.off_stack}</b>\n"
        + xray_line
        + f"• High-Match Leads Delivered: <b>{summary['sent']}</b>"
    )


async def _send_saved_list(client: httpx.AsyncClient, token: str, chat_id: str) -> None:
    rows = get_saved_leads(chat_id, limit=8)
    if not rows:
        await send_telegram_message(
            client,
            token,
            chat_id,
            "⭐ You don't have any saved leads yet. Tap <b>⭐ Save</b> on any job card to bookmark it!",
        )
        return

    lines = ["⭐ <b>Your Saved Opportunities (Latest 8):</b>\n"]
    buttons: list[list[dict[str, str]]] = []
    for idx, row in enumerate(rows, start=1):
        title = html.escape(_truncate(str(row.get("title") or "Job"), 75))
        source = html.escape(str(row.get("source") or ""))
        score = int(row.get("score") or 0)
        lines.append(f"{idx}. <b>[{score}/100]</b> {title} (<code>{source}</code>)")
        target_url = str(row.get("url") or row.get("apply_url") or "")
        if target_url.startswith("http"):
            buttons.append([{"text": f"🔗 Open #{idx}: {_truncate(row.get('title') or 'Lead', 32)}", "url": target_url}])

    await send_telegram_message(
        client,
        token,
        chat_id,
        "\n".join(lines),
        {"inline_keyboard": buttons} if buttons else None,
    )


async def _handle_command(
    client: httpx.AsyncClient,
    token: str,
    chat_id: str,
    command_text: str,
    scan_lock: asyncio.Lock,
    username: str = "",
    first_name: str = "",
) -> None:
    parts = command_text.strip().split(maxsplit=1)
    cmd = parts[0].split("@")[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""
    user = get_or_create_user(chat_id, username=username, first_name=first_name)

    if cmd == "/start":
        await send_telegram_message(
            client, token, chat_id, format_start_dashboard(user), build_onboarding_keyboard(user)
        )
    elif cmd == "/settings":
        if arg.isdigit():
            user = set_user_min_score(chat_id, int(arg))
        await send_telegram_message(
            client, token, chat_id, format_settings_message(user), build_settings_keyboard(user)
        )
    elif cmd == "/blacklist":
        sub = arg.split(maxsplit=1)
        action = sub[0].lower() if sub else ""
        target = sub[1].strip() if len(sub) > 1 else ""
        if action == "add" and target:
            norm = blacklist_company(chat_id, target)
            await send_telegram_message(
                client,
                token,
                chat_id,
                f"🚫 Added <b>{html.escape(target)}</b> (<code>{html.escape(norm)}</code>) to your company blacklist.",
            )
        elif action in ("remove", "rm", "del") and target:
            removed = unblacklist_company(chat_id, target)
            msg = (
                f"✅ Removed <b>{html.escape(target)}</b> from your blacklist."
                if removed
                else f"ℹ️ <b>{html.escape(target)}</b> was not in your blacklist."
            )
            await send_telegram_message(client, token, chat_id, msg)
        else:
            bl = get_blacklisted_companies(chat_id)
            if bl:
                items = "\n".join(f"• <code>{html.escape(b['company_display'])}</code>" for b in bl[:25])
                text = (
                    f"🚫 <b>Company Blacklist ({len(bl)})</b>\n{items}\n\n"
                    "Manage:\n<code>/blacklist add CompanyName</code>\n<code>/blacklist remove CompanyName</code>"
                )
            else:
                text = (
                    "🚫 <b>Company Blacklist is empty.</b>\n"
                    "Tap <b>🚫 Blacklist Company</b> on any job card, or run:\n"
                    "<code>/blacklist add CompanyName</code>"
                )
            await send_telegram_message(client, token, chat_id, text)
    elif cmd == "/watchlist":
        parts_wl = arg.split()
        if len(parts_wl) >= 3 and parts_wl[0].lower() in ("add", "remove", "rm", "del"):
            act = "add" if parts_wl[0].lower() == "add" else "remove"
            platform, slug = parts_wl[1].lower(), parts_wl[2].lower()
            changed, wl = update_watchlist(platform, slug, action=act)
            if platform not in ("greenhouse", "lever", "ashby"):
                await send_telegram_message(
                    client,
                    token,
                    chat_id,
                    "⚠️ Platform must be <code>greenhouse</code>, <code>lever</code>, or <code>ashby</code>.\n"
                    "Example: <code>/watchlist add greenhouse stripe</code>",
                )
            elif changed:
                verb = "Added" if act == "add" else "Removed"
                await send_telegram_message(
                    client,
                    token,
                    chat_id,
                    f"✅ {verb} <code>{html.escape(slug)}</code> ({html.escape(platform)}) in <code>companies_watchlist.json</code>.",
                )
            else:
                await send_telegram_message(
                    client,
                    token,
                    chat_id,
                    f"ℹ️ No change for <code>{html.escape(slug)}</code> on <code>{html.escape(platform)}</code>.",
                )
        else:
            wl = load_watchlist()
            lines = ["🏢 <b>Direct ATS Company Watchlist</b>\n"]
            for plat in ("greenhouse", "lever", "ashby"):
                slugs = wl.get(plat) or ()
                preview = ", ".join(slugs[:12]) + ("..." if len(slugs) > 12 else "")
                lines.append(
                    f"• <b>{plat.title()} ({len(slugs)}):</b> <code>{html.escape(preview or 'none')}</code>"
                )
            lines.extend(
                [
                    "",
                    "Manage live:\n<code>/watchlist add greenhouse stripe</code>\n<code>/watchlist remove lever outreach</code>",
                ]
            )
            await send_telegram_message(client, token, chat_id, "\n".join(lines))
    elif cmd == "/setportfolio":
        if not arg.startswith(("http://", "https://")):
            await send_telegram_message(
                client,
                token,
                chat_id,
                "⚠️ Usage: <code>/setportfolio https://your-portfolio.dev</code>",
            )
            return
        updated = set_user_portfolio(chat_id, arg)
        await send_telegram_message(
            client,
            token,
            chat_id,
            f"✅ Portfolio updated to <code>{html.escape(updated['portfolio_url'])}</code>!",
        )
    elif cmd == "/setprofile":
        fields = [p.strip() for p in arg.split("|")]
        if len(fields) < 2:
            await send_telegram_message(
                client,
                token,
                chat_id,
                "⚠️ Usage:\n<code>/setprofile Full Name | email@example.com | https://portfolio.dev | https://github.com/user</code>",
            )
            return
        updated = set_user_profile(
            chat_id,
            full_name=fields[0] if len(fields) > 0 else "",
            email=fields[1] if len(fields) > 1 else "",
            portfolio_url=fields[2] if len(fields) > 2 else "",
            github_url=fields[3] if len(fields) > 3 else "",
        )
        await send_telegram_message(
            client,
            token,
            chat_id,
            f"✅ CV & Pitch profile updated for <b>{html.escape(updated['full_name'])}</b> (<code>{html.escape(updated['email'])}</code>)!",
        )
    elif cmd == "/followups":
        sent_cnt = await process_due_followups(
            client=client, token=token, chat_id=chat_id, days=FOLLOWUP_DAYS
        )
        if sent_cnt == 0:
            await send_telegram_message(
                client,
                token,
                chat_id,
                f"✨ No {FOLLOWUP_DAYS}-day applied leads currently need a follow-up.",
            )
    elif cmd == "/pipeline":
        await send_telegram_message(
            client,
            token,
            chat_id,
            format_pipeline_message(chat_id),
            build_onboarding_keyboard(user),
        )
    elif cmd == "/saved":
        await _send_saved_list(client, token, chat_id)
    elif cmd == "/stats":
        await send_telegram_message(
            client, token, chat_id, format_stats_message(chat_id), build_onboarding_keyboard(user)
        )
    elif cmd == "/endinterview":
        ended = VOICE_INTERVIEW_MANAGER.end_session(chat_id)
        msg = (
            "🛑 Mock interview session ended cleanly."
            if ended
            else "ℹ️ No active mock interview session."
        )
        await send_telegram_message(client, token, chat_id, msg)
    elif cmd == "/interview":
        target_job = None
        if arg:
            target_job = find_job_for_interview(arg)
        else:
            pipe = get_pipeline_summary(chat_id)
            if pipe["applied_jobs"]:
                target_job = get_job_for_cv(pipe["applied_jobs"][0]["job_hash"])
            if not target_job:
                saved = get_saved_leads(chat_id, limit=1)
                if saved:
                    target_job = get_job_for_cv(saved[0]["job_hash"])
        if not target_job:
            await send_telegram_message(
                client,
                token,
                chat_id,
                "⚠️ Usage: <code>/interview &lt;job_id or company&gt;</code>\n"
                "Or tap <b>🎙️ Mock Interview</b> on any job card!",
            )
            return
        await _start_mock_interview_flow(
            client, token, chat_id, str(target_job["job_hash"]), target_job, user
        )
    elif cmd == "/syncgmail":
        await send_telegram_message(
            client, token, chat_id, "📬 Syncing Gmail replies & checking 30-day ghosted roles..."
        )
        sync_res = await sync_gmail_and_ghosts(chat_id=chat_id)
        await _notify_gmail_sync_results(client, token, sync_res, fallback_chat_id=chat_id, verbose=True)
    elif cmd in ("/scan", "/fresh", "/direct", "/bounties"):
        if scan_lock.locked():
            await send_telegram_message(
                client, token, chat_id, "⏳ A live scan is already running. Please wait a few seconds..."
            )
            return
        labels = {
            "/scan": ("Personalized Sniper Scan", "🔍 Scanning 10+ free sources for your stack..."),
            "/fresh": ("Fresh (<6h) First-Mover Scan", "⚡ Hunting ultra-fresh jobs posted in the last 6 hours..."),
            "/direct": ("Direct Email & Reddit DM Scan", "💬 Hunting direct client emails & Reddit PM leads only..."),
            "/bounties": ("Paid Bounties Scan", "💰 Fetching latest open paid bounties (GitHub & Algora)..."),
        }
        title_label, status_msg = labels[cmd]
        await send_telegram_message(client, token, chat_id, status_msg)
        async with scan_lock:
            summary = await run_scan_cycle(
                target_chat_id=chat_id,
                bounties_only=(cmd == "/bounties"),
                fresh_only=(cmd == "/fresh"),
                direct_only=(cmd == "/direct"),
                notify=True,
            )
        await send_telegram_message(
            client, token, chat_id, _format_scan_report(title_label, summary)
        )


async def _refresh_lead_card_message(
    client: httpx.AsyncClient,
    token: str,
    chat_id: str,
    msg_id: int | None,
    job_hash: str,
    lead: dict[str, Any] | None,
    *,
    status_label: str,
    keyboard_status: str,
    fallback_company: str = "",
) -> None:
    if not lead or not msg_id:
        return
    contact_method = str(lead.get("contact_method") or "direct_apply")
    contact_val = str(lead.get("contact_value") or "")
    extracted_email = contact_val if contact_method == "email" and "@" in contact_val else None
    analysis = {
        "match_score": lead.get("score", 0),
        "contact_method": contact_method,
        "extracted_email": extracted_email,
        "budget": lead.get("budget", "Not specified"),
        "salary_extracted": lead.get("salary_extracted") or None,
        "remote_eligibility": lead.get("remote_eligibility") or "",
        "fit_summary": lead.get("fit_summary") or "",
        "missing_skills": lead.get("missing_skills") or [],
        "freshness_label": lead.get("posted_ago") or "Tracked",
        "darija_summary": lead.get("darija_summary", ""),
        "custom_pitch": lead.get("custom_pitch", ""),
    }
    job_dict = {
        "source": lead.get("source", ""),
        "title": lead.get("title", ""),
        "company": lead.get("company") or fallback_company,
        "location": lead.get("location") or "",
        "applicant_count": lead.get("applicant_count"),
        "low_competition": bool(lead.get("low_competition")),
        "posted_ago": lead.get("posted_ago") or "",
        "budget": lead.get("budget", ""),
        "contact_method": contact_method,
        "extracted_email": extracted_email,
    }
    await tg_api(
        client,
        token,
        "editMessageText",
        {
            "chat_id": chat_id,
            "message_id": msg_id,
            "text": format_lead_message(job_dict, analysis, status_label=status_label),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "reply_markup": build_lead_keyboard(
                job_hash=job_hash,
                title=str(lead.get("title") or ""),
                listing_url=str(lead.get("url") or ""),
                apply_url=str(lead.get("apply_url") or ""),
                contact_method=contact_method,
                extracted_email=extracted_email,
                status=keyboard_status,
                company=str(lead.get("company") or fallback_company),
            ),
        },
    )


async def _start_mock_interview_flow(
    client: httpx.AsyncClient,
    token: str,
    chat_id: str,
    job_hash: str,
    job_row: dict[str, Any],
    user: dict[str, Any],
) -> None:
    """Start a 4-turn voice mock interview session and deliver Turn 1 voice/text."""
    sess, question, audio_bytes = await VOICE_INTERVIEW_MANAGER.start_interview(
        chat_id, job_hash, job_row, user_profile=user
    )
    role_disp = html.escape(_truncate(str(job_row.get("title") or "Role"), 75))
    end_kb = {
        "inline_keyboard": [
            [{"text": "🛑 End Interview", "callback_data": f"iv_end:{job_hash}"}]
        ]
    }
    intro_caption = (
        f"🎙️ <b>Mock Interview Started (Turn 1/{sess.max_turns})</b>\n"
        f"<i>{role_disp}</i>\n\n"
        f"<b>Question:</b> {html.escape(question)}\n\n"
        "<i>Reply with a Telegram Voice Note (English/French) or type your answer!</i>"
    )
    if audio_bytes:
        sent_id = await send_telegram_voice(
            client,
            token,
            chat_id,
            "interview_q1.mp3",
            audio_bytes,
            caption=intro_caption,
            reply_markup=end_kb,
        )
        if sent_id:
            return
    await send_telegram_message(client, token, chat_id, intro_caption, reply_markup=end_kb)


async def _handle_interview_reply(
    client: httpx.AsyncClient,
    token: str,
    chat_id: str,
    *,
    text_answer: str = "",
    voice_file_id: str = "",
    voice_mime: str = "audio/ogg",
) -> None:
    """Process a candidate voice note or text reply inside an active mock interview."""
    audio_bytes: bytes | None = None
    if voice_file_id:
        await send_telegram_message(client, token, chat_id, "🎧 Analyzing your voice answer...")
        audio_bytes = await download_telegram_file(client, token, voice_file_id)

    res = await VOICE_INTERVIEW_MANAGER.process_answer(
        chat_id,
        text_answer=text_answer,
        audio_bytes=audio_bytes,
        audio_mime_type=voice_mime,
    )
    if not res:
        return

    if res.get("completed"):
        sc = res["scorecard"]
        fixes = "\n".join(f"{i}. {html.escape(f)}" for i, f in enumerate(sc["actionable_fixes"], start=1))
        verdict_icon = {"Hire": "🟢", "Lean Hire": "🟡"}.get(sc["verdict"], "🔴")
        report = (
            f"🏁 <b>Mock Interview Complete — Scorecard</b>\n\n"
            f"• <b>Turn {res['turn_completed']} Note:</b> {html.escape(res['feedback'])}\n\n"
            f"📊 <b>Technical Accuracy:</b> <b>{sc['technical_accuracy']}/10</b>\n"
            f"🗣️ <b>Communication &amp; Clarity:</b> <b>{sc['communication_clarity']}/10</b>\n"
            f"⭐ <b>STAR Structure:</b> <b>{sc['star_structure']}/10</b>\n"
            f"🎯 <b>Verdict:</b> {verdict_icon} <b>{html.escape(sc['verdict'])}</b>\n\n"
            f"💡 <b>Language / Delivery Coaching:</b>\n{html.escape(sc['language_coaching'])}\n\n"
            f"🛠️ <b>3 Actionable Fixes:</b>\n{fixes}"
        )
        await send_telegram_message(client, token, chat_id, report)
        return

    end_kb = {
        "inline_keyboard": [
            [{"text": "🛑 End Interview", "callback_data": "iv_end:active"}]
        ]
    }
    msg = (
        f"✅ <b>Turn {res['turn_completed']} Feedback:</b> {html.escape(res['feedback'])}\n"
        f"<i>Clarity: {html.escape(res['clarity_note'])}</i>\n\n"
        f"🎙️ <b>Turn {res['next_turn']}/{res['max_turns']} — {html.escape(res['next_topic'])}</b>\n"
        f"<b>Question:</b> {html.escape(res['next_question'])}"
    )
    audio_out = res.get("audio_bytes")
    if audio_out:
        sent_id = await send_telegram_voice(
            client,
            token,
            chat_id,
            f"interview_q{res['next_turn']}.mp3",
            audio_out,
            caption=msg,
            reply_markup=end_kb,
        )
        if sent_id:
            return
    await send_telegram_message(client, token, chat_id, msg, reply_markup=end_kb)


async def _notify_gmail_sync_results(
    client: httpx.AsyncClient,
    token: str,
    sync_res: dict[str, Any],
    *,
    fallback_chat_id: str | None = None,
    verbose: bool = False,
) -> None:
    """Push high-priority Telegram alerts for interviews/scams and optionally report summary."""
    for item in sync_res.get("interviews") or []:
        cid = str(item.get("chat_id") or fallback_chat_id or "")
        if not cid:
            continue
        j_hash = str(item.get("job_hash") or "")
        msg = (
            "🎉 <b>INTERVIEW INVITE DETECTED!</b>\n"
            f"🏢 <b>Role:</b> {html.escape(_truncate(str(item.get('title') or ''), 100))}\n"
            f"✉️ <b>From:</b> <code>{html.escape(str(item.get('email_sender') or ''))}</code>\n"
            f"📌 <b>Subject:</b> {html.escape(str(item.get('email_subject') or ''))}"
        )
        kb = {
            "inline_keyboard": [
                [{"text": "🎙️ Launch Mock Interview", "callback_data": f"interview:{j_hash}"}]
            ]
        }
        await send_telegram_message(client, token, cid, msg, reply_markup=kb)

    for item in sync_res.get("scams") or []:
        cid = str(item.get("chat_id") or fallback_chat_id or "")
        if not cid:
            continue
        msg = (
            "⚠️ <b>POTENTIAL SCAM REPLY FLAGGED</b>\n"
            f"🏢 <b>Role:</b> {html.escape(_truncate(str(item.get('title') or ''), 100))}\n"
            f"✉️ <b>From:</b> <code>{html.escape(str(item.get('email_sender') or ''))}</code>\n"
            f"📌 <b>Subject:</b> {html.escape(str(item.get('email_subject') or ''))}\n"
            "<i>Do not pay any fees or share sensitive banking details.</i>"
        )
        await send_telegram_message(client, token, cid, msg)

    if verbose and fallback_chat_id:
        if not sync_res.get("enabled"):
            summary_msg = (
                "ℹ️ <b>Gmail Auto-Tracker is not configured</b> (set <code>GMAIL_EMAIL</code> and "
                "<code>GMAIL_APP_PASSWORD</code> in <code>.env</code>).\n"
                f"👻 Checked 30-day ghosted leads: <b>{len(sync_res.get('ghosted') or [])}</b> marked Ghosted."
            )
        elif sync_res.get("error"):
            summary_msg = f"⚠️ <b>Gmail Sync Error:</b> <code>{html.escape(str(sync_res['error']))}</code>"
        else:
            summary_msg = (
                "📬 <b>Gmail Sync Complete</b>\n"
                f"• Unread Emails Scanned: <b>{sync_res.get('checked_emails', 0)}</b>\n"
                f"• 🎉 Interviews: <b>{len(sync_res.get('interviews') or [])}</b> | "
                f"❌ Rejections: <b>{len(sync_res.get('rejected') or [])}</b> | "
                f"⚠️ Scams: <b>{len(sync_res.get('scams') or [])}</b>\n"
                f"• 👻 30d Auto-Ghosted: <b>{len(sync_res.get('ghosted') or [])}</b>"
            )
        await send_telegram_message(client, token, fallback_chat_id, summary_msg)


async def _handle_callback(
    client: httpx.AsyncClient,
    token: str,
    callback: dict[str, Any],
    scan_lock: asyncio.Lock,
) -> None:
    cb_id = str(callback.get("id") or "")
    data = str(callback.get("data") or "")
    message = callback.get("message") or {}
    chat_id = str((message.get("chat") or {}).get("id") or "")
    msg_id = message.get("message_id")
    from_user = callback.get("from") or {}
    username = str(from_user.get("username") or "")
    first_name = str(from_user.get("first_name") or "")

    if not chat_id:
        await tg_api(client, token, "answerCallbackQuery", {"callback_query_id": cb_id})
        return

    if data.startswith("cmd:"):
        action = data.split(":", 1)[1]
        await tg_api(client, token, "answerCallbackQuery", {"callback_query_id": cb_id})
        await _handle_command(
            client, token, chat_id, f"/{action}", scan_lock, username=username, first_name=first_name
        )
        return

    if data.startswith("skill:"):
        skill_key = data.split(":", 1)[1]
        user = toggle_user_skill(chat_id, skill_key)
        await tg_api(client, token, "answerCallbackQuery", {"callback_query_id": cb_id, "text": "Stack updated!"})
        if msg_id:
            await tg_api(
                client,
                token,
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": msg_id,
                    "text": format_start_dashboard(user),
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                    "reply_markup": build_onboarding_keyboard(user),
                },
            )
        return

    if data.startswith("mode:"):
        mode_key = data.split(":", 1)[1]
        user = set_user_mode(chat_id, mode_key)
        await tg_api(client, token, "answerCallbackQuery", {"callback_query_id": cb_id, "text": f"Mode: {mode_key}"})
        if msg_id:
            await tg_api(
                client,
                token,
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": msg_id,
                    "text": format_start_dashboard(user),
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                    "reply_markup": build_onboarding_keyboard(user),
                },
            )
        return

    if data.startswith("cfg:"):
        parts = data.split(":")
        if parts[1] == "toggle_alerts":
            user = toggle_user_alerts(chat_id)
        elif parts[1] == "toggle_ai":
            user = toggle_user_ai_enabled(chat_id)
        elif parts[1] == "score" and len(parts) == 3 and parts[2].isdigit():
            user = set_user_min_score(chat_id, int(parts[2]))
        elif parts[1] == "win" and len(parts) == 3:
            user = set_user_linkedin_window(chat_id, parts[2])
        else:
            user = get_or_create_user(chat_id)
        await tg_api(client, token, "answerCallbackQuery", {"callback_query_id": cb_id, "text": "Settings saved!"})
        if msg_id:
            await tg_api(
                client,
                token,
                "editMessageText",
                {
                    "chat_id": chat_id,
                    "message_id": msg_id,
                    "text": format_settings_message(user),
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                    "reply_markup": build_settings_keyboard(user),
                },
            )
        return

    if data.startswith("cv:"):
        job_hash = data.split(":", 1)[1]
        job_row = get_job_for_cv(job_hash)
        if not job_row:
            await tg_api(
                client,
                token,
                "answerCallbackQuery",
                {"callback_query_id": cb_id, "text": "Lead details not found."},
            )
            return
        await tg_api(
            client,
            token,
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "⏳ Tailoring ATS CV..."},
        )
        status_msg_id = await send_telegram_message(
            client, token, chat_id, "⏳ Tailoring ATS CV..."
        )
        try:
            user = get_or_create_user(chat_id, username=username, first_name=first_name)
            pdf_bytes, meta = await generate_tailored_cv_pdf_async(job_row, user)
            filename = meta["filename"]
            matched_str = ", ".join(meta.get("matched_skills") or []) or "Core Stack"
            top_proj = str(meta.get("top_project") or "Portfolio").split(" - ", 1)[0]
            caption = (
                f"📄 <b>Tailored ATS CV Ready</b> (<code>{html.escape(filename)}</code>)\n"
                f"• Focus: <code>{html.escape(str(meta.get('headline') or ''))}</code>\n"
                f"• Prioritized Skills: <code>{html.escape(matched_str)}</code>\n"
                f"• Top Project: <b>{html.escape(top_proj)}</b>"
            )
            await send_telegram_document(client, token, chat_id, filename, pdf_bytes, caption)
        finally:
            if status_msg_id:
                await tg_api(
                    client,
                    token,
                    "deleteMessage",
                    {"chat_id": chat_id, "message_id": status_msg_id},
                )
        return

    if data.startswith("outreach:"):
        job_hash = data.split(":", 1)[1]
        job_row = get_job_for_cv(job_hash)
        if not job_row:
            await tg_api(
                client,
                token,
                "answerCallbackQuery",
                {"callback_query_id": cb_id, "text": "Lead details not found."},
            )
            return
        await tg_api(
            client,
            token,
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "✉️ Crafting Cold Email & LinkedIn DM..."},
        )
        user = get_or_create_user(chat_id, username=username, first_name=first_name)
        master_cv = load_master_cv(user_profile=user)
        kit = await generate_outreach_kit(job_row, master_cv=master_cv)
        role_title = html.escape(_truncate(str(job_row.get("title") or "Role"), 80))
        dm_len = len(kit["linkedin_dm"])
        outreach_msg = (
            f"✉️ <b>One-Click Outreach Kit</b> — <i>{role_title}</i>\n\n"
            "<b>1. Cold Email (tap to copy):</b>\n"
            f"<pre>Subject: {html.escape(kit['email_subject'])}\n\n{html.escape(kit['cold_email'])}</pre>\n\n"
            f"<b>2. LinkedIn DM ({dm_len}/300 chars — tap to copy):</b>\n"
            f"<pre>{html.escape(kit['linkedin_dm'])}</pre>"
        )
        await send_telegram_message(client, token, chat_id, outreach_msg)
        return

    if data.startswith("autofill:"):
        job_hash = data.split(":", 1)[1]
        job_row = get_job_for_cv(job_hash)
        if not job_row:
            await tg_api(
                client, token, "answerCallbackQuery", {"callback_query_id": cb_id, "text": "Lead not found."}
            )
            return
        await tg_api(
            client,
            token,
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "⚡ Launching stealth autofill..."},
        )
        status_msg_id = await send_telegram_message(
            client, token, chat_id, "⏳ Opening application form, attaching tailored CV, and filling fields..."
        )
        try:
            user = get_or_create_user(chat_id, username=username, first_name=first_name)
            sess = await AUTO_APPLY_MANAGER.start_session(chat_id, job_hash, job_row, user_profile=user)
            if sess.status == "awaiting_confirmation" and sess.screenshot_bytes:
                filled_summary = ", ".join(f["field"] for f in sess.filled_fields[:8]) or "Form opened"
                unresolved_note = (
                    f"\n⚠️ <b>Unresolved Required:</b> <code>{html.escape(', '.join(sess.unresolved_required[:4]))}</code>"
                    if sess.unresolved_required
                    else ""
                )
                cap = (
                    f"⚡ <b>Form Pre-Filled — Review Before Submitting</b>\n"
                    f"• <b>Role:</b> {html.escape(_truncate(str(job_row.get('title') or ''), 70))}\n"
                    f"• <b>CV Attached:</b> <code>{html.escape(sess.cv_filename)}</code>\n"
                    f"• <b>Fields Filled ({len(sess.filled_fields)}):</b> <code>{html.escape(_truncate(filled_summary, 180))}</code>"
                    f"{unresolved_note}\n"
                    f"<i>Session auto-closes in {AUTO_APPLY_TIMEOUT_SECONDS // 60}m if not confirmed.</i>"
                )
                kb = {
                    "inline_keyboard": [
                        [
                            {"text": "🚀 Confirm & Submit", "callback_data": f"af_ok:{job_hash}"},
                            {"text": "❌ Cancel", "callback_data": f"af_no:{job_hash}"},
                        ]
                    ]
                }
                await send_telegram_photo(
                    client, token, chat_id, "autofill_preview.png", sess.screenshot_bytes, caption=cap, reply_markup=kb
                )
            elif sess.status == "blocked":
                note = f"🛑 <b>Auto-Fill Paused (Human Action Needed)</b>\n{html.escape(sess.blocker_reason or '')}"
                if sess.screenshot_bytes:
                    await send_telegram_photo(
                        client, token, chat_id, "autofill_blocked.png", sess.screenshot_bytes, caption=note
                    )
                else:
                    await send_telegram_message(client, token, chat_id, note)
            else:
                await send_telegram_message(
                    client,
                    token,
                    chat_id,
                    f"⚠️ <b>Auto-Fill Stopped Safely:</b> <code>{html.escape(sess.error_message or 'Unknown error')}</code>",
                )
        finally:
            if status_msg_id:
                await tg_api(client, token, "deleteMessage", {"chat_id": chat_id, "message_id": status_msg_id})
        return

    if data.startswith("af_ok:"):
        job_hash = data.split(":", 1)[1]
        await tg_api(
            client, token, "answerCallbackQuery", {"callback_query_id": cb_id, "text": "🚀 Submitting application..."}
        )
        sess = await AUTO_APPLY_MANAGER.confirm_and_submit(chat_id, job_hash)
        if not sess:
            await send_telegram_message(
                client, token, chat_id, "⏱️ Autofill session expired. Tap ⚡ Auto-Fill Form again to restart."
            )
            return
        if sess.status == "submitted":
            update_user_lead_status(chat_id, job_hash, "applied")
            cap = "✅ <b>Application Submitted & Logged!</b> (+5d follow-up scheduled in /pipeline)"
            if sess.confirmation_screenshot_bytes:
                await send_telegram_photo(
                    client, token, chat_id, "autofill_submitted.png", sess.confirmation_screenshot_bytes, caption=cap
                )
            else:
                await send_telegram_message(client, token, chat_id, cap)
        else:
            err_note = sess.blocker_reason or sess.error_message or "Could not confirm submission."
            msg = f"⚠️ <b>Submission Halted:</b> {html.escape(err_note)}"
            if sess.confirmation_screenshot_bytes:
                await send_telegram_photo(
                    client, token, chat_id, "autofill_halt.png", sess.confirmation_screenshot_bytes, caption=msg
                )
            else:
                await send_telegram_message(client, token, chat_id, msg)
        return

    if data.startswith("af_no:"):
        job_hash = data.split(":", 1)[1]
        closed = await AUTO_APPLY_MANAGER.cancel_session(chat_id, job_hash)
        await tg_api(
            client,
            token,
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "❌ Cancelled and closed browser." if closed else "Session already closed."},
        )
        await send_telegram_message(client, token, chat_id, "❌ Auto-fill cancelled; browser session cleaned up.")
        return

    if data.startswith("recon:"):
        job_hash = data.split(":", 1)[1]
        job_row = get_job_for_cv(job_hash)
        if not job_row:
            await tg_api(
                client, token, "answerCallbackQuery", {"callback_query_id": cb_id, "text": "Lead details not found."}
            )
            return
        await tg_api(
            client, token, "answerCallbackQuery", {"callback_query_id": cb_id, "text": "🩻 Running Deep Technical Recon..."}
        )
        status_msg_id = await send_telegram_message(
            client, token, chat_id, "🩻 Running Deep Technical Recon & building Quick Wins Audit PDF..."
        )
        try:
            user = get_or_create_user(chat_id, username=username, first_name=first_name)
            report, audit_pdf, audit_filename = await run_deep_recon(job_row, user_profile=user)
            stack_str = html.escape(", ".join(report.stack_signals) or "Not exposed")
            missing_hdrs = html.escape(", ".join(report.security_headers_missing) or "None")
            emails_str = html.escape(", ".join(report.discovered_emails) or "None listed")
            gh_line = (
                f"🐙 <b>GitHub:</b> <code>{html.escape(report.github_org)}</code> ({len(report.github_repos)} repos, {len(report.github_issues)} open issues)\n"
                if report.github_org
                else "🐙 <b>GitHub:</b> No public org matched\n"
            )
            mx_txt = "Valid MX ✅" if report.mx_valid else ("No MX ❌" if report.mx_valid is False else "Unknown")
            briefing = (
                f"🩻 <b>Deep Technical Recon — {html.escape(report.company)}</b> (<code>{html.escape(report.domain)}</code>)\n"
                f"• <b>Stack Signals:</b> <code>{stack_str}</code>\n"
                f"• <b>HTTP / TTFB:</b> <code>{report.http_status or 'N/A'}</code> | <code>{report.ttfb_ms or 'N/A'} ms</code>\n"
                f"• <b>Missing Security Headers:</b> <code>{missing_hdrs}</code>\n"
                f"{gh_line}"
                f"• <b>HR / Public Emails:</b> <code>{emails_str}</code> (<code>{mx_txt}</code>)\n\n"
                "✉️ <b>Proof-of-Work Cold Email (tap to copy):</b>\n"
                f"<pre>Subject: {html.escape(report.cold_email_subject)}\n\n{html.escape(report.cold_email_body)}</pre>\n\n"
                f"💬 <b>Proof-of-Work LinkedIn DM ({len(report.linkedin_dm)}/300 chars):</b>\n"
                f"<pre>{html.escape(report.linkedin_dm)}</pre>"
            )
            await send_telegram_message(client, token, chat_id, briefing)
            await send_telegram_document(
                client,
                token,
                chat_id,
                audit_filename,
                audit_pdf,
                caption=f"📑 <b>1-Page Quick Wins Audit</b> for <b>{html.escape(report.company)}</b>",
            )
        finally:
            if status_msg_id:
                await tg_api(client, token, "deleteMessage", {"chat_id": chat_id, "message_id": status_msg_id})
        return

    if data.startswith("interview:"):
        job_hash = data.split(":", 1)[1]
        job_row = get_job_for_cv(job_hash)
        if not job_row:
            await tg_api(
                client, token, "answerCallbackQuery", {"callback_query_id": cb_id, "text": "Lead details not found."}
            )
            return
        await tg_api(
            client, token, "answerCallbackQuery", {"callback_query_id": cb_id, "text": "🎙️ Starting Mock Interview..."}
        )
        user = get_or_create_user(chat_id, username=username, first_name=first_name)
        await _start_mock_interview_flow(client, token, chat_id, job_hash, job_row, user)
        return

    if data.startswith("iv_end:"):
        ended = VOICE_INTERVIEW_MANAGER.end_session(chat_id)
        await tg_api(
            client,
            token,
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": "🛑 Mock interview ended." if ended else "Interview already ended."},
        )
        if ended:
            await send_telegram_message(client, token, chat_id, "🛑 Mock interview session ended cleanly.")
        return

    if data.startswith("blacklist:"):
        job_hash = data.split(":", 1)[1]
        job_row = get_job_for_cv(job_hash)
        if not job_row:
            await tg_api(
                client,
                token,
                "answerCallbackQuery",
                {"callback_query_id": cb_id, "text": "Lead not found."},
            )
            return
        comp_name = _extract_company_target(
            str(job_row.get("company") or ""), str(job_row.get("title") or "")
        )
        blacklist_company(chat_id, comp_name)
        lead = update_user_lead_status(chat_id, job_hash, "skipped")
        await tg_api(
            client,
            token,
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": f"🚫 Blacklisted {comp_name}!"},
        )
        await _refresh_lead_card_message(
            client,
            token,
            chat_id,
            msg_id,
            job_hash,
            lead,
            status_label="blacklisted",
            keyboard_status="skipped",
            fallback_company=comp_name,
        )
        return

    if data.startswith("status:"):
        _, new_status, job_hash = data.split(":", 2)
        if new_status not in ("applied", "saved", "skipped"):
            await tg_api(client, token, "answerCallbackQuery", {"callback_query_id": cb_id})
            return
        lead = update_user_lead_status(chat_id, job_hash, new_status)
        toast = {
            "applied": "✅ Applied (5d follow-up scheduled)!",
            "saved": "⭐ Saved to bookmarks (/saved)!",
            "skipped": "❌ Skipped lead.",
        }[new_status]
        await tg_api(
            client,
            token,
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": toast},
        )
        await _refresh_lead_card_message(
            client,
            token,
            chat_id,
            msg_id,
            job_hash,
            lead,
            status_label=new_status,
            keyboard_status=new_status,
        )
        return

    await tg_api(client, token, "answerCallbackQuery", {"callback_query_id": cb_id})


async def run_polling_bot() -> None:
    """Run multi-user interactive Telegram Command Center + periodic background scanner."""
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN must be set to run the Telegram bot.")

    init_db()
    scan_lock = asyncio.Lock()

    async def periodic_scanner() -> None:
        while True:
            await asyncio.sleep(BOT_SCAN_INTERVAL_MINUTES * 60)
            if scan_lock.locked():
                continue
            try:
                async with scan_lock:
                    summary = await run_scan_cycle(notify=True)
                print(f"[AUTO-SCAN] {summary}")
            except Exception as exc:
                print(f"[WARN] Periodic scan error: {exc}")

    async def periodic_followups() -> None:
        while True:
            await asyncio.sleep(6 * 3600)
            try:
                async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as f_client:
                    sent = await process_due_followups(
                        client=f_client, token=token, days=FOLLOWUP_DAYS
                    )
                if sent:
                    print(f"[FOLLOWUPS] Sent {sent} reminder(s).")
            except Exception as exc:
                print(f"[WARN] Periodic follow-up error: {exc}")

    async def periodic_gmail_sync() -> None:
        while True:
            await asyncio.sleep(GMAIL_SYNC_INTERVAL_MINUTES * 60)
            try:
                async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as g_client:
                    sync_res = await sync_gmail_and_ghosts()
                    await _notify_gmail_sync_results(g_client, token, sync_res, verbose=False)
            except Exception as exc:
                print(f"[WARN] Periodic Gmail sync error: {exc}")

    async with httpx.AsyncClient(timeout=40.0) as client:
        await _register_bot_commands(client, token)
        print("[BOT] Multi-User Telegram Sniper v5.0.0 online.")
        bg_task = asyncio.create_task(periodic_scanner())
        followup_task = asyncio.create_task(periodic_followups())
        gmail_task = asyncio.create_task(periodic_gmail_sync())
        offset = 0

        try:
            while True:
                res = await tg_api(
                    client,
                    token,
                    "getUpdates",
                    {
                        "offset": offset,
                        "timeout": 25,
                        "allowed_updates": ["message", "callback_query"],
                    },
                    timeout=35.0,
                )
                if not res:
                    await asyncio.sleep(3.0)
                    continue

                for upd in res.get("result") or []:
                    offset = max(offset, int(upd.get("update_id", 0)) + 1)
                    if "callback_query" in upd:
                        await _handle_callback(client, token, upd["callback_query"], scan_lock)
                    elif "message" in upd:
                        msg = upd["message"]
                        chat_id = str((msg.get("chat") or {}).get("id") or "")
                        text = str(msg.get("text") or "").strip()
                        voice = msg.get("voice")
                        if not chat_id:
                            continue
                        if text.startswith("/"):
                            from_user = msg.get("from") or {}
                            await _handle_command(
                                client,
                                token,
                                chat_id,
                                text,
                                scan_lock,
                                username=str(from_user.get("username") or ""),
                                first_name=str(from_user.get("first_name") or ""),
                            )
                        elif VOICE_INTERVIEW_MANAGER.get_session(chat_id) and (voice or text):
                            await _handle_interview_reply(
                                client,
                                token,
                                chat_id,
                                text_answer=text,
                                voice_file_id=str((voice or {}).get("file_id") or ""),
                                voice_mime=str((voice or {}).get("mime_type") or "audio/ogg"),
                            )
        finally:
            bg_task.cancel()
            followup_task.cancel()
            gmail_task.cancel()
            await AUTO_APPLY_MANAGER.close_all()


async def send_test_dashboard() -> bool:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set to send the test dashboard."
        )
    user = get_or_create_user(chat_id)
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
        await _register_bot_commands(client, token)
        msg_id = await send_telegram_message(
            client,
            token,
            chat_id,
            format_start_dashboard(user),
            build_onboarding_keyboard(user),
        )
        return msg_id is not None
