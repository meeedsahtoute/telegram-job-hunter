"""Shared job listing schema and normalization helpers."""

from __future__ import annotations

import hashlib
import html
import re
from dataclasses import asdict, dataclass, field
from typing import Any

from config import MAX_DESCRIPTION_CHARS

HTML_TAG_RE = re.compile(r"<[^>]+>")
WHITESPACE_RE = re.compile(r"\s+")

STANDARD_EMAIL_RE = re.compile(
    r"\b[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,24}\b"
)
OBFUSCATED_EMAIL_RE = re.compile(
    r"\b([a-zA-Z0-9._%+\-]+)\s*(?:\[at\]|\(at\))\s*"
    r"([a-zA-Z0-9.\-]+)\s*(?:\[dot\]|\(dot\)|\.)\s*([a-zA-Z]{2,24})\b",
    re.IGNORECASE,
)

IGNORED_EMAIL_DOMAINS = frozenset(
    {
        "example.com",
        "example.org",
        "domain.com",
        "email.com",
        "sentry.io",
        "noreply.github.com",
        "users.noreply.github.com",
        "wixpress.com",
    }
)

NON_EMAIL_TLDS = frozenset(
    {
        "use",
        "you",
        "our",
        "can",
        "will",
        "now",
        "all",
        "new",
        "get",
        "set",
        "run",
        "try",
        "png",
        "jpg",
        "jpeg",
        "gif",
        "svg",
        "webp",
        "js",
        "ts",
        "tsx",
        "jsx",
        "py",
        "php",
        "css",
        "html",
        "json",
        "yaml",
        "yml",
        "md",
    }
)

MONEY_RE = re.compile(
    r"(?:[\$€£]\s?\d[\d,]*(?:\.\d+)?\s*[kK]?(?:\s*[-–to]+\s*[\$€£]?\s?\d[\d,]*(?:\.\d+)?\s*[kK]?)?"
    r"(?:\s*/\s*(?:hr|hour|h|mo|month|year|yr))?)",
    re.IGNORECASE,
)


@dataclass
class JobListing:
    id: str
    title: str
    source: str
    url: str
    apply_url: str
    description: str
    published: str = ""
    author: str = ""
    contact_method: str = "direct_apply"  # email | reddit_dm | github_issue | direct_apply
    extracted_email: str | None = None
    budget: str = "Not specified"
    tags: list[str] = field(default_factory=list)
    location: str = ""
    applicant_count: int | None = None
    low_competition: bool = False
    posted_ago: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def clean_text(raw: str | None, max_chars: int = MAX_DESCRIPTION_CHARS) -> str:
    """Strip HTML tags, decode entities, collapse whitespace, and cap length."""
    if not raw:
        return ""
    text = html.unescape(raw)
    text = re.sub(r"<(br|p|div|li|tr|h[1-6])\b[^>]*>", "\n", text, flags=re.IGNORECASE)
    text = HTML_TAG_RE.sub(" ", text)
    text = html.unescape(text)
    lines = [WHITESPACE_RE.sub(" ", line).strip() for line in text.splitlines()]
    cleaned = "\n".join(line for line in lines if line)
    if len(cleaned) > max_chars:
        return cleaned[: max_chars - 3].rstrip() + "..."
    return cleaned


def make_stable_id(prefix: str, raw_id: str) -> str:
    """Create a deterministic compact ID safe for SQLite keys & Telegram callback_data."""
    digest = hashlib.sha256(f"{prefix}:{raw_id.strip()}".encode("utf-8")).hexdigest()[:16]
    return f"{prefix}_{digest}"


def extract_email(text: str | None) -> str | None:
    """Extract the first valid direct-contact email (including [at]/[dot] obfuscated)."""
    if not text:
        return None

    for match in STANDARD_EMAIL_RE.finditer(text):
        email = match.group(0).strip().rstrip(".,;:")
        domain = email.split("@", 1)[-1].lower()
        tld = domain.rsplit(".", 1)[-1]
        if domain not in IGNORED_EMAIL_DOMAINS and tld not in NON_EMAIL_TLDS:
            return email

    for match in OBFUSCATED_EMAIL_RE.finditer(text):
        local, host, tld = match.groups()
        email = f"{local}@{host}.{tld}".strip().lower()
        domain = f"{host}.{tld}".lower()
        if domain not in IGNORED_EMAIL_DOMAINS and tld.lower() not in NON_EMAIL_TLDS:
            return email

    return None


def extract_budget(text: str | None) -> str:
    """Extract an explicit dollar/euro/pound budget or rate if mentioned."""
    if not text:
        return "Not specified"
    match = MONEY_RE.search(text)
    if match:
        return match.group(0).strip()[:64]
    return "Not specified"
