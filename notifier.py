"""Telegram Bot API notifier for matched job alerts."""

from __future__ import annotations

import html
import os
import time
from typing import Any

import requests

from config import MIN_ALERT_SCORE, REQUEST_TIMEOUT

TELEGRAM_API_TEMPLATE = "https://api.telegram.org/bot{token}/sendMessage"
MAX_TELEGRAM_TEXT_LEN = 3950


def _score_badge(score: int) -> str:
    if score >= 9:
        return f"🔥 {score}/10 (TOP MATCH)"
    if score >= 7:
        return f"✅ {score}/10 (GOOD MATCH)"
    return f"ℹ️ {score}/10"


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 3)].rstrip() + "..."


def format_alert_message(job: dict[str, str], evaluation: dict[str, Any]) -> str:
    """Format an HTML-escaped Telegram alert message with one-tap copyable pitch."""
    score = int(evaluation.get("score", 0))
    badge = html.escape(_score_badge(score))
    source = html.escape(job.get("source") or "Unknown")
    title = html.escape(_truncate(job.get("title") or "Untitled", 200))
    budget = html.escape(_truncate(str(evaluation.get("budget") or "Not specified"), 120))
    darija = html.escape(_truncate(str(evaluation.get("darija_summary") or ""), 500))
    pitch = html.escape(_truncate(str(evaluation.get("pitch") or ""), 1200))
    raw_url = (job.get("url") or "").strip()
    safe_url = html.escape(raw_url, quote=True)

    link_line = (
        f'🔗 <a href="{safe_url}">Open Job Listing</a>'
        if raw_url
        else "🔗 No direct link provided"
    )

    parts = [
        f"<b>{badge}</b> | <code>{source}</code>",
        f"<b>{title}</b>",
        f"💰 <b>Budget:</b> {budget}",
        "",
        f"🇲🇦 <b>Darija:</b> {darija}" if darija else "",
        "",
        link_line,
        "",
        "📋 <b>Ready-to-send pitch (tap to copy):</b>",
        f"<pre>{pitch}</pre>",
    ]
    message = "\n".join(line for line in parts if line is not None)
    # Collapse triple newlines if Darija was empty
    while "\n\n\n" in message:
        message = message.replace("\n\n\n", "\n\n")

    if len(message) > MAX_TELEGRAM_TEXT_LEN:
        overflow = len(message) - MAX_TELEGRAM_TEXT_LEN + 20
        trimmed_pitch = html.escape(
            _truncate(str(evaluation.get("pitch") or ""), max(200, 1200 - overflow))
        )
        parts[-1] = f"<pre>{trimmed_pitch}</pre>"
        message = "\n".join(line for line in parts if line is not None)

    return message


def send_telegram_html(
    text: str,
    bot_token: str | None = None,
    chat_id: str | None = None,
) -> bool:
    """Send an HTML message via Telegram Bot API with 429 rate-limit handling."""
    token = (bot_token or os.getenv("TELEGRAM_BOT_TOKEN", "")).strip()
    target_chat = (chat_id or os.getenv("TELEGRAM_CHAT_ID", "")).strip()
    if not token or not target_chat:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID environment variables must be set."
        )

    url = TELEGRAM_API_TEMPLATE.format(token=token)
    payload = {
        "chat_id": target_chat,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }

    for attempt in range(2):
        resp = requests.post(url, json=payload, timeout=REQUEST_TIMEOUT)
        if resp.status_code == 429 and attempt == 0:
            retry_after = 5
            try:
                retry_after = int(
                    resp.json().get("parameters", {}).get("retry_after", 5)
                )
            except Exception:
                pass
            wait_seconds = max(1, min(retry_after, 30)) + 1
            print(f"[WARN] Telegram rate limit hit; sleeping {wait_seconds}s...")
            time.sleep(wait_seconds)
            continue

        if not resp.ok:
            print(f"[ERROR] Telegram API error {resp.status_code}: {resp.text[:300]}")
            return False
        return True

    return False


def send_test_message() -> bool:
    """Send a quick diagnostic ping to verify Telegram bot credentials."""
    msg = (
        "🤖 <b>Job Hunter Agent — Test Alert</b>\n"
        "✅ Telegram bot connection and HTML formatting are working properly."
    )
    return send_telegram_html(msg)


def notify_matches(evaluated_items: list[dict[str, Any]]) -> int:
    """Send Telegram alerts for all evaluated matches with score >= MIN_ALERT_SCORE."""
    sent_count = 0
    for item in evaluated_items:
        job = item["job"]
        evaluation = item["evaluation"]
        score = int(evaluation.get("score", 0))
        is_match = bool(evaluation.get("is_match", False))
        if not is_match or score < MIN_ALERT_SCORE:
            continue

        message = format_alert_message(job, evaluation)
        if send_telegram_html(message):
            sent_count += 1
            time.sleep(0.75)
    return sent_count
