"""Centralized configuration and candidate profile for Zero-Paywall Direct-Contact Sniper."""

from __future__ import annotations

import os
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
SEEN_JOBS_PATH = DATA_DIR / "seen_jobs.json"
DB_PATH = DATA_DIR / "jobs.db"

MAX_SEEN_IDS = 3000
MAX_DESCRIPTION_CHARS = 3500
REQUEST_TIMEOUT = 15.0
REDIRECT_CHECK_TIMEOUT = 4.0

USER_AGENT = (
    "Mozilla/5.0 (compatible; DirectJobSniper/2.0; "
    "+https://github.com/meeedsahtoute/telegram-job-hunter)"
)
REDDIT_USER_AGENT = (
    "python:direct-job-sniper:v2.0 (by /u/meeedsahtoute; free-client-reader)"
)

PORTFOLIO_URL = os.getenv("PORTFOLIO_URL", "https://mohammeddev.vercel.app").strip() or "https://mohammeddev.vercel.app"
GITHUB_URL = "https://github.com/meeedsahtoute"


def _int_env(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


MIN_MATCH_SCORE = max(0, min(100, _int_env("MIN_MATCH_SCORE", 75)))
BOT_SCAN_INTERVAL_MINUTES = max(5, _int_env("BOT_SCAN_INTERVAL_MINUTES", 30))

# AI Evaluator settings (Gemini -> Groq -> GitHub Models -> strict local fallback)
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").strip() or "gemini-2.5-flash"
GEMINI_ENDPOINT_TEMPLATE = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
)

GROQ_MODEL = os.getenv("GROQ_MODEL", "llama-3.3-70b-versatile").strip() or "llama-3.3-70b-versatile"
GROQ_ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"

GITHUB_MODELS_ENDPOINT = "https://models.github.ai/inference/chat/completions"
GITHUB_MODELS_MODEL = os.getenv("GITHUB_MODELS_MODEL", "openai/gpt-4o-mini").strip() or "openai/gpt-4o-mini"

MAX_AI_EVALUATIONS = _int_env("MAX_AI_EVALUATIONS", 18)
AI_PACE_SECONDS = 1.0

CANDIDATE_PROFILE = {
    "name": "Mohammed Assahtout",
    "portfolio": PORTFOLIO_URL,
    "github": GITHUB_URL,
    "flagship_project": (
        "M-Assahtout-TV (cross-platform media & IPTV player engineered in Rust "
        "with GPUI/libmpv for Windows/Linux and Kotlin with Media3/ExoPlayer for Android TV)"
    ),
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
        "WebGL",
        "Automation",
        "Full-Stack",
    ],
    "target_work": [
        "Freelance web apps & bug fixes",
        "Next.js / React / TypeScript / Tailwind UI builds",
        "Laravel / PHP / MySQL backends & portals",
        "Python automation, bots & API integrations",
        "Rust / Kotlin / Android TV native & systems engineering",
        "Paid open-source GitHub bounties",
        "Worldwide remote junior & mid-level developer roles",
    ],
}
