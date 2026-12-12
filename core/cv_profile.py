"""Master CV loader, schema normalizer, and sample template generator."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

from config import MASTER_CV_PATH, OWNER_PROFILE

SAMPLE_MASTER_CV: dict[str, Any] = {
    "profile": {
        "full_name": OWNER_PROFILE["full_name"],
        "headline": "Full-Stack Web & Automation Engineer",
        "location": OWNER_PROFILE["location"],
        "email": OWNER_PROFILE["email"],
        "phone": "",
        "portfolio_url": OWNER_PROFILE["portfolio_url"],
        "github_url": OWNER_PROFILE["github_url"],
        "linkedin_url": OWNER_PROFILE["linkedin_url"],
    },
    "summary": (
        "Full-stack web and automation engineer delivering production Next.js, TypeScript, "
        "Laravel/PHP, and async Python systems with focus on reliability and clean APIs."
    ),
    "skills": {
        "languages": ["TypeScript", "JavaScript", "Python", "PHP", "Rust", "Kotlin", "SQL"],
        "frameworks": ["Next.js", "React", "Laravel", "Tailwind CSS", "Framer Motion"],
        "tools_and_infra": ["MySQL", "SQLite", "asyncio", "httpx", "Playwright", "REST APIs", "GitHub Actions", "Docker", "Git"],
    },
    "experience": [
        {
            "title": "Full-Stack Web Developer Intern",
            "company": "Joepify",
            "location": "Rotterdam (Remote)",
            "start_date": "Mar 2026",
            "end_date": "Sep 2026",
            "bullets": [
                "Built and maintained full-stack web features using Next.js, TypeScript, Laravel, PHP, and MySQL in an agile remote team.",
                "Developed clean REST API endpoints, optimized database queries, and shipped responsive UI components.",
                "Collaborated asynchronously via Git workflows, code reviews, and iterative production releases.",
            ],
        }
    ],
    "projects": [
        {
            "name": "Telegram Job Hunter - Autonomous Job Intelligence Engine",
            "tech": ["Python", "asyncio", "httpx", "BeautifulSoup4", "SQLite", "Playwright", "Telegram Bot API", "GitHub Actions"],
            "url": "https://github.com/meeedsahtoute/telegram-job-hunter",
            "bullets": [
                "Built an async multi-source aggregator sweeping Greenhouse, Lever, Ashby, LinkedIn Guest, HN, Reddit, and remote feeds.",
                "Engineered AI match scoring, paywall redirect X-Ray, deduplication, 1-click tailored ATS PDF generation, and SQLite CRM.",
            ],
        },
        {
            "name": "M-Assahtout-TV - Cross-Platform Media & IPTV Player",
            "tech": ["Rust", "GPUI", "libmpv", "Kotlin", "Media3", "ExoPlayer", "Android TV", "GitHub Actions"],
            "url": "https://github.com/meeedsahtoute",
            "bullets": [
                "Engineered native hardware-accelerated playback across Windows/Linux (Rust/libmpv) and Android TV (Kotlin/Media3).",
                "Implemented channel/stream management, TV remote navigation handling, and automated multi-platform CI/CD releases.",
            ],
        },
        {
            "name": "Interactive Developer Portfolio & Studio Showcase",
            "tech": ["Next.js", "React", "TypeScript", "Tailwind CSS", "Framer Motion", "WebGL", "Vercel"],
            "url": "https://mohammed-ast-dev.vercel.app",
            "bullets": [
                "Designed and deployed a responsive dark-mode portfolio with 60fps WebGL visuals and pointer-reactive UI surfaces.",
                "Structured modular TypeScript components with zero-error static App Router builds and automated Vercel deployment.",
            ],
        },
    ],
    "education": [
        {
            "degree": "Full-Stack Software Development",
            "institution": "Self-Directed & Applied Engineering",
            "location": "Morocco",
            "start_date": "2023",
            "end_date": "2026",
        }
    ],
    "languages": ["English (Fluent)", "French (Proficient)", "Arabic (Native)"],
    "availability": "Immediate remote availability (Worldwide / EMEA)",
}


def ensure_master_cv_template(path: Path = MASTER_CV_PATH) -> Path:
    """Create a clean sample master_cv.json template if one does not exist."""
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(SAMPLE_MASTER_CV, indent=2) + "\n", encoding="utf-8")
    return path


def load_master_cv(
    path: Path = MASTER_CV_PATH,
    user_profile: dict[str, Any] | None = None,
    create_if_missing: bool = True,
) -> dict[str, Any]:
    """Load master_cv.json (generating a sample template if missing) and merge user overrides."""
    if create_if_missing and not path.exists():
        ensure_master_cv_template(path)

    data: dict[str, Any] = copy.deepcopy(SAMPLE_MASTER_CV)
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                for key in ("profile", "summary", "skills", "experience", "projects", "education", "languages", "availability"):
                    if key in loaded and loaded[key] is not None:
                        if key == "profile" and isinstance(loaded[key], dict):
                            data["profile"].update(
                                {k: v for k, v in loaded[key].items() if v is not None}
                            )
                        else:
                            data[key] = loaded[key]
        except (OSError, json.JSONDecodeError):
            pass

    if user_profile:
        prof = data.setdefault("profile", {})
        for k in ("full_name", "location", "email", "phone", "portfolio_url", "github_url", "linkedin_url"):
            val = str(user_profile.get(k) or "").strip()
            if val:
                prof[k] = val

    return data


def flatten_cv_skills(cv: dict[str, Any]) -> list[str]:
    """Return deduplicated list of all canonical skills present in master_cv.json."""
    seen_lower: set[str] = set()
    ordered: list[str] = []

    def _add(item: Any) -> None:
        text = str(item or "").strip()
        if not text:
            return
        low = text.lower()
        if low not in seen_lower:
            seen_lower.add(low)
            ordered.append(text)

    skills = cv.get("skills")
    if isinstance(skills, dict):
        for group_vals in skills.values():
            if isinstance(group_vals, list):
                for s in group_vals:
                    _add(s)
    elif isinstance(skills, list):
        for s in skills:
            _add(s)

    for proj in cv.get("projects") or []:
        if isinstance(proj, dict):
            tech = proj.get("tech")
            if isinstance(tech, list):
                for t in tech:
                    _add(t)
            elif isinstance(tech, str):
                for t in tech.split(","):
                    _add(t)

    return ordered
