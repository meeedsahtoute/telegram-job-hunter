"""Interactive Telegram Command Center & Lead Notifier (polling + one-shot)."""

from __future__ import annotations

import asyncio
import html
import os
import re
from typing import Any
from urllib.parse import quote_plus

import httpx

from config import BOT_SCAN_INTERVAL_MINUTES, MIN_MATCH_SCORE, PORTFOLIO_URL, REQUEST_TIMEOUT
from core.ai_engine import analyze_jobs
from core.db import (
    filter_unseen_jobs,
    get_lead,
    get_stats,
    increment_metric,
    init_db,
    record_filtered,
    sync_seen_json,
    update_lead_status,
    upsert_lead,
)
from core.filters import FilterStats, filter_candidates
from sources import JobListing, fetch_all_sources

TELEGRAM_API_BASE = "https://api.telegram.org/bot{token}/{method}"
MAX_TELEGRAM_TEXT_LEN = 3950


def _score_badge(score: int) -> str:
    if score >= 90:
        return f"🔥 {score}/100"
    if score >= 80:
        return f"⚡ {score}/100"
    return f"✅ {score}/100"


def _contact_badge(contact_method: str) -> str:
    return {
        "reddit_dm": "🟢 Free Direct DM",
        "email": "🟢 Direct Email",
        "github_issue": "🟢 GitHub Bounty",
        "direct_apply": "🟢 Free Direct Apply",
    }.get(contact_method, "🟢 Free Direct")


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."


def _clean_subject(title: str) -> str:
    cleaned = re.sub(r"^\s*\[[^\]]+\]\s*", "", title).strip()
    return (cleaned or "Developer Role / Project")[:90]


def _gmail_compose_url(email: str, title: str) -> str:
    subject = f"Re: {_clean_subject(title)}"
    return (
        f"https://mail.google.com/mail/?view=cm&fs=1"
        f"&to={quote_plus(email)}&su={quote_plus(subject)}"
    )


def format_lead_message(
    job: dict[str, Any],
    analysis: dict[str, Any],
    status_label: str | None = None,
) -> str:
    """Format an HTML-escaped lead alert with score, Darija summary, and copyable pitch."""
    score = int(analysis.get("match_score", 0))
    source = html.escape(str(job.get("source") or "Unknown"))
    contact_method = str(analysis.get("contact_method") or job.get("contact_method") or "direct_apply")
    contact_label = html.escape(_contact_badge(contact_method))
    title = html.escape(_truncate(str(job.get("title") or "Untitled"), 200))
    budget = html.escape(_truncate(str(analysis.get("budget") or job.get("budget") or "Not specified"), 100))
    darija = html.escape(_truncate(str(analysis.get("darija_summary") or ""), 500))
    pitch = html.escape(_truncate(str(analysis.get("custom_pitch") or ""), 1300))
    email = str(analysis.get("extracted_email") or job.get("extracted_email") or "").strip()

    status_banner = ""
    if status_label == "applied":
        status_banner = "✅ <b>STATUS: APPLIED</b>\n"
    elif status_label == "skipped":
        status_banner = "❌ <b>STATUS: SKIPPED</b>\n"

    parts = [
        status_banner + f"<b>{html.escape(_score_badge(score))}</b> | <code>{source}</code> | {contact_label}",
        f"<b>{title}</b>",
        f"💰 <b>Budget:</b> {budget}",
    ]
    if email:
        parts.append(f"✉️ <b>Direct Email:</b> <code>{html.escape(email)}</code>")
    if darija:
        parts.extend(["", f"🇲🇦 <b>Darija:</b>\n{darija}"])

    parts.extend(
        [
            "",
            "📋 <b>Tailored Pitch (tap to copy):</b>",
            f"<pre>{pitch}</pre>",
        ]
    )

    msg = "\n".join(parts)
    if len(msg) > MAX_TELEGRAM_TEXT_LEN:
        overflow = len(msg) - MAX_TELEGRAM_TEXT_LEN + 30
        trimmed = html.escape(
            _truncate(str(analysis.get("custom_pitch") or ""), max(200, 1300 - overflow))
        )
        parts[-1] = f"<pre>{trimmed}</pre>"
        msg = "\n".join(parts)
    return msg


