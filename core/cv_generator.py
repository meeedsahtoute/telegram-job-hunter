"""Pure-Python 1-page ATS-friendly tailored PDF CV generator using fpdf2."""

from __future__ import annotations

import re
from typing import Any

from fpdf import FPDF
from fpdf.enums import XPos, YPos

from config import OWNER_PROFILE

SKILL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Next.js", re.compile(r"\bnext\.?js\b", re.IGNORECASE)),
    ("React", re.compile(r"\breact(?:\.?js)?\b", re.IGNORECASE)),
    ("TypeScript", re.compile(r"\btypescript\b", re.IGNORECASE)),
    ("JavaScript", re.compile(r"\bjavascript\b", re.IGNORECASE)),
    ("Laravel", re.compile(r"\blaravel\b", re.IGNORECASE)),
    ("PHP", re.compile(r"\bphp\b", re.IGNORECASE)),
    ("MySQL", re.compile(r"\b(?:mysql|mariadb|sql)\b", re.IGNORECASE)),
    ("Python", re.compile(r"\bpython\b", re.IGNORECASE)),
    ("Tailwind CSS", re.compile(r"\btailwind(?:\s*css)?\b", re.IGNORECASE)),
    ("Rust", re.compile(r"\brust\b", re.IGNORECASE)),
    ("Kotlin", re.compile(r"\bkotlin\b", re.IGNORECASE)),
    ("Android TV", re.compile(r"\b(?:android\s*tv|android|exoplayer|media3)\b", re.IGNORECASE)),
    ("Web Scraping / Automation", re.compile(r"\b(?:scrap(?:e|er|ing)|automation|bot|beautifulsoup|httpx|asyncio)\b", re.IGNORECASE)),
    ("SQLite", re.compile(r"\bsqlite\b", re.IGNORECASE)),
    ("REST APIs", re.compile(r"\b(?:rest\s*api|api|graphql|webhook)\b", re.IGNORECASE)),
    ("GitHub Actions / CI/CD", re.compile(r"\b(?:github\s+actions|ci/cd|docker|git)\b", re.IGNORECASE)),
]

PYTHON_FOCUS_RE = re.compile(
    r"\b(python|scrap(?:e|er|ing)|bot|automation|fastapi|django|flask|crawler|pipeline)\b",
    re.IGNORECASE,
)
NATIVE_FOCUS_RE = re.compile(
    r"\b(rust|kotlin|android(?:\s*tv)?|native|desktop|systems|gpui|libmpv|media3|exoplayer|c\+\+)\b",
    re.IGNORECASE,
)
WEB_FOCUS_RE = re.compile(
    r"\b(next\.?js|react|typescript|javascript|laravel|php|mysql|full[\s-]?stack|fullstack|frontend|web)\b",
    re.IGNORECASE,
)


def _ascii_safe(text: str) -> str:
    """Normalize punctuation and strip non-Latin-1 chars so Helvetica never fails."""
    replacements = {
        "—": "-",
        "–": "-",
        "•": "-",
        "·": "|",
        "→": "->",
        "’": "'",
        "‘": "'",
        "“": '"',
        "”": '"',
        "\u00a0": " ",
    }
    out = text or ""
    for src, dst in replacements.items():
        out = out.replace(src, dst)
    return out.encode("latin-1", "ignore").decode("latin-1")


def _extract_job_blob(job: dict[str, Any]) -> str:
    tags = job.get("tags") or job.get("raw_tags") or []
    if isinstance(tags, list):
        tags_str = " ".join(str(t) for t in tags)
    else:
        tags_str = str(tags)
    return f"{job.get('title', '')}\n{tags_str}\n{job.get('description', '')}"


