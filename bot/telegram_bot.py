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
    BOT_SCAN_INTERVAL_MINUTES,
    FOLLOWUP_DAYS,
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
from core.cv_generator import (
    generate_tailored_cv_pdf,
    generate_tailored_cv_pdf_async,
    inspect_cv_adaptation,
)
from core.cv_profile import load_master_cv
from core.db import (
    blacklist_company,
    compute_job_hash,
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
from core.filters import FilterStats, filter_candidates
from core.intelligence import deduplicate_jobs_fuzzy, normalize_company
from core.local_brain import rank_and_analyze_jobs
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
    """Build inline Sniper + One-Click Apply Kit buttons."""
    row1: list[dict[str, str]] = []

    if contact_method == "email" and extracted_email:
        row1.append(
            {
                "text": "✉️ Gmail Compose",
                "url": _gmail_compose_url(extracted_email, title),
            }
        )
    elif contact_method == "reddit_dm" and apply_url.startswith("http"):
        row1.append({"text": "💬 DM on Reddit", "url": apply_url})
    elif contact_method in ("github_issue", "algora_bounty") and apply_url.startswith("http"):
        row1.append({"text": "💰 Paid Bounty", "url": apply_url})
    elif contact_method in ("direct_ats", "Direct ATS (Free)") and apply_url.startswith("http"):
        row1.append({"text": "🔗 Direct ATS (Free)", "url": apply_url})
    elif apply_url.startswith("http"):
        row1.append({"text": "🔗 Direct Apply Free", "url": apply_url})

    if listing_url.startswith("http") and (
        not row1 or row1[0].get("url") != listing_url
    ):
        row1.append({"text": "🔗 Open Post", "url": listing_url})

    row2 = [
        {"text": "📄 Tailor CV (PDF)", "callback_data": f"cv:{job_hash}"},
        {"text": "✉️ Cold Email / DM", "callback_data": f"outreach:{job_hash}"},
    ]
    row3 = [
        {
            "text": "✅ Applied (Follow-up scheduled)" if status == "applied" else "✅ Mark Applied",
            "callback_data": f"status:applied:{job_hash}",
        },
        {"text": "🚫 Blacklist Company", "callback_data": f"blacklist:{job_hash}"},
    ]
    row4 = [
        {"text": "🎯 Find Recruiter", "url": _recruiter_search_url(company, title)},
        {
            "text": "⭐ Saved ✓" if status == "saved" else "⭐ Save",
            "callback_data": f"status:saved:{job_hash}",
        },
    ]

    keyboard: list[list[dict[str, str]]] = []
    if row1:
        keyboard.append(row1)
    keyboard.extend([row2, row3, row4])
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
        "<i>Commands:</i> /scan • /fresh • /direct • /bounties • /saved • /pipeline • /watchlist • /blacklist • /settings • /stats"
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
    """Upload an in-memory tailored PDF resume directly to Telegram via sendDocument."""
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
    """Render user's Mini-CRM pipeline: applied jobs, pending follow-ups & company blacklist."""
    pipe = get_pipeline_summary(chat_id)
    st = get_stats(chat_id=chat_id)
    applied = pipe["applied_jobs"]
    pending = pipe["pending_followups"]
    blacklisted = pipe["blacklisted_companies"]

    lines = [
        "📋 <b>Mini-CRM Pipeline</b>",
        f"✅ Applied: <b>{st['applied_count']}</b> | ⏰ Pending Follow-ups: <b>{len(pending)}</b> | 🚫 Blacklisted: <b>{len(blacklisted)}</b>\n",
    ]
    if applied:
        lines.append("<b>Recent Applied Leads:</b>")
        for row in applied[:6]:
            title = html.escape(_truncate(str(row.get("title") or "Role"), 55))
            due = str(row.get("follow_up_due") or "")[:10]
            flag = "✓ followed up" if row.get("followup_sent") else f"follow-up {due}"
            lines.append(f"• {title} (<code>{html.escape(flag)}</code>)")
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
                {"command": "pipeline", "description": "Mini-CRM: applied leads, follow-ups & blacklist"},
                {"command": "followups", "description": "Check 5-day applied leads needing follow-up"},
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

    async with httpx.AsyncClient(timeout=40.0) as client:
        await _register_bot_commands(client, token)
        print("[BOT] Multi-User Telegram Sniper online (zero external API keys).")
        bg_task = asyncio.create_task(periodic_scanner())
        followup_task = asyncio.create_task(periodic_followups())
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
                        if not chat_id or not text.startswith("/"):
                            continue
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
        finally:
            bg_task.cancel()
            followup_task.cancel()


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