def build_lead_keyboard(
    job_id: str,
    title: str,
    listing_url: str,
    apply_url: str,
    contact_method: str,
    extracted_email: str | None,
    status: str = "new",
) -> dict[str, Any]:
    """Build inline keyboard with direct contact, listing link, and Applied/Skip buttons."""
    row1: list[dict[str, str]] = []

    if contact_method == "reddit_dm" and apply_url.startswith("http"):
        row1.append({"text": "💬 DM on Reddit", "url": apply_url})
    elif contact_method == "email" and extracted_email:
        row1.append(
            {
                "text": "✉️ Send Email",
                "url": _gmail_compose_url(extracted_email, title),
            }
        )
    elif contact_method == "github_issue" and apply_url.startswith("http"):
        row1.append({"text": "💎 Open Bounty", "url": apply_url})
    elif apply_url.startswith("http"):
        row1.append({"text": "🔗 Apply Free", "url": apply_url})

    if listing_url.startswith("http") and (
        not row1 or row1[0].get("url") != listing_url
    ):
        row1.append({"text": "🔗 Open Listing", "url": listing_url})

    if status == "applied":
        row2 = [
            {"text": "✅ Applied (Saved)", "callback_data": f"noop:{job_id}"},
            {"text": "❌ Mark Skip", "callback_data": f"skip:{job_id}"},
        ]
    elif status == "skipped":
        row2 = [
            {"text": "✅ Mark Applied", "callback_data": f"applied:{job_id}"},
            {"text": "❌ Skipped", "callback_data": f"noop:{job_id}"},
        ]
    else:
        row2 = [
            {"text": "✅ Applied", "callback_data": f"applied:{job_id}"},
            {"text": "❌ Skip", "callback_data": f"skip:{job_id}"},
        ]

    keyboard: list[list[dict[str, str]]] = []
    if row1:
        keyboard.append(row1)
    keyboard.append(row2)
    return {"inline_keyboard": keyboard}


def _dashboard_keyboard() -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [
                {"text": "🔍 Scan Now", "callback_data": "cmd:scan"},
                {"text": "💎 GitHub Bounties", "callback_data": "cmd:bounties"},
            ],
            [
                {"text": "📊 Stats", "callback_data": "cmd:stats"},
                {"text": "🌐 Portfolio", "url": PORTFOLIO_URL},
            ],
        ]
    }


def format_start_dashboard() -> str:
    return (
        "🎯 <b>Zero-Paywall Direct-Contact Sniper</b>\n"
        "100% Free Direct Clients &amp; Paid Bounties Only.\n\n"
        "<b>Active Free Sources:</b>\n"
        "• Reddit Clients (<code>r/forhire</code>, <code>r/freelance_forhire</code>, <code>r/hiring</code>, <code>r/remotejs</code>, <code>r/Jobs4Bitcoins</code>, <code>r/laravel</code>, <code>r/nextjs</code>)\n"
        "• Hacker News (<code>Ask HN: Who is hiring?</code> direct emails)\n"
        "• GitHub Paid Bounties (<code>TS/JS/Python/PHP/Rust/Kotlin</code>)\n"
        "• Free Remote APIs (<code>Remotive</code>, <code>Himalayas</code>, <code>Jobicy</code>, <code>Arbeitnow</code>, <code>WWR</code>)\n\n"
        "<b>Active Filters:</b>\n"
        "• Paywall Killer: Blocks Upwork, Fiverr, Freelancer, Toptal, FlexJobs, Bark, Guru &amp; redirect traps\n"
        "• Role Blacklist: Drops Recruiter, HR, Sales, Marketing, Support, Copywriter\n"
        f"• AI Match Threshold: <b>{MIN_MATCH_SCORE}/100+</b>\n\n"
        "<b>Commands:</b> /scan • /bounties • /stats"
    )


