"""Configuration and candidate profile for the Telegram AI Job Hunter Agent."""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
SEEN_JOBS_PATH = DATA_DIR / "seen_jobs.json"

MAX_SEEN_IDS = 1500
MAX_DESCRIPTION_CHARS = 1500
REQUEST_TIMEOUT = 20
USER_AGENT = (
    "JobHunterAgent/1.0 (+https://github.com/meeedsahtoute; "
    "freelance-dev-feed-reader)"
)

GITHUB_MODELS_ENDPOINT = "https://models.github.ai/inference/chat/completions"
GITHUB_MODELS_MODEL = "openai/gpt-4o-mini"
MAX_AI_EVALUATIONS = 12
AI_PACE_SECONDS = 2.0
MIN_ALERT_SCORE = 7

CANDIDATE_PROFILE = {
    "name": "Mohammed Assahtout",
    "portfolio": "https://mohammed-ast-dev.vercel.app",
    "github": "https://github.com/meeedsahtoute",
    "flagship_project": (
        "M-Assahtout-TV (cross-platform Rust/GPUI desktop + Android TV streaming app)"
    ),
    "core_stack": [
        "Next.js",
        "React",
        "TypeScript",
        "JavaScript",
        "Tailwind CSS",
        "HTML/CSS",
        "Laravel",
        "PHP",
        "MySQL",
        "Prisma",
        "Python",
        "Git/GitHub",
        "Rust",
    ],
    "target_work": [
        "Quick bug fixes ($40-$500+)",
        "Landing pages",
        "Responsive CSS/UI fixes",
        "API integrations",
        "Python automation/scraping scripts",
        "Full-stack web apps",
        "Remote freelance and junior developer roles",
    ],
}
