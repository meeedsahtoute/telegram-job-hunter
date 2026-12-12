"""Privacy-First Zero-Touch Gmail IMAP Auto-Tracker (Read-Only)."""

from __future__ import annotations

import asyncio
import email
import imaplib
import re
from email.header import decode_header
from email.utils import parseaddr
from pathlib import Path
from typing import Any

from config import DB_PATH, GMAIL_APP_PASSWORD, GMAIL_EMAIL
from core.db import (
    get_applied_leads_for_sync,
    mark_stale_applied_as_ghosted,
    update_lead_crm_outcome,
)
from core.intelligence import normalize_company

INTERVIEW_RE = re.compile(
    r"\b("
    r"schedule\s+(?:a\s+)?(?:call|chat|interview|screen)|"
    r"invite\s+you\s+(?:to|for)\s+(?:an?\s+)?(?:interview|screen|chat)|"
    r"next\s+(?:step|stage|round)|technical\s+(?:interview|screen|assessment)|"
    r"calendly\.com|meet\s+with\s+(?:our|the)\s+team|interview\s+availability|"
    r"coding\s+challenge|take[\s-]home"
    r")\b",
    re.IGNORECASE,
)

REJECTION_RE = re.compile(
    r"\b("
    r"unfortunately|regret\s+to\s+inform|not\s+(?:be\s+)?moving\s+forward|"
    r"decided\s+(?:not\s+to\s+proceed|to\s+move\s+forward\s+with\s+other)|"
    r"other\s+candidates|position\s+(?:has\s+been|was)\s+filled|"
    r"we\s+will\s+not\s+be\s+able\s+to\s+offer|thank\s+you\s+for\s+your\s+interest.*however"
    r")\b",
    re.IGNORECASE,
)

RECEIPT_IGNORE_RE = re.compile(
    r"\b(we\s+received\s+your\s+application|thank\s+you\s+for\s+applying|application\s+confirmation)\b",
    re.IGNORECASE,
)

SCAM_RE = re.compile(
    r"\b("
    r"pay\s+(?:a\s+)?(?:fee|deposit|training\s+fee)|registration\s+fee|"
    r"wire\s+transfer|western\s+union|crypto\s+wallet|usdt|gift\s+card|"
    r"send\s+money|purchase\s+(?:equipment|laptop)\s+from\s+our\s+vendor|"
    r"telegram\s+hr\s+onboarding.*fee"
    r")\b",
    re.IGNORECASE,
)

FREE_SENDER_DOMAINS = frozenset({"gmail.com", "yahoo.com", "hotmail.com", "outlook.com", "aol.com"})


def _decode_mime_header(raw_val: str | None) -> str:
    if not raw_val:
        return ""
    parts = decode_header(raw_val)
    decoded: list[str] = []
    for chunk, charset in parts:
        if isinstance(chunk, bytes):
            decoded.append(chunk.decode(charset or "utf-8", errors="replace"))
        else:
            decoded.append(str(chunk))
    return " ".join(decoded).strip()


def _extract_snippet_from_message(msg: email.message.Message) -> str:
    """Extract only a short plain-text snippet in memory (never stored on disk)."""
    chunks: list[str] = []
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain" and "attachment" not in str(part.get("Content-Disposition") or "").lower():
                payload = part.get_payload(decode=True)
                if isinstance(payload, bytes):
                    charset = part.get_content_charset() or "utf-8"
                    chunks.append(payload.decode(charset, errors="replace"))
                    if sum(len(c) for c in chunks) >= 1200:
                        break
    else:
        payload = msg.get_payload(decode=True)
        if isinstance(payload, bytes):
            charset = msg.get_content_charset() or "utf-8"
            chunks.append(payload.decode(charset, errors="replace"))
    raw = " ".join(chunks)
    return re.sub(r"\s+", " ", raw).strip()[:1200]


def classify_email_reply(
    *,
    subject: str,
    sender: str,
    snippet: str,
    matched_company: str = "",
) -> str:
    """
    Classify an incoming email into 'scam', 'interview', 'rejected', or 'ignore'.
    """
    combined = f"{subject}\n{snippet}"
    _, addr = parseaddr(sender)
    sender_domain = addr.split("@", 1)[-1].lower().strip() if "@" in addr else ""

    if SCAM_RE.search(combined):
        return "scam"
    if (
        matched_company
        and sender_domain in FREE_SENDER_DOMAINS
        and re.search(r"\b(immediate\s+hire|check\s+deposit|equipment\s+stipend|whatsapp\s+interview)\b", combined, re.I)
    ):
        return "scam"

    if REJECTION_RE.search(combined):
        return "rejected"
    if INTERVIEW_RE.search(combined):
        return "interview"
    if RECEIPT_IGNORE_RE.search(combined):
        return "ignore"
    return "ignore"