def format_stats_message() -> str:
    st = get_stats()
    return (
        "📊 <b>Job Sniper — Live Statistics</b>\n\n"
        f"🔎 <b>Total Scanned:</b> {st['total_scanned']}\n"
        f"🛡️ <b>Paywalls Blocked:</b> {st['paywalls_filtered']}\n"
        f"🚫 <b>Non-Dev / Geo-Locked Dropped:</b> {st['non_dev_filtered']}\n"
        f"📨 <b>Leads Sent:</b> {st['leads_sent']}\n"
        f"✅ <b>Applied:</b> {st['applied_count']}\n"
        f"❌ <b>Skipped:</b> {st['skipped_count']}\n"
        f"🗂️ <b>Total Tracked in SQLite:</b> {st['total_tracked']}"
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
                retry_after = int(
                    resp.json().get("parameters", {}).get("retry_after", 4)
                )
                await asyncio.sleep(max(1, min(retry_after, 30)) + 1)
                continue
            data = resp.json()
            if not resp.is_success or not data.get("ok"):
                print(f"[ERROR] Telegram {method} failed ({resp.status_code}): {resp.text[:300]}")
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


async def _register_bot_commands(client: httpx.AsyncClient, token: str) -> None:
    await tg_api(
        client,
        token,
        "setMyCommands",
        {
            "commands": [
                {"command": "start", "description": "Show active sources, filters & actions"},
                {"command": "scan", "description": "Scan all free direct-contact sources now"},
                {"command": "bounties", "description": "Fetch latest open paid GitHub bounties"},
                {"command": "stats", "description": "View SQLite scanned, blocked & applied stats"},
            ]
        },
    )


async def run_scan_cycle(
    bounties_only: bool = False,
    notify: bool = True,
) -> dict[str, Any]:
    """Execute a full fetch -> paywall/role filter -> AI analyze -> SQLite -> Telegram cycle."""
    init_db()
    all_jobs: list[JobListing] = await fetch_all_sources(bounties_only=bounties_only)
    increment_metric("total_scanned", len(all_jobs))

    unseen = filter_unseen_jobs(all_jobs)
    if not unseen:
        sync_seen_json()
        return {
            "fetched": len(all_jobs),
            "unseen": 0,
            "filter_stats": FilterStats(),
            "evaluated": 0,
            "sent": 0,
        }

    kept, rejected, fstats = await filter_candidates(unseen, follow_redirects=True)
    for rej_job, reason in rejected:
        record_filtered(rej_job, status=f"rejected_{reason}")

    increment_metric("paywalls_filtered", fstats.paywalls_blocked)
    increment_metric(
        "non_dev_filtered", fstats.role_blacklisted + fstats.geo_locked + fstats.off_stack
    )

    analyzed = await analyze_jobs(kept)
    sent_count = 0

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()

    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
        for item in analyzed:
            job: JobListing = item["job"]
            analysis: dict[str, Any] = item["analysis"]

            if not analysis.get("should_alert", False):
                upsert_lead(job, analysis, status="rejected_ai")
                continue

            msg_id: int | None = None
            if notify:
                if not token or not chat_id:
                    raise RuntimeError(
                        "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID must be set to send alerts."
                    )
                text = format_lead_message(job.to_dict(), analysis)
                markup = build_lead_keyboard(
                    job_id=job.id,
                    title=job.title,
                    listing_url=job.url,
                    apply_url=job.apply_url,
                    contact_method=str(analysis.get("contact_method") or job.contact_method),
                    extracted_email=analysis.get("extracted_email") or job.extracted_email,
                    status="new",
                )
                msg_id = await send_telegram_message(client, token, chat_id, text, markup)
                if msg_id is not None:
                    sent_count += 1
                    increment_metric("leads_sent", 1)
                    await asyncio.sleep(0.5)

            upsert_lead(
                job,
                analysis,
                status="new" if msg_id is not None else "evaluated",
                telegram_message_id=msg_id,
            )

    sync_seen_json()
    return {
        "fetched": len(all_jobs),
        "unseen": len(unseen),
        "filter_stats": fstats,
        "evaluated": len(analyzed),
        "sent": sent_count,
    }


def _format_scan_report(label: str, summary: dict[str, Any]) -> str:
    fs: FilterStats = summary["filter_stats"]
    return (
        f"✅ <b>{html.escape(label)} Complete</b>\n"
        f"• Fetched: <b>{summary['fetched']}</b> ({summary['unseen']} unseen)\n"
        f"• Paywalls Killed: <b>{fs.paywalls_blocked}</b>\n"
        f"• Non-Dev / Geo Dropped: <b>{fs.role_blacklisted + fs.geo_locked + fs.off_stack}</b>\n"
        f"• AI Evaluated: <b>{summary['evaluated']}</b>\n"
        f"• High-Match Alerts Sent: <b>{summary['sent']}</b>"
    )


async def _handle_command(
    client: httpx.AsyncClient,
    token: str,
    chat_id: str,
    command_text: str,
    scan_lock: asyncio.Lock,
) -> None:
    cmd = command_text.strip().split()[0].split("@")[0].lower()

    if cmd == "/start":
        await send_telegram_message(
            client, token, chat_id, format_start_dashboard(), _dashboard_keyboard()
        )
    elif cmd == "/stats":
        await send_telegram_message(
            client, token, chat_id, format_stats_message(), _dashboard_keyboard()
        )
    elif cmd == "/scan":
        if scan_lock.locked():
            await send_telegram_message(
                client, token, chat_id, "⏳ A scan is already running. Please wait a moment..."
            )
            return
        await send_telegram_message(
            client, token, chat_id, "🔍 Scanning all free direct-contact sources..."
        )
        async with scan_lock:
            summary = await run_scan_cycle(bounties_only=False, notify=True)
        await send_telegram_message(
            client, token, chat_id, _format_scan_report("Full Scan", summary)
        )
    elif cmd == "/bounties":
        if scan_lock.locked():
            await send_telegram_message(
                client, token, chat_id, "⏳ A scan is already running. Please wait a moment..."
            )
            return
        await send_telegram_message(
            client, token, chat_id, "💎 Fetching latest open paid GitHub bounties..."
        )
        async with scan_lock:
            summary = await run_scan_cycle(bounties_only=True, notify=True)
        await send_telegram_message(
            client, token, chat_id, _format_scan_report("GitHub Bounties", summary)
        )


async def _handle_callback(
    client: httpx.AsyncClient,
    token: str,
    allowed_chat_id: str,
    callback: dict[str, Any],
    scan_lock: asyncio.Lock,
) -> None:
    cb_id = str(callback.get("id") or "")
    data = str(callback.get("data") or "")
    message = callback.get("message") or {}
    msg_chat_id = str((message.get("chat") or {}).get("id") or "")
    msg_id = message.get("message_id")

    if allowed_chat_id and msg_chat_id != allowed_chat_id:
        await tg_api(client, token, "answerCallbackQuery", {"callback_query_id": cb_id})
        return

    if data.startswith("cmd:"):
        action = data.split(":", 1)[1]
        await tg_api(client, token, "answerCallbackQuery", {"callback_query_id": cb_id})
        await _handle_command(client, token, msg_chat_id, f"/{action}", scan_lock)
        return

    if ":" not in data:
        await tg_api(client, token, "answerCallbackQuery", {"callback_query_id": cb_id})
        return

    action, job_id = data.split(":", 1)
    if action == "noop":
        await tg_api(client, token, "answerCallbackQuery", {"callback_query_id": cb_id})
        return

    if action in ("applied", "skip"):
        new_status = "applied" if action == "applied" else "skipped"
        lead = update_lead_status(job_id, new_status)
        toast = "✅ Marked as Applied!" if new_status == "applied" else "❌ Skipped lead."
        await tg_api(
            client,
            token,
            "answerCallbackQuery",
            {"callback_query_id": cb_id, "text": toast},
        )
        if lead and msg_id:
            analysis = {
                "match_score": lead.get("match_score", 0),
                "contact_method": lead.get("contact_method", "direct_apply"),
                "extracted_email": lead.get("extracted_email"),
                "budget": lead.get("budget", "Not specified"),
                "darija_summary": lead.get("darija_summary", ""),
                "custom_pitch": lead.get("custom_pitch", ""),
            }
            new_text = format_lead_message(lead, analysis, status_label=new_status)
            new_kb = build_lead_keyboard(
                job_id=job_id,
                title=str(lead.get("title") or ""),
                listing_url=str(lead.get("url") or ""),
                apply_url=str(lead.get("apply_url") or ""),
                contact_method=str(lead.get("contact_method") or "direct_apply"),
                extracted_email=lead.get("extracted_email"),
                status=new_status,
            )
            await tg_api(
                client,
                token,
                "editMessageText",
                {
                    "chat_id": msg_chat_id,
                    "message_id": msg_id,
                    "text": new_text,
                    "parse_mode": "HTML",
                    "disable_web_page_preview": True,
                    "reply_markup": new_kb,
                },
            )


async def run_polling_bot() -> None:
    """Run interactive Telegram long-polling bot + periodic background scans."""
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    allowed_chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN must be set to run the Telegram bot.")

    init_db()
    scan_lock = asyncio.Lock()

    async def periodic_scanner() -> None:
        while True:
            await asyncio.sleep(BOT_SCAN_INTERVAL_MINUTES * 60)
            if not allowed_chat_id or scan_lock.locked():
                continue
            try:
                async with scan_lock:
                    summary = await run_scan_cycle(bounties_only=False, notify=True)
                print(f"[AUTO-SCAN] {summary}")
            except Exception as exc:
                print(f"[WARN] Periodic scan error: {exc}")

    async with httpx.AsyncClient(timeout=40.0) as client:
        await _register_bot_commands(client, token)
        print("[BOT] Telegram Command Center online (long-polling + auto-scan).")
        bg_task = asyncio.create_task(periodic_scanner())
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
                        await _handle_callback(
                            client,
                            token,
                            allowed_chat_id,
                            upd["callback_query"],
                            scan_lock,
                        )
                    elif "message" in upd:
                        msg = upd["message"]
                        chat_id = str((msg.get("chat") or {}).get("id") or "")
                        text = str(msg.get("text") or "").strip()
                        if not text.startswith("/"):
                            continue
                        if allowed_chat_id and chat_id != allowed_chat_id:
                            continue
                        await _handle_command(client, token, chat_id, text, scan_lock)
        finally:
            bg_task.cancel()


async def send_test_dashboard() -> bool:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID environment variables must be set."
        )
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
        await _register_bot_commands(client, token)
        msg_id = await send_telegram_message(
            client, token, chat_id, format_start_dashboard(), _dashboard_keyboard()
        )
        return msg_id is not None
