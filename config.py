"""Centralized configuration for Zero-API-Key Direct-Contact Job Sniper."""

from __future__ import annotations

import os
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

VERSION = "5.0.0"
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
SEEN_JOBS_PATH = DATA_DIR / "seen_jobs.json"
DB_PATH = DATA_DIR / "jobs.db"


def _resolve_repo_path(env_name: str, default_name: str) -> Path:
    raw = os.getenv(env_name, "").strip()
    if not raw:
        return BASE_DIR / default_name
    p = Path(raw)
    return p if p.is_absolute() else BASE_DIR / p


MASTER_CV_PATH = _resolve_repo_path("MASTER_CV_PATH", "master_cv.json")
COMPANIES_WATCHLIST_PATH = _resolve_repo_path(
    "COMPANIES_WATCHLIST_PATH", "companies_watchlist.json"
)
APPLY_ANSWERS_PATH = _resolve_repo_path("APPLY_ANSWERS_PATH", "apply_answers.json")
COMMON_QA_PATH = _resolve_repo_path("COMMON_QA_PATH", "common_qa.md")

MAX_SEEN_IDS = 4000
MAX_DESCRIPTION_CHARS = 3500
REQUEST_TIMEOUT = 15.0
REDIRECT_CHECK_TIMEOUT = 4.0
FOLLOWUP_DAYS = 5

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/132.0.0.0 Safari/537.36"
)
ROTATING_USER_AGENTS: tuple[str, ...] = (
    USER_AGENT,
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0",
)
REDDIT_USER_AGENT = (
    "windows:direct-job-sniper:v3.0 (by /u/meeedsahtoute; open-feed-reader)"
)

PORTFOLIO_URL = (
    os.getenv("PORTFOLIO_URL", "https://mohammed-ast-dev.vercel.app").strip()
    or "https://mohammed-ast-dev.vercel.app"
)
GITHUB_URL = "https://github.com/meeedsahtoute"
ATS_TIMEOUT = 6.0


def _csv_env(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    parsed = tuple(item.strip() for item in raw.split(",") if item.strip())
    return parsed or default


ATS_GREENHOUSE_SLUGS: tuple[str, ...] = _csv_env(
    "ATS_GREENHOUSE_COMPANIES",
    (
        "vercel",
        "cloudflare",
        "gitlab",
        "canonical",
        "planetscale",
        "tailscale",
        "grafanalabs",
        "datadog",
        "figma",
        "airtable",
        "netlify",
        "mongodb",
        "cockroachlabs",
        "fastly",
        "brex",
        "discord",
        "reddit",
        "coinbase",
        "twilio",
        "scaleai",
    ),
)

ATS_LEVER_SLUGS: tuple[str, ...] = _csv_env(
    "ATS_LEVER_COMPANIES",
    (
        "neon",
        "outreach",
        "spotify",
        "binance",
        "veeva",
        "palantir",
    ),
)

ATS_ASHBY_SLUGS: tuple[str, ...] = _csv_env(
    "ATS_ASHBY_COMPANIES",
    (
        "linear",
        "replit",
        "posthog",
        "modal",
        "vanta",
        "supabase",
        "elevenlabs",
        "perplexity",
        "resend",
        "clerk",
        "mintlify",
        "ashby",
        "cohere",
        "deepgram",
    ),
)

OWNER_PROFILE = {
    "full_name": "Mohammed Assahtout",
    "location": "Nador, Morocco (Remote / Worldwide)",
    "email": "meeedsahtoute@gmail.com",
    "portfolio_url": "https://mohammed-ast-dev.vercel.app",
    "github_url": "https://github.com/meeedsahtoute",
    "linkedin_url": "https://linkedin.com/in/mohammedassahtout",
}


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


MIN_MATCH_SCORE = max(0, min(100, _int_env("MIN_MATCH_SCORE", 70)))
BOT_SCAN_INTERVAL_MINUTES = max(5, _int_env("BOT_SCAN_INTERVAL_MINUTES", 30))

# First-Hour Sniper & AI Scorer settings
LINKEDIN_TIME_WINDOW = os.getenv("LINKEDIN_TIME_WINDOW", "r3600").strip() or "r3600"
LINKEDIN_KEYWORDS: tuple[str, ...] = _csv_env(
    "LINKEDIN_KEYWORDS",
    (
        "Next.js Developer",
        "Laravel PHP Developer",
        "Python Automation Engineer",
        "Full Stack TypeScript",
    ),
)

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
LLM_PROVIDER = os.getenv("LLM_PROVIDER", "gemini").strip().lower() or "gemini"
AI_SCORING_ENABLED = os.getenv("AI_SCORING_ENABLED", "true").strip().lower() in (
    "1",
    "true",
    "yes",
    "on",
)
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY", "").strip()
OPENAI_BASE_URL = (
    os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").strip().rstrip("/")
    or "https://api.openai.com/v1"
)
OPENAI_MODEL = os.getenv("OPENAI_MODEL", "gpt-4o-mini").strip() or "gpt-4o-mini"

# v5.0.0 Semi-Auto ATS Form Filler, Voice Mock Interviewer & Gmail IMAP Tracker
AUTO_APPLY_TIMEOUT_SECONDS = max(60, _int_env("AUTO_APPLY_TIMEOUT_SECONDS", 300))
VOICE_INTERVIEW_VOICE = (
    os.getenv("VOICE_INTERVIEW_VOICE", "en-US-AndrewNeural").strip()
    or "en-US-AndrewNeural"
)
GMAIL_EMAIL = os.getenv("GMAIL_EMAIL", "").strip()
GMAIL_APP_PASSWORD = os.getenv("GMAIL_APP_PASSWORD", "").strip()
GMAIL_SYNC_INTERVAL_MINUTES = max(5, _int_env("GMAIL_SYNC_INTERVAL_MINUTES", 15))

# Selectable skill tracks for multi-user /start onboarding
SKILL_OPTIONS: list[tuple[str, str]] = [
    ("nextjs_react", "Next.js / React"),
    ("laravel_php", "Laravel / PHP"),
    ("python", "Python"),
    ("typescript_js", "TypeScript / JS"),
    ("rust_kotlin", "Rust / Kotlin"),
    ("mobile_flutter", "Mobile / Flutter"),
    ("data_ai", "Data / AI"),
    ("ui_ux", "UI/UX Design"),
]

DEFAULT_USER_SKILLS: list[str] = [
    "nextjs_react",
    "laravel_php",
    "python",
    "typescript_js",
    "rust_kotlin",
]

MODE_OPTIONS: list[tuple[str, str]] = [
    ("all", "⚡ All Free Leads"),
    ("direct", "💬 Direct Email/DM Only"),
    ("bounties", "💰 Paid Bounties"),
]

CANDIDATE_PROFILE = {
    "name": "Mohammed Assahtout",
    "portfolio": PORTFOLIO_URL,
    "github": GITHUB_URL,
    "core_stack": [
        "Next.js",
        "React",
        "TypeScript",
        "JavaScript",
        "Laravel",
        "PHP",
        "MySQL",
        "Python",
        "Tailwind CSS",
        "Rust",
        "Kotlin",
        "Android TV",
        "Automation",
        "Full-Stack",
    ],
}