def match_email_to_applied_lead(
    subject: str,
    sender: str,
    snippet: str,
    applied_leads: list[dict[str, Any]],
) -> dict[str, Any] | None:
    """Match an email header/snippet to one of the user's applied leads."""
    haystack = f"{subject} {sender} {snippet}".lower()
    _, addr = parseaddr(sender)
    sender_dom = addr.split("@", 1)[-1].lower().strip() if "@" in addr else ""
    sender_org = sender_dom.split(".", 1)[0] if sender_dom else ""

    for lead in applied_leads:
        comp = str(lead.get("company") or "").strip()
        if not comp and " - " in str(lead.get("title") or ""):
            comp = str(lead["title"]).rsplit(" - ", 1)[-1].strip()
        norm = normalize_company(comp)
        if not norm or len(norm) < 2:
            continue
        compact = norm.replace(" ", "")
        if norm in haystack or compact in haystack or (sender_org and compact == sender_org):
            return lead
    return None


def _fetch_recent_unread_headers_sync(
    gmail_email: str,
    gmail_app_password: str,
    max_messages: int = 35,
) -> list[dict[str, str]]:
    """Read-only Gmail IMAP fetch returning only metadata + in-memory snippet."""
    items: list[dict[str, str]] = []
    mail = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=15)
    try:
        mail.login(gmail_email, gmail_app_password)
        status, _ = mail.select("INBOX", readonly=True)
        if status != "OK":
            return items
        status, data = mail.search(None, "UNSEEN")
        if status != "OK" or not data or not data[0]:
            return items
        msg_ids = data[0].split()[-max_messages:]
        for mid in reversed(msg_ids):
            st, msg_data = mail.fetch(mid, "(BODY.PEEK[])")
            if st != "OK" or not msg_data:
                continue
            raw_bytes = None
            for part in msg_data:
                if isinstance(part, tuple) and len(part) >= 2 and isinstance(part[1], (bytes, bytearray)):
                    raw_bytes = bytes(part[1])
                    break
            if not raw_bytes:
                continue
            parsed = email.message_from_bytes(raw_bytes)
            items.append(
                {
                    "subject": _decode_mime_header(parsed.get("Subject")),
                    "sender": _decode_mime_header(parsed.get("From")),
                    "snippet": _extract_snippet_from_message(parsed),
                }
            )
    finally:
        try:
            mail.logout()
        except Exception:
            pass
    return items


async def sync_gmail_and_ghosts(
    *,
    chat_id: str | None = None,
    gmail_email: str | None = None,
    gmail_app_password: str | None = None,
    db_path: Path = DB_PATH,
    imap_fetcher: Any = None,
) -> dict[str, Any]:
    """
    Poll Gmail IMAP (if configured) to update applied lead statuses, and mark 30d silent leads as Ghosted.
    """
    ghosted = mark_stale_applied_as_ghosted(chat_id=chat_id, days=30, db_path=db_path)

    user_email = (gmail_email if gmail_email is not None else GMAIL_EMAIL).strip()
    app_pw = (gmail_app_password if gmail_app_password is not None else GMAIL_APP_PASSWORD).strip()
    if not user_email or not app_pw:
        return {
            "enabled": False,
            "checked_emails": 0,
            "interviews": [],
            "rejected": [],
            "scams": [],
            "ghosted": ghosted,
        }

    applied_leads = get_applied_leads_for_sync(chat_id=chat_id, db_path=db_path)
    if not applied_leads:
        return {
            "enabled": True,
            "checked_emails": 0,
            "interviews": [],
            "rejected": [],
            "scams": [],
            "ghosted": ghosted,
        }

    fetcher = imap_fetcher or _fetch_recent_unread_headers_sync
    try:
        messages = await asyncio.to_thread(fetcher, user_email, app_pw)
    except Exception as exc:
        return {
            "enabled": True,
            "error": str(exc),
            "checked_emails": 0,
            "interviews": [],
            "rejected": [],
            "scams": [],
            "ghosted": ghosted,
        }

    interviews: list[dict[str, Any]] = []
    rejected: list[dict[str, Any]] = []
    scams: list[dict[str, Any]] = []

    for msg in messages:
        subj = str(msg.get("subject") or "")
        sender = str(msg.get("sender") or "")
        snippet = str(msg.get("snippet") or "")
        lead = match_email_to_applied_lead(subj, sender, snippet, applied_leads)
        if not lead:
            continue

        label = classify_email_reply(
            subject=subj,
            sender=sender,
            snippet=snippet,
            matched_company=str(lead.get("company") or ""),
        )
        if label == "ignore":
            continue

        lead_cid = str(lead["chat_id"])
        lead_hash = str(lead["job_hash"])
        if label == "interview":
            update_lead_crm_outcome(lead_cid, lead_hash, "interview", note=subj, db_path=db_path)
            interviews.append({**lead, "email_subject": subj, "email_sender": sender})
        elif label == "rejected":
            update_lead_crm_outcome(lead_cid, lead_hash, "rejected", note=subj, db_path=db_path)
            rejected.append({**lead, "email_subject": subj, "email_sender": sender})
        elif label == "scam":
            update_lead_crm_outcome(lead_cid, lead_hash, "scam_flagged", note=subj, db_path=db_path)
            scams.append({**lead, "email_subject": subj, "email_sender": sender})

    return {
        "enabled": True,
        "checked_emails": len(messages),
        "interviews": interviews,
        "rejected": rejected,
        "scams": scams,
        "ghosted": ghosted,
    }
