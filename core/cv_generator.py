"""ATS-friendly 1-page Jake's Resume PDF CV generator (Playwright HTML->PDF + fpdf2 fallback)."""

from __future__ import annotations

import html
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from fpdf import FPDF
from fpdf.enums import XPos, YPos

from config import OWNER_PROFILE
from core.ai_scorer import LLMProvider, tailor_cv_content_with_llm, validate_tailored_cv_against_master
from core.cv_profile import load_master_cv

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


def _ascii_safe(text: str) -> str:
    """Normalize punctuation and strip non-Latin-1 chars for Helvetica fpdf2 fallback."""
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


def build_cv_filename(job: dict[str, Any]) -> str:
    """Build ATS output filename formatted as CV_<CompanyName>_<Role>.pdf."""
    raw_title = re.sub(r"^\s*\[[^\]]+\]\s*", "", str(job.get("title") or "Role")).strip()
    company = str(job.get("company") or job.get("author") or "").strip()
    role = raw_title
    if company and role.lower().endswith(f" - {company.lower()}"):
        role = role[: -len(company) - 3].strip()
    elif " - " in role and not company:
        role, company = [p.strip() for p in role.rsplit(" - ", 1)]

    safe_comp = re.sub(r"[^A-Za-z0-9]+", "_", company or "Company").strip("_")[:24] or "Company"
    safe_role = re.sub(r"[^A-Za-z0-9]+", "_", role or "Role").strip("_")[:32] or "Role"
    return f"CV_{safe_comp}_{safe_role}.pdf"