def inspect_cv_adaptation(
    job: dict[str, Any], user_profile: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Compute tailored track, headline, ordered skills, and ordered projects/experience."""
    blob = _extract_job_blob(job)
    matched_skills = [label for label, pat in SKILL_PATTERNS if pat.search(blob)]
    all_labels = [label for label, _ in SKILL_PATTERNS]
    ordered_skills = matched_skills + [s for s in all_labels if s not in matched_skills]

    python_hits = len(PYTHON_FOCUS_RE.findall(blob))
    native_hits = len(NATIVE_FOCUS_RE.findall(blob))
    web_hits = len(WEB_FOCUS_RE.findall(blob))

    if native_hits > python_hits and native_hits >= web_hits and native_hits > 0:
        track = "native"
        headline = "Cross-Platform Systems Developer (Rust / Kotlin / Android TV)"
        summary = (
            "Systems and native application developer building high-performance desktop and TV software "
            "in Rust (GPUI, libmpv) and Kotlin (Media3/ExoPlayer), backed by strong TypeScript and Python tooling."
        )
    elif python_hits >= web_hits and python_hits > 0:
        track = "python"
        headline = "Python Automation & Backend Engineer"
        summary = (
            "Backend and automation engineer specializing in async Python pipelines, resilient web scraping, "
            "REST API integration, SQLite persistence, and zero-dependency workflow automation."
        )
    else:
        track = "web"
        headline = "Full-Stack Web Developer (Next.js / TypeScript / Laravel)"
        summary = (
            "Full-stack web developer delivering responsive production interfaces in Next.js, React, and TypeScript "
            "alongside scalable PHP/Laravel and MySQL backends for remote product teams."
        )

    projects = {
        "hunter": {
            "name": "Telegram Job Hunter - Autonomous Job Intelligence Engine",
            "tech": "Python, asyncio, httpx, BeautifulSoup4, SQLite, Telegram Bot API, GitHub Actions",
            "bullets": [
                "Built an async multi-source aggregator sweeping ATS JSON APIs (Greenhouse, Lever, Ashby), HN, Reddit, and remote feeds.",
                "Engineered a local weighted scoring engine, paywall redirect X-Ray, 1-click PDF resume generator, and SQLite CRM.",
            ],
        },
        "tv": {
            "name": "M-Assahtout-TV - Cross-Platform Media & IPTV Player",
            "tech": "Rust (GPUI, libmpv), Kotlin (Media3 / ExoPlayer), Android TV, GitHub Actions CI/CD",
            "bullets": [
                "Engineered native hardware-accelerated playback across Windows/Linux (Rust/libmpv) and Android TV (Kotlin/Media3).",
                "Implemented smooth channel/stream management, TV remote navigation handling, and automated multi-platform releases.",
            ],
        },
        "portfolio": {
            "name": "Interactive Developer Portfolio & Studio Showcase",
            "tech": "Next.js 16, React 19, TypeScript, Tailwind CSS, Framer Motion, WebGL",
            "bullets": [
                "Designed and deployed a responsive dark-mode portfolio with 60fps WebGL visuals and pointer-reactive UI surfaces.",
                "Structured modular TypeScript components with zero-error static App Router builds and automated Vercel deployment.",
            ],
        },
    }

    if track == "python":
        ordered_projects = [projects["hunter"], projects["tv"], projects["portfolio"]]
        projects_first = True
    elif track == "native":
        ordered_projects = [projects["tv"], projects["hunter"], projects["portfolio"]]
        projects_first = True
    else:
        ordered_projects = [projects["portfolio"], projects["hunter"], projects["tv"]]
        projects_first = False

    profile = dict(OWNER_PROFILE)
    if user_profile:
        for k in ("full_name", "location", "email", "portfolio_url", "github_url", "linkedin_url"):
            val = str(user_profile.get(k) or "").strip()
            if val:
                profile[k] = val

    return {
        "track": track,
        "headline": headline,
        "summary": summary,
        "matched_skills": matched_skills[:5],
        "ordered_skills": ordered_skills,
        "ordered_projects": ordered_projects,
        "projects_first": projects_first,
        "profile": profile,
    }


def _draw_section_header(pdf: FPDF, title: str) -> None:
    pdf.set_font("Helvetica", "B", 10)
    pdf.set_text_color(20, 45, 85)
    pdf.cell(0, 5.5, _ascii_safe(title.upper()), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    y = pdf.get_y()
    pdf.set_draw_color(180, 195, 215)
    pdf.set_line_width(0.3)
    pdf.line(pdf.l_margin, y, pdf.w - pdf.r_margin, y)
    pdf.ln(2.0)


def _render_experience(pdf: FPDF) -> None:
    _draw_section_header(pdf, "Experience")
    pdf.set_font("Helvetica", "B", 9.5)
    pdf.set_text_color(25, 25, 30)
    pdf.cell(125, 4.8, _ascii_safe("Full-Stack Web Developer Intern - Joepify"))
    pdf.set_font("Helvetica", "I", 8.5)
    pdf.set_text_color(85, 90, 100)
    pdf.cell(
        0,
        4.8,
        _ascii_safe("Rotterdam (Remote) | Mar 2026 - Sep 2026"),
        align="R",
        new_x=XPos.LMARGIN,
        new_y=YPos.NEXT,
    )

    pdf.set_font("Helvetica", "", 8.7)
    pdf.set_text_color(45, 45, 52)
    exp_bullets = [
        "Built and maintained full-stack web features using Next.js, TypeScript, Laravel, PHP, and MySQL in an agile remote team.",
        "Developed clean REST API endpoints, database queries, and responsive UI components with focus on reliability and speed.",
        "Collaborated asynchronously via Git workflows, code reviews, and iterative feature shipping across production releases.",
    ]
    for bullet in exp_bullets:
        pdf.set_x(pdf.l_margin + 2)
        pdf.multi_cell(0, 4.2, _ascii_safe(f"- {bullet}"))
    pdf.ln(2.5)


def _render_projects(pdf: FPDF, ordered_projects: list[dict[str, Any]]) -> None:
    _draw_section_header(pdf, "Selected Engineering Projects")
    for proj in ordered_projects:
        pdf.set_font("Helvetica", "B", 9.3)
        pdf.set_text_color(25, 25, 30)
        pdf.cell(0, 4.6, _ascii_safe(proj["name"]), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

        pdf.set_font("Helvetica", "I", 8.2)
        pdf.set_text_color(75, 85, 100)
        pdf.cell(
            0,
            4.0,
            _ascii_safe(f"Stack: {proj['tech']}"),
            new_x=XPos.LMARGIN,
            new_y=YPos.NEXT,
        )

        pdf.set_font("Helvetica", "", 8.6)
        pdf.set_text_color(45, 45, 52)
        for bullet in proj["bullets"]:
            pdf.set_x(pdf.l_margin + 2)
            pdf.multi_cell(0, 4.1, _ascii_safe(f"- {bullet}"))
        pdf.ln(1.8)


def generate_tailored_cv_pdf(
    job: dict[str, Any], user_profile: dict[str, Any] | None = None
) -> bytes:
    """Generate a single-page ATS-friendly PDF CV tailored to the target job."""
    plan = inspect_cv_adaptation(job, user_profile=user_profile)
    prof = plan["profile"]

    pdf = FPDF(orientation="P", unit="mm", format="A4")
    pdf.set_margins(12, 10, 12)
    pdf.set_auto_page_break(auto=False)
    pdf.add_page()

    # Header
    pdf.set_font("Helvetica", "B", 16)
    pdf.set_text_color(15, 23, 42)
    pdf.cell(0, 7.0, _ascii_safe(prof["full_name"]), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    pdf.set_font("Helvetica", "B", 10.5)
    pdf.set_text_color(14, 116, 144)
    pdf.cell(0, 5.2, _ascii_safe(plan["headline"]), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    contact_parts = [
        prof["location"],
        prof["email"],
        prof["portfolio_url"].replace("https://", ""),
        prof["github_url"].replace("https://", ""),
        prof["linkedin_url"].replace("https://", ""),
    ]
    pdf.set_font("Helvetica", "", 8.2)
    pdf.set_text_color(75, 85, 99)
    pdf.multi_cell(0, 4.1, _ascii_safe(" | ".join(p for p in contact_parts if p)))
    pdf.ln(2.5)

    # Summary
    _draw_section_header(pdf, "Profile Summary")
    pdf.set_font("Helvetica", "", 8.8)
    pdf.set_text_color(40, 40, 48)
    pdf.multi_cell(0, 4.3, _ascii_safe(plan["summary"]))
    pdf.ln(2.5)

    # Skills (Job-matched skills prioritized first)
    _draw_section_header(pdf, "Technical Skills")
    pdf.set_font("Helvetica", "", 8.6)
    pdf.set_text_color(35, 35, 42)
    skills_line = ", ".join(plan["ordered_skills"])
    pdf.multi_cell(0, 4.2, _ascii_safe(skills_line))
    pdf.ln(2.5)

    # Dynamic section ordering
    if plan["projects_first"]:
        _render_projects(pdf, plan["ordered_projects"])
        _render_experience(pdf)
    else:
        _render_experience(pdf)
        _render_projects(pdf, plan["ordered_projects"])

    # Footer / Education & Availability line (only if room remains on page 1)
    if pdf.get_y() < 274:
        _draw_section_header(pdf, "Availability & Languages")
        pdf.set_font("Helvetica", "", 8.5)
        pdf.set_text_color(50, 55, 65)
        pdf.multi_cell(
            0,
            4.1,
            _ascii_safe(
                "Immediate remote availability (Worldwide / EMEA). Languages: English (Fluent), French (Proficient), Arabic (Native)."
            ),
        )

    raw_out = pdf.output()
    return bytes(raw_out) if isinstance(raw_out, (bytes, bytearray)) else raw_out.encode("latin-1")