def inspect_cv_adaptation(
    job: dict[str, Any], user_profile: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Compute tailored track, headline, ordered skills, and ordered projects/experience."""
    blob = _extract_job_blob(job)
    master_cv = load_master_cv(user_profile=user_profile)
    tailored = validate_tailored_cv_against_master(None, master_cv, blob)

    matched_skills = [label for label, pat in SKILL_PATTERNS if pat.search(blob)]
    python_hits = len(PYTHON_FOCUS_RE.findall(blob))
    native_hits = len(NATIVE_FOCUS_RE.findall(blob))

    if native_hits > python_hits and native_hits > 0:
        track = "native"
        headline = "Cross-Platform Systems Developer (Rust / Kotlin / Android TV)"
    elif python_hits > 0:
        track = "python"
        headline = "Python Automation & Backend Engineer"
    else:
        track = "web"
        headline = "Full-Stack Web Developer (Next.js / TypeScript / Laravel)"

    tailored["headline"] = headline
    projects_first = track in ("python", "native")

    prof = dict(OWNER_PROFILE)
    prof.update(tailored.get("profile") or {})

    return {
        "track": track,
        "headline": headline,
        "summary": tailored["summary"],
        "matched_skills": matched_skills[:5] or tailored["matched_skills"][:5],
        "ordered_skills": tailored["ordered_skills"],
        "ordered_projects": tailored["projects"],
        "experience": tailored["experience"],
        "education": tailored["education"],
        "languages": tailored["languages"],
        "availability": tailored["availability"],
        "projects_first": projects_first,
        "profile": prof,
        "tailored_cv": tailored,
    }


def render_jakes_resume_html(tailored_cv: dict[str, Any]) -> str:
    """
    Render tailored CV JSON into a single-page A4, ATS-friendly HTML/CSS template
    (Jake's Resume style: crisp typography, bottom-ruled headers, zero tables/graphics).
    """
    prof = tailored_cv.get("profile") or {}
    name = html.escape(str(prof.get("full_name") or OWNER_PROFILE["full_name"]))
    headline = html.escape(str(tailored_cv.get("headline") or prof.get("headline") or ""))
    location = html.escape(str(prof.get("location") or ""))
    email = str(prof.get("email") or "").strip()
    phone = str(prof.get("phone") or "").strip()
    portfolio = str(prof.get("portfolio_url") or "").strip()
    github = str(prof.get("github_url") or "").strip()
    linkedin = str(prof.get("linkedin_url") or "").strip()

    contact_items: list[str] = []
    if location:
        contact_items.append(f"<span>{location}</span>")
    if phone:
        contact_items.append(f"<span>{html.escape(phone)}</span>")
    if email:
        contact_items.append(f'<a href="mailto:{html.escape(email)}">{html.escape(email)}</a>')
    if portfolio:
        disp = html.escape(portfolio.replace("https://", "").replace("http://", "").rstrip("/"))
        contact_items.append(f'<a href="{html.escape(portfolio)}">{disp}</a>')
    if github:
        disp = html.escape(github.replace("https://", "").replace("http://", "").rstrip("/"))
        contact_items.append(f'<a href="{html.escape(github)}">{disp}</a>')
    if linkedin:
        disp = html.escape(linkedin.replace("https://", "").replace("http://", "").rstrip("/"))
        contact_items.append(f'<a href="{html.escape(linkedin)}">{disp}</a>')

    summary_html = html.escape(str(tailored_cv.get("summary") or ""))
    skills_str = html.escape(", ".join(str(s) for s in (tailored_cv.get("ordered_skills") or [])))

    exp_blocks: list[str] = []
    for exp in tailored_cv.get("experience") or []:
        if not isinstance(exp, dict):
            continue
        title = html.escape(str(exp.get("title") or ""))
        company = html.escape(str(exp.get("company") or ""))
        loc = html.escape(str(exp.get("location") or ""))
        dates = html.escape(
            " - ".join(p for p in (str(exp.get("start_date") or "").strip(), str(exp.get("end_date") or "").strip()) if p)
        )
        bullets = "".join(
            f"<li>{html.escape(str(b))}</li>" for b in (exp.get("bullets") or []) if str(b).strip()
        )
        exp_blocks.append(
            f"""
            <div class="item">
              <div class="row">
                <span class="item-title">{title}</span>
                <span class="item-meta">{dates}</span>
              </div>
              <div class="row sub">
                <span class="item-org">{company}</span>
                <span class="item-loc">{loc}</span>
              </div>
              <ul>{bullets}</ul>
            </div>
            """
        )

    proj_blocks: list[str] = []
    for proj in tailored_cv.get("projects") or []:
        if not isinstance(proj, dict):
            continue
        pname = html.escape(str(proj.get("name") or ""))
        tech = proj.get("tech")
        if isinstance(tech, list):
            tech_str = html.escape(", ".join(str(t) for t in tech))
        else:
            tech_str = html.escape(str(tech or ""))
        purl = str(proj.get("url") or "").strip()
        link_html = (
            f'<a class="item-meta" href="{html.escape(purl)}">{html.escape(purl.replace("https://", ""))}</a>'
            if purl
            else ""
        )
        bullets = "".join(
            f"<li>{html.escape(str(b))}</li>" for b in (proj.get("bullets") or []) if str(b).strip()
        )
        proj_blocks.append(
            f"""
            <div class="item">
              <div class="row">
                <span class="item-title">{pname} <span class="tech">| {tech_str}</span></span>
                {link_html}
              </div>
              <ul>{bullets}</ul>
            </div>
            """
        )

    edu_blocks: list[str] = []
    for edu in tailored_cv.get("education") or []:
        if not isinstance(edu, dict):
            continue
        degree = html.escape(str(edu.get("degree") or ""))
        inst = html.escape(str(edu.get("institution") or ""))
        loc = html.escape(str(edu.get("location") or ""))
        dates = html.escape(
            " - ".join(p for p in (str(edu.get("start_date") or "").strip(), str(edu.get("end_date") or "").strip()) if p)
        )
        edu_blocks.append(
            f"""
            <div class="item compact">
              <div class="row">
                <span class="item-title">{inst}</span>
                <span class="item-meta">{loc}</span>
              </div>
              <div class="row sub">
                <span class="item-org">{degree}</span>
                <span class="item-loc">{dates}</span>
              </div>
            </div>
            """
        )

    langs = ", ".join(str(l) for l in (tailored_cv.get("languages") or []) if str(l).strip())
    avail = str(tailored_cv.get("availability") or "").strip()
    footer_parts = [p for p in (avail, f"Languages: {langs}" if langs else "") if p]
    footer_html = html.escape(" | ".join(footer_parts))

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{name} - Resume</title>
<style>
  @page {{
    size: A4;
    margin: 10mm 12mm;
  }}
  * {{
    box-sizing: border-box;
    margin: 0;
    padding: 0;
  }}
  body {{
    font-family: "Liberation Sans", "Segoe UI", Arial, Helvetica, sans-serif;
    font-size: 9.2pt;
    line-height: 1.3;
    color: #111827;
    background: #ffffff;
  }}
  header {{
    text-align: center;
    margin-bottom: 8px;
  }}
  h1 {{
    font-size: 17pt;
    font-weight: 700;
    letter-spacing: 0.3px;
    color: #0f172a;
    margin-bottom: 2px;
  }}
  .headline {{
    font-size: 9.8pt;
    font-weight: 600;
    color: #1e3a5f;
    margin-bottom: 4px;
  }}
  .contact {{
    font-size: 8.3pt;
    color: #374151;
  }}
  .contact a {{
    color: #111827;
    text-decoration: none;
  }}
  .contact span + a::before,
  .contact a + a::before,
  .contact a + span::before,
  .contact span + span::before {{
    content: " | ";
    color: #6b7280;
  }}
  section {{
    margin-top: 8px;
  }}
  h2 {{
    font-size: 9.5pt;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.7px;
    color: #0f172a;
    border-bottom: 1px solid #1f2937;
    padding-bottom: 1.5px;
    margin-bottom: 5px;
  }}
  .summary {{
    font-size: 8.9pt;
    color: #1f2937;
  }}
  .skills-line {{
    font-size: 8.8pt;
    color: #1f2937;
  }}
  .item {{
    margin-bottom: 6px;
    break-inside: avoid;
  }}
  .item.compact {{
    margin-bottom: 3px;
  }}
  .row {{
    display: flex;
    justify-content: space-between;
    align-items: baseline;
    gap: 10px;
  }}
  .row.sub {{
    margin-top: 1px;
    margin-bottom: 2px;
  }}
  .item-title {{
    font-weight: 700;
    font-size: 9.2pt;
    color: #111827;
  }}
  .tech {{
    font-weight: 400;
    font-style: italic;
    font-size: 8.4pt;
    color: #374151;
  }}
  .item-org {{
    font-style: italic;
    font-size: 8.7pt;
    color: #374151;
  }}
  .item-meta, .item-loc {{
    font-size: 8.3pt;
    color: #374151;
    white-space: nowrap;
    text-decoration: none;
  }}
  ul {{
    padding-left: 15px;
    margin-top: 2px;
  }}
  li {{
    font-size: 8.7pt;
    margin-bottom: 1.5px;
    color: #1f2937;
  }}
</style>
</head>
<body>
  <header>
    <h1>{name}</h1>
    {f'<div class="headline">{headline}</div>' if headline else ''}
    <div class="contact">{''.join(contact_items)}</div>
  </header>

  {f'<section><h2>Summary</h2><p class="summary">{summary_html}</p></section>' if summary_html else ''}

  <section>
    <h2>Technical Skills</h2>
    <p class="skills-line">{skills_str}</p>
  </section>

  {f'<section><h2>Experience</h2>{"".join(exp_blocks)}</section>' if exp_blocks else ''}

  {f'<section><h2>Projects</h2>{"".join(proj_blocks)}</section>' if proj_blocks else ''}

  {f'<section><h2>Education</h2>{"".join(edu_blocks)}</section>' if edu_blocks else ''}

  {f'<section><h2>Availability &amp; Languages</h2><p class="skills-line">{footer_html}</p></section>' if footer_html else ''}
</body>
</html>
"""


def _render_fpdf_fallback(tailored_cv: dict[str, Any], headline: str, projects_first: bool = False) -> bytes:
    """Pure-Python 1-page A4 ATS fallback via fpdf2 if Playwright Chromium is unavailable."""
    prof = dict(OWNER_PROFILE)
    prof.update(tailored_cv.get("profile") or {})

    pdf = FPDF(orientation="P", unit="mm", format="A4")
    pdf.set_margins(12, 10, 12)
    pdf.set_auto_page_break(auto=False)
    pdf.add_page()

    def _sec(title: str) -> None:
        pdf.set_font("Helvetica", "B", 10)
        pdf.set_text_color(20, 45, 85)
        pdf.cell(0, 5.5, _ascii_safe(title.upper()), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
        y = pdf.get_y()
        pdf.set_draw_color(180, 195, 215)
        pdf.set_line_width(0.3)
        pdf.line(pdf.l_margin, y, pdf.w - pdf.r_margin, y)
        pdf.ln(2.0)

    def _exp_block() -> None:
        exps = tailored_cv.get("experience") or []
        if not exps:
            return
        _sec("Experience")
        for exp in exps:
            pdf.set_font("Helvetica", "B", 9.5)
            pdf.set_text_color(25, 25, 30)
            pdf.cell(120, 4.8, _ascii_safe(f"{exp.get('title', '')} - {exp.get('company', '')}"))
            pdf.set_font("Helvetica", "I", 8.5)
            pdf.set_text_color(85, 90, 100)
            dates = f"{exp.get('location', '')} | {exp.get('start_date', '')} - {exp.get('end_date', '')}".strip(" |")
            pdf.cell(0, 4.8, _ascii_safe(dates), align="R", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.set_font("Helvetica", "", 8.6)
            pdf.set_text_color(45, 45, 52)
            for bullet in exp.get("bullets") or []:
                pdf.set_x(pdf.l_margin + 2)
                pdf.multi_cell(0, 4.1, _ascii_safe(f"- {bullet}"))
            pdf.ln(2.0)

    def _proj_block() -> None:
        projs = tailored_cv.get("projects") or []
        if not projs:
            return
        _sec("Selected Engineering Projects")
        for proj in projs:
            pdf.set_font("Helvetica", "B", 9.3)
            pdf.set_text_color(25, 25, 30)
            pdf.cell(0, 4.6, _ascii_safe(str(proj.get("name") or "")), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            tech = proj.get("tech")
            tech_str = ", ".join(str(t) for t in tech) if isinstance(tech, list) else str(tech or "")
            if tech_str:
                pdf.set_font("Helvetica", "I", 8.2)
                pdf.set_text_color(75, 85, 100)
                pdf.cell(0, 4.0, _ascii_safe(f"Stack: {tech_str}"), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
            pdf.set_font("Helvetica", "", 8.5)
            pdf.set_text_color(45, 45, 52)
            for bullet in proj.get("bullets") or []:
                pdf.set_x(pdf.l_margin + 2)
                pdf.multi_cell(0, 4.0, _ascii_safe(f"- {bullet}"))
            pdf.ln(1.6)

    pdf.set_font("Helvetica", "B", 16)
    pdf.set_text_color(15, 23, 42)
    pdf.cell(0, 7.0, _ascii_safe(str(prof.get("full_name") or "")), new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "B", 10.5)
    pdf.set_text_color(14, 116, 144)
    pdf.cell(0, 5.2, _ascii_safe(headline), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    contact_parts = [
        str(prof.get("location") or ""),
        str(prof.get("email") or ""),
        str(prof.get("portfolio_url") or "").replace("https://", ""),
        str(prof.get("github_url") or "").replace("https://", ""),
        str(prof.get("linkedin_url") or "").replace("https://", ""),
    ]
    pdf.set_font("Helvetica", "", 8.2)
    pdf.set_text_color(75, 85, 99)
    pdf.multi_cell(0, 4.1, _ascii_safe(" | ".join(p for p in contact_parts if p)))
    pdf.ln(2.5)

    _sec("Profile Summary")
    pdf.set_font("Helvetica", "", 8.7)
    pdf.set_text_color(40, 40, 48)
    pdf.multi_cell(0, 4.2, _ascii_safe(str(tailored_cv.get("summary") or "")))
    pdf.ln(2.2)

    _sec("Technical Skills")
    pdf.set_font("Helvetica", "", 8.6)
    pdf.set_text_color(35, 35, 42)
    pdf.multi_cell(0, 4.1, _ascii_safe(", ".join(str(s) for s in (tailored_cv.get("ordered_skills") or []))))
    pdf.ln(2.2)

    if projects_first:
        _proj_block()
        _exp_block()
    else:
        _exp_block()
        _proj_block()

    if pdf.get_y() < 274:
        langs = ", ".join(str(l) for l in (tailored_cv.get("languages") or []))
        avail = str(tailored_cv.get("availability") or "")
        line = " | ".join(p for p in (avail, f"Languages: {langs}" if langs else "") if p)
        if line:
            _sec("Availability & Languages")
            pdf.set_font("Helvetica", "", 8.4)
            pdf.set_text_color(50, 55, 65)
            pdf.multi_cell(0, 4.0, _ascii_safe(line))

    raw_out = pdf.output()
    return bytes(raw_out) if isinstance(raw_out, (bytes, bytearray)) else raw_out.encode("latin-1")


async def render_html_to_pdf_bytes_async(html_str: str) -> bytes | None:
    """Render HTML to single-page A4 PDF using Playwright headless Chromium (with temp cleanup)."""
    tmp_path: Path | None = None
    try:
        from playwright.async_api import async_playwright
    except ImportError:
        return None

    try:
        fd, tmp_name = tempfile.mkstemp(prefix="ats_cv_", suffix=".pdf")
        os.close(fd)
        tmp_path = Path(tmp_name)

        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            try:
                page = await browser.new_page()
                await page.set_content(html_str, wait_until="load")
                await page.pdf(
                    path=str(tmp_path),
                    format="A4",
                    print_background=True,
                    margin={"top": "10mm", "right": "12mm", "bottom": "10mm", "left": "12mm"},
                )
            finally:
                await browser.close()

        pdf_bytes = tmp_path.read_bytes()
        return pdf_bytes if pdf_bytes.startswith(b"%PDF-") else None
    except Exception:
        return None
    finally:
        if tmp_path and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def _render_html_to_pdf_bytes_sync(html_str: str) -> bytes | None:
    tmp_path: Path | None = None
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        return None

    try:
        fd, tmp_name = tempfile.mkstemp(prefix="ats_cv_", suffix=".pdf")
        os.close(fd)
        tmp_path = Path(tmp_name)

        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            try:
                page = browser.new_page()
                page.set_content(html_str, wait_until="load")
                page.pdf(
                    path=str(tmp_path),
                    format="A4",
                    print_background=True,
                    margin={"top": "10mm", "right": "12mm", "bottom": "10mm", "left": "12mm"},
                )
            finally:
                browser.close()

        pdf_bytes = tmp_path.read_bytes()
        return pdf_bytes if pdf_bytes.startswith(b"%PDF-") else None
    except Exception:
        return None
    finally:
        if tmp_path and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


async def generate_tailored_cv_pdf_async(
    job: dict[str, Any],
    user_profile: dict[str, Any] | None = None,
    *,
    master_cv: dict[str, Any] | None = None,
    provider: LLMProvider | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """
    Generate a single-page A4 ATS-friendly PDF CV tailored to the target job via LLM
    (with strict anti-hallucination validation) and Playwright Chromium (fpdf2 fallback).
    """
    cv = master_cv or load_master_cv(user_profile=user_profile)
    tailored_cv = await tailor_cv_content_with_llm(job, master_cv=cv, provider=provider)
    html_str = render_jakes_resume_html(tailored_cv)

    pdf_bytes = await render_html_to_pdf_bytes_async(html_str)
    renderer = "playwright-chromium"
    if not pdf_bytes:
        pdf_bytes = _render_fpdf_fallback(tailored_cv, tailored_cv.get("headline") or "")
        renderer = "fpdf2-fallback"

    meta = {
        "filename": build_cv_filename(job),
        "headline": tailored_cv.get("headline") or "",
        "matched_skills": tailored_cv.get("matched_skills") or [],
        "top_project": (
            (tailored_cv.get("projects") or [{}])[0].get("name", "")
            if tailored_cv.get("projects")
            else ""
        ),
        "renderer": renderer,
        "tailored_cv": tailored_cv,
    }
    return pdf_bytes, meta


def generate_tailored_cv_pdf(
    job: dict[str, Any], user_profile: dict[str, Any] | None = None
) -> bytes:
    """Synchronous 1-page ATS-friendly PDF CV generator (Playwright or fpdf2 fallback)."""
    plan = inspect_cv_adaptation(job, user_profile=user_profile)
    tailored_cv = plan["tailored_cv"]
    html_str = render_jakes_resume_html(tailored_cv)

    # Avoid calling sync_playwright if an asyncio loop is already running in this thread
    try:
        import asyncio

        asyncio.get_running_loop()
        in_loop = True
    except RuntimeError:
        in_loop = False

    if not in_loop:
        pdf_bytes = _render_html_to_pdf_bytes_sync(html_str)
        if pdf_bytes:
            return pdf_bytes

    return _render_fpdf_fallback(
        tailored_cv, plan["headline"], projects_first=plan["projects_first"]
    )
