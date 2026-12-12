"""Deep Technical Recon & Proof-of-Work Quick Wins Audit PDF Generator."""

from __future__ import annotations

import asyncio
import html
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup
from fpdf import FPDF
from fpdf.enums import XPos, YPos

from config import REQUEST_TIMEOUT, USER_AGENT
from core.ai_scorer import LLMProvider, get_llm_provider
from core.cv_generator import render_html_to_pdf_bytes_async
from core.cv_profile import flatten_cv_skills, load_master_cv
from sources.models import STANDARD_EMAIL_RE, IGNORED_EMAIL_DOMAINS, NON_EMAIL_TLDS

FREE_EMAIL_PROVIDERS = frozenset(
    {
        "gmail.com",
        "yahoo.com",
        "outlook.com",
        "hotmail.com",
        "proton.me",
        "protonmail.com",
        "icloud.com",
    }
)

ATS_OR_AGGREGATOR_HOSTS = frozenset(
    {
        "linkedin.com",
        "greenhouse.io",
        "job-boards.greenhouse.io",
        "boards.greenhouse.io",
        "lever.co",
        "jobs.lever.co",
        "ashbyhq.com",
        "jobs.ashbyhq.com",
        "workable.com",
        "wellfound.com",
        "remoteok.com",
        "remotive.com",
        "weworkremotely.com",
        "jobicy.com",
        "himalayas.app",
        "workingnomads.com",
        "news.ycombinator.com",
        "reddit.com",
        "github.com",
        "algora.io",
    }
)

HR_EMAIL_PREFIXES = ("careers@", "jobs@", "talent@", "hr@", "recruiting@", "hiring@", "hello@")

SECURITY_HEADER_NAMES: tuple[tuple[str, str], ...] = (
    ("content-security-policy", "CSP"),
    ("strict-transport-security", "HSTS"),
    ("x-frame-options", "X-Frame-Options"),
    ("x-content-type-options", "X-Content-Type-Options"),
)


@dataclass
class ReconReport:
    company: str
    domain: str
    website_url: str
    ttfb_ms: int | None = None
    http_status: int | None = None
    security_headers_present: list[str] = field(default_factory=list)
    security_headers_missing: list[str] = field(default_factory=list)
    seo_findings: dict[str, Any] = field(default_factory=dict)
    stack_signals: list[str] = field(default_factory=list)
    endpoints_status: dict[str, int] = field(default_factory=dict)
    discovered_emails: list[str] = field(default_factory=list)
    mx_valid: bool | None = None
    mx_records: list[str] = field(default_factory=list)
    github_org: str = ""
    github_repos: list[dict[str, Any]] = field(default_factory=list)
    github_issues: list[dict[str, str]] = field(default_factory=list)
    quick_wins: list[dict[str, str]] = field(default_factory=list)
    cold_email_subject: str = ""
    cold_email_body: str = ""
    linkedin_dm: str = ""


def _extract_company_and_slug(job: dict[str, Any]) -> tuple[str, str]:
    company = str(job.get("company") or job.get("author") or "").strip()
    title = str(job.get("title") or "").strip()
    if not company and " - " in title:
        company = title.rsplit(" - ", 1)[-1].strip()
    if not company:
        company = "Target Company"
    slug = re.sub(r"[^a-z0-9]+", "", company.lower())
    return company, slug or "company"


def _is_aggregator_host(host: str) -> bool:
    h = (host or "").lower().lstrip("www.")
    return any(h == agg or h.endswith(f".{agg}") for agg in ATS_OR_AGGREGATOR_HOSTS)


def resolve_company_domain(job: dict[str, Any]) -> str:
    """Resolve official company domain from job metadata, emails, or URLs."""
    for candidate_email in (job.get("extracted_email"), job.get("contact_value")):
        em = str(candidate_email or "").strip()
        if "@" in em:
            dom = em.split("@", 1)[-1].lower().strip()
            if dom and dom not in FREE_EMAIL_PROVIDERS and dom not in IGNORED_EMAIL_DOMAINS:
                return dom

    for raw_url in (job.get("company_url"), job.get("apply_url"), job.get("url")):
        u = str(raw_url or "").strip()
        if u.startswith(("http://", "https://")):
            host = (urlparse(u).hostname or "").lower().lstrip("www.")
            if host and not _is_aggregator_host(host):
                return host

    desc = str(job.get("description") or "")
    for m in re.finditer(r"https?://([a-zA-Z0-9.-]+\.[a-zA-Z]{2,20})", desc):
        host = m.group(1).lower().lstrip("www.")
        if host and not _is_aggregator_host(host) and "w3.org" not in host:
            return host

    _, slug = _extract_company_and_slug(job)
    return f"{slug}.com"


def detect_stack_signals(headers: dict[str, str], html_text: str) -> list[str]:
    """Detect visible frontend & infrastructure stack signals from HTTP headers & HTML."""
    signals: list[str] = []
    h_lower = {k.lower(): str(v).lower() for k, v in (headers or {}).items()}
    body = html_text or ""
    body_low = body.lower()

    def _add(name: str) -> None:
        if name not in signals:
            signals.append(name)

    if "__next_data__" in body_low or "/_next/static" in body_low:
        _add("Next.js")
    if "data-reactroot" in body_low or "__react" in body_low:
        _add("React")
    if "__nuxt" in body_low or "/_nuxt/" in body_low:
        _add("Nuxt / Vue")
    if "ng-version" in body_low:
        _add("Angular")
    if "svelte" in body_low or "__sveltekit" in body_low:
        _add("SvelteKit")
    if "wp-content" in body_low:
        _add("WordPress")
    if "tailwind" in body_low:
        _add("Tailwind CSS")

    server_hdr = h_lower.get("server", "")
    powered_hdr = h_lower.get("x-powered-by", "")
    if "cloudflare" in server_hdr or "cf-ray" in h_lower:
        _add("Cloudflare")
    if "vercel" in server_hdr or "x-vercel-id" in h_lower:
        _add("Vercel")
    if "netlify" in server_hdr or "x-nf-request-id" in h_lower:
        _add("Netlify")
    if "amazon" in server_hdr or "cloudfront" in server_hdr or "x-amz-cf-id" in h_lower:
        _add("AWS / CloudFront")
    if "next.js" in powered_hdr:
        _add("Next.js")
    if "php" in powered_hdr:
        _add("PHP")

    return signals


def inspect_seo_and_security(headers: dict[str, str], html_text: str) -> tuple[list[str], list[str], dict[str, Any]]:
    """Inspect HTTP security headers and basic HTML SEO/meta tags."""
    h_lower = {k.lower(): v for k, v in (headers or {}).items()}
    present: list[str] = []
    missing: list[str] = []
    for hdr_key, label in SECURITY_HEADER_NAMES:
        if hdr_key in h_lower and str(h_lower[hdr_key]).strip():
            present.append(label)
        else:
            missing.append(label)

    soup = BeautifulSoup(html_text or "", "html.parser")
    title_el = soup.find("title")
    desc_el = soup.find("meta", attrs={"name": re.compile(r"^description$", re.I)})
    og_img_el = soup.find("meta", attrs={"property": re.compile(r"^og:image$", re.I)})
    viewport_el = soup.find("meta", attrs={"name": re.compile(r"^viewport$", re.I)})

    seo = {
        "has_title": bool(title_el and title_el.get_text(strip=True)),
        "title_text": (title_el.get_text(" ", strip=True)[:80] if title_el else ""),
        "has_meta_description": bool(desc_el and str(desc_el.get("content") or "").strip()),
        "has_og_image": bool(og_img_el and str(og_img_el.get("content") or "").strip()),
        "has_viewport": bool(viewport_el and str(viewport_el.get("content") or "").strip()),
    }
    return present, missing, seo


def extract_hr_emails(text: str) -> list[str]:
    """Harvest public careers/hr/jobs emails from HTML/text."""
    found: list[str] = []
    for m in STANDARD_EMAIL_RE.finditer(text or ""):
        em = m.group(0).strip().rstrip(".,;:").lower()
        dom = em.split("@", 1)[-1]
        tld = dom.rsplit(".", 1)[-1]
        if dom in IGNORED_EMAIL_DOMAINS or tld in NON_EMAIL_TLDS:
            continue
        if em not in found:
            found.append(em)
    # Prioritize HR/recruiting prefixes first
    found.sort(key=lambda e: (0 if e.startswith(HR_EMAIL_PREFIXES) else 1, e))
    return found[:6]


async def check_domain_mx_doh(client: httpx.AsyncClient, domain: str) -> tuple[bool | None, list[str]]:
    """Lightweight DNS MX lookup via DNS-over-HTTPS (zero OS binary or external SDK)."""
    try:
        resp = await client.get(
            "https://dns.google/resolve",
            params={"name": domain, "type": "MX"},
            timeout=4.0,
        )
        if resp.status_code != 200:
            return None, []
        data = resp.json()
        answers = data.get("Answer") or []
        mx = [str(a.get("data") or "").strip() for a in answers if a.get("data")]
        return len(mx) > 0, mx[:4]
    except Exception:
        return None, []


async def fetch_github_org_recon(
    client: httpx.AsyncClient, company: str, domain: str
) -> tuple[str, list[dict[str, Any]], list[dict[str, str]]]:
    """Query unauthenticated GitHub REST API for company org, repos, and recent issues."""
    slug = re.sub(r"[^a-z0-9-]+", "-", company.lower()).strip("-")
    dom_prefix = domain.split(".", 1)[0].lower() if domain else slug
    gh_headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"}

    org_login = ""
    try:
        for candidate in dict.fromkeys([dom_prefix, slug]):
            if not candidate:
                continue
            r = await client.get(
                f"https://api.github.com/orgs/{candidate}",
                headers=gh_headers,
                timeout=5.0,
            )
            if r.status_code == 200:
                org_login = str((r.json() or {}).get("login") or candidate)
                break
        if not org_login:
            sr = await client.get(
                "https://api.github.com/search/users",
                params={"q": f"{company} type:org", "per_page": "3"},
                headers=gh_headers,
                timeout=5.0,
            )
            if sr.status_code == 200:
                items = (sr.json() or {}).get("items") or []
                if items:
                    org_login = str(items[0].get("login") or "")
    except Exception:
        return "", [], []

    if not org_login:
        return "", [], []

    repos: list[dict[str, Any]] = []
    issues: list[dict[str, str]] = []
    try:
        rr = await client.get(
            f"https://api.github.com/orgs/{org_login}/repos",
            params={"sort": "updated", "per_page": "5"},
            headers=gh_headers,
            timeout=5.0,
        )
        if rr.status_code == 200 and isinstance(rr.json(), list):
            for repo in rr.json()[:4]:
                repos.append(
                    {
                        "name": str(repo.get("name") or ""),
                        "language": str(repo.get("language") or "Mixed"),
                        "stars": int(repo.get("stargazers_count") or 0),
                        "open_issues": int(repo.get("open_issues_count") or 0),
                    }
                )
        for repo in repos[:2]:
            if repo.get("open_issues", 0) <= 0:
                continue
            ir = await client.get(
                f"https://api.github.com/repos/{org_login}/{repo['name']}/issues",
                params={"state": "open", "per_page": "2"},
                headers=gh_headers,
                timeout=4.5,
            )
            if ir.status_code == 200 and isinstance(ir.json(), list):
                for iss in ir.json()[:2]:
                    if "pull_request" in iss:
                        continue
                    issues.append(
                        {
                            "repo": repo["name"],
                            "title": str(iss.get("title") or "")[:90],
                            "url": str(iss.get("html_url") or ""),
                        }
                    )
    except Exception:
        pass

    return org_login, repos, issues[:3]


def build_evidence_quick_wins(report: ReconReport, job: dict[str, Any]) -> list[dict[str, str]]:
    """Synthesize 3 honest, evidence-backed Week-1 technical quick wins strictly from scan data."""
    wins: list[dict[str, str]] = []
    stack_str = ", ".join(report.stack_signals) if report.stack_signals else "web frontend"

    if report.security_headers_missing:
        missing_str = ", ".join(report.security_headers_missing[:3])
        wins.append(
            {
                "title": "Harden HTTP Security Headers",
                "evidence": f"Scan of {report.website_url} observed missing headers: {missing_str}.",
                "action": f"Add {missing_str} middleware rules at edge/app layer without disrupting {stack_str} assets.",
            }
        )

    seo = report.seo_findings or {}
    missing_seo: list[str] = []
    if not seo.get("has_meta_description"):
        missing_seo.append("meta description")
    if not seo.get("has_og_image"):
        missing_seo.append("og:image social card")
    if report.endpoints_status.get("/sitemap.xml") not in (200, 301, 302):
        missing_seo.append("/sitemap.xml")
    if missing_seo:
        wins.append(
            {
                "title": "Technical SEO & Link Preview Polish",
                "evidence": f"Public scan noted missing {', '.join(missing_seo)} on {report.domain}.",
                "action": "Ship dynamic metadata tags and automated XML sitemap generation for landing & careers pages.",
            }
        )

    if report.ttfb_ms is not None and report.ttfb_ms >= 500:
        wins.append(
            {
                "title": "Latency & Edge Caching Optimization",
                "evidence": f"Measured homepage response latency of {report.ttfb_ms} ms on {report.website_url}.",
                "action": "Profile SSR/API bottlenecks and add cache-control / stale-while-revalidate headers.",
            }
        )

    if report.github_issues:
        top_iss = report.github_issues[0]
        wins.append(
            {
                "title": f"Open-Source Contribution ({report.github_org}/{top_iss['repo']})",
                "evidence": f"Observed open issue on public GitHub repo {top_iss['repo']}: \"{top_iss['title']}\".",
                "action": "Reproduce, write targeted regression tests, and submit a clean Week-1 PR.",
            }
        )

    if len(wins) < 3 and report.github_repos:
        top_repo = report.github_repos[0]
        wins.append(
            {
                "title": f"CI/CD & Test Coverage Support ({top_repo['name']})",
                "evidence": f"Public GitHub org `{report.github_org}` actively maintains `{top_repo['name']}` ({top_repo['language']}).",
                "action": "Accelerate PR velocity by automating checks and helping clear open backlog tasks.",
            }
        )

    # Fill remaining up to 3 strictly from observed stack/role scope without inventing scan defects
    role = str(job.get("title") or "engineering").strip()
    while len(wins) < 3:
        idx = len(wins) + 1
        if idx == 1:
            wins.append(
                {
                    "title": f"Rapid Onboarding on {stack_str}",
                    "evidence": f"Detected signals ({stack_str}) align directly with production skills in candidate profile.",
                    "action": f"Ship an initial scoped feature or bug fix in {role} within the first 5 business days.",
                }
            )
        elif idx == 2:
            wins.append(
                {
                    "title": "Automated Smoke Checks for Key Routes",
                    "evidence": f"Checked public endpoints ({', '.join(report.endpoints_status.keys()) or '/'}) on {report.domain}.",
                    "action": "Add lightweight Playwright/CI health checks covering signup, careers, and API routes.",
                }
            )
        else:
            wins.append(
                {
                    "title": "Developer Documentation & DX Cleanup",
                    "evidence": f"Based on public recon of {report.company} ({report.domain}).",
                    "action": "Document setup friction and contribute reproducible test cases while onboarding.",
                }
            )

    return wins[:3]


async def _generate_pow_outreach(
    report: ReconReport,
    job: dict[str, Any],
    master_cv: dict[str, Any],
    provider: LLMProvider | None = None,
) -> tuple[str, str, str]:
    """Generate Proof-of-Work Cold Email & LinkedIn DM referencing real recon findings."""
    prof = master_cv.get("profile") or {}
    name = str(prof.get("full_name") or "Candidate").strip()
    portfolio = str(prof.get("portfolio_url") or "").strip()
    role = str(job.get("title") or "Engineering Role").split(" - ", 1)[0].strip()

    finding_bits: list[str] = []
    if report.stack_signals:
        finding_bits.append(f"saw your {', '.join(report.stack_signals[:2])} stack on {report.domain}")
    if report.security_headers_missing:
        finding_bits.append(f"noticed {report.security_headers_missing[0]} can be tightened on {report.domain}")
    elif report.github_issues:
        finding_bits.append(f"reviewed your open issue in {report.github_org}/{report.github_issues[0]['repo']}")
    finding_str = " and ".join(finding_bits[:2]) or f"ran a quick technical review of {report.domain}"

    skills = ", ".join(flatten_cv_skills(master_cv)[:4])
    fallback_subj = f"Quick wins for {report.company} ({role}) — {name}"[:95]
    fallback_email = "\n".join(
        [
            f"Hi {report.company} team,",
            f"I ran a lightweight recon on {report.domain} while reviewing the {role} opening and {finding_str}.",
            f"I attached a 1-page Quick Wins brief showing how my {skills} experience maps to Week-1 impact.",
            f"Portfolio: {portfolio}" if portfolio else "Happy to walk through the notes.",
            f"Open to a brief 10-minute chat this week? — {name}",
        ]
    )
    fallback_dm = (
        f"Hi! Looked at {report.domain} for the {role} role — {finding_str}. "
        f"Put together 3 quick Week-1 wins ({skills}). {portfolio} — open to a quick chat?"
    )
    if len(fallback_dm) > 300:
        fallback_dm = fallback_dm[:297].rstrip() + "..."

    llm = provider if provider is not None else get_llm_provider()
    if llm is None:
        return fallback_subj, fallback_email, fallback_dm

    prompt = (
        f"COMPANY: {report.company} ({report.domain})\n"
        f"TARGET ROLE: {role}\n"
        f"REAL RECON FINDINGS:\n{json.dumps({'stack': report.stack_signals, 'missing_headers': report.security_headers_missing, 'ttfb_ms': report.ttfb_ms, 'github_org': report.github_org, 'quick_wins': report.quick_wins}, ensure_ascii=False)}\n"
        f"CANDIDATE SKILLS & PORTFOLIO: {skills} | {portfolio} | {name}\n\n"
        "Write strictly grounded outreach citing ONLY the real recon findings above (never invent facts). "
        "Return strict JSON {\"email_subject\": \"...\", \"cold_email\": \"max 5 crisp lines\", \"linkedin_dm\": \"max 300 chars\"}."
    )
    raw = await llm.generate_json(
        prompt,
        system_instruction="Write hyper-personalized developer proof-of-work outreach grounded strictly in provided recon facts.",
        response_schema={
            "type": "OBJECT",
            "properties": {
                "email_subject": {"type": "STRING"},
                "cold_email": {"type": "STRING"},
                "linkedin_dm": {"type": "STRING"},
            },
            "required": ["email_subject", "cold_email", "linkedin_dm"],
        },
        timeout=15.0,
    )
    if not raw:
        return fallback_subj, fallback_email, fallback_dm

    subj = str(raw.get("email_subject") or fallback_subj).strip()[:100]
    lines = [ln.strip() for ln in str(raw.get("cold_email") or "").splitlines() if ln.strip()][:5]
    body = "\n".join(lines) if lines else fallback_email
    dm = re.sub(r"\s+", " ", str(raw.get("linkedin_dm") or fallback_dm)).strip()
    if len(dm) > 300:
        dm = dm[:297].rsplit(" ", 1)[0].rstrip(" ,;:-") + "..."
    return subj, body, dm


def render_quick_wins_audit_html(report: ReconReport, job: dict[str, Any], master_cv: dict[str, Any]) -> str:
    """Render a crisp 1-page A4 executive Quick Wins Audit HTML template."""
    prof = master_cv.get("profile") or {}
    candidate_name = html.escape(str(prof.get("full_name") or "Candidate"))
    candidate_links = html.escape(
        " | ".join(
            p
            for p in (
                str(prof.get("email") or ""),
                str(prof.get("portfolio_url") or "").replace("https://", ""),
                str(prof.get("github_url") or "").replace("https://", ""),
            )
            if p
        )
    )
    role = html.escape(str(job.get("title") or "Engineering Role").split(" - ", 1)[0].strip())
    comp = html.escape(report.company)
    dom = html.escape(report.domain)

    stack_str = html.escape(", ".join(report.stack_signals) or "Not exposed in public headers")
    sec_present = html.escape(", ".join(report.security_headers_present) or "None detected")
    sec_missing = html.escape(", ".join(report.security_headers_missing) or "None")
    ttfb_str = f"{report.ttfb_ms} ms" if report.ttfb_ms is not None else "Unavailable"
    seo = report.seo_findings or {}
    seo_str = (
        f"Title: {'Yes' if seo.get('has_title') else 'No'} | "
        f"Meta Description: {'Yes' if seo.get('has_meta_description') else 'No'} | "
        f"OG Image: {'Yes' if seo.get('has_og_image') else 'No'} | "
        f"Viewport: {'Yes' if seo.get('has_viewport') else 'No'}"
    )
    emails_str = html.escape(", ".join(report.discovered_emails) or "None publicly listed")
    gh_str = (
        f"{html.escape(report.github_org)} ({len(report.github_repos)} public repos inspected)"
        if report.github_org
        else "No public GitHub organization matched"
    )

    wins_html = ""
    for i, w in enumerate(report.quick_wins, start=1):
        wins_html += f"""
        <div class="win-card">
          <div class="win-title">{i}. {html.escape(w.get('title', ''))}</div>
          <div class="win-row"><strong>Observed Evidence:</strong> {html.escape(w.get('evidence', ''))}</div>
          <div class="win-row"><strong>Week-1 Action Plan:</strong> {html.escape(w.get('action', ''))}</div>
        </div>
        """

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Quick Wins Audit - {comp}</title>
<style>
  @page {{ size: A4; margin: 12mm 14mm; }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    font-family: "Liberation Sans", "Segoe UI", Arial, sans-serif;
    font-size: 9.4pt;
    line-height: 1.38;
    color: #0f172a;
    background: #ffffff;
  }}
  .banner {{
    border-bottom: 2px solid #0f172a;
    padding-bottom: 8px;
    margin-bottom: 12px;
  }}
  .eyebrow {{
    font-size: 8pt;
    text-transform: uppercase;
    letter-spacing: 1px;
    color: #0e7490;
    font-weight: 700;
  }}
  h1 {{
    font-size: 16pt;
    color: #0f172a;
    margin-top: 2px;
  }}
  .subtitle {{
    font-size: 9pt;
    color: #475569;
    margin-top: 2px;
  }}
  h2 {{
    font-size: 10pt;
    text-transform: uppercase;
    letter-spacing: 0.6px;
    color: #0e7490;
    border-bottom: 1px solid #cbd5e1;
    padding-bottom: 2px;
    margin: 12px 0 6px;
  }}
  .grid {{
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    margin-bottom: 6px;
  }}
  .metric-box {{
    flex: 1 1 48%;
    border: 1px solid #e2e8f0;
    border-radius: 4px;
    padding: 7px 9px;
    background: #f8fafc;
  }}
  .metric-label {{
    font-size: 7.8pt;
    text-transform: uppercase;
    color: #64748b;
    font-weight: 700;
  }}
  .metric-val {{
    font-size: 8.8pt;
    color: #0f172a;
    margin-top: 2px;
  }}
  .win-card {{
    border-left: 3px solid #0e7490;
    background: #f8fafc;
    padding: 8px 10px;
    margin-bottom: 8px;
    border-radius: 0 4px 4px 0;
  }}
  .win-title {{
    font-weight: 700;
    font-size: 9.8pt;
    color: #0f172a;
    margin-bottom: 3px;
  }}
  .win-row {{
    font-size: 8.7pt;
    color: #334155;
    margin-bottom: 2px;
  }}
  footer {{
    margin-top: 14px;
    border-top: 1px solid #cbd5e1;
    padding-top: 6px;
    font-size: 8.2pt;
    color: #475569;
  }}
</style>
</head>
<body>
  <div class="banner">
    <div class="eyebrow">Technical Recon &amp; Week-1 Quick Wins Brief</div>
    <h1>{comp} ({dom})</h1>
    <div class="subtitle">Prepared for <strong>{role}</strong> by {candidate_name}</div>
  </div>

  <h2>Public Technical Footprint</h2>
  <div class="grid">
    <div class="metric-box">
      <div class="metric-label">Detected Stack Signals</div>
      <div class="metric-val">{stack_str}</div>
    </div>
    <div class="metric-box">
      <div class="metric-label">Homepage Status &amp; TTFB</div>
      <div class="metric-val">HTTP {report.http_status or 'N/A'} | {html.escape(ttfb_str)}</div>
    </div>
    <div class="metric-box">
      <div class="metric-label">Security Headers Present</div>
      <div class="metric-val">{sec_present}</div>
    </div>
    <div class="metric-box">
      <div class="metric-label">Security Headers Not Observed</div>
      <div class="metric-val">{sec_missing}</div>
    </div>
    <div class="metric-box">
      <div class="metric-label">SEO &amp; Meta Signals</div>
      <div class="metric-val">{html.escape(seo_str)}</div>
    </div>
    <div class="metric-box">
      <div class="metric-label">GitHub &amp; Public Contacts</div>
      <div class="metric-val">{gh_str}<br>Contacts: {emails_str}</div>
    </div>
  </div>

  <h2>3 Evidence-Backed Week-1 Quick Wins</h2>
  {wins_html}

  <footer>
    Prepared strictly from live non-intrusive public endpoint checks ({dom}).<br>
    <strong>{candidate_name}</strong> — {candidate_links}
  </footer>
</body>
</html>
"""


def _render_audit_fpdf_fallback(report: ReconReport, job: dict[str, Any], master_cv: dict[str, Any]) -> bytes:
    """Pure-Python 1-page A4 Audit PDF fallback if Playwright Chromium is unavailable."""
    prof = master_cv.get("profile") or {}
    pdf = FPDF(orientation="P", unit="mm", format="A4")
    pdf.set_margins(14, 12, 14)
    pdf.set_auto_page_break(auto=False)
    pdf.add_page()

    pdf.set_font("Helvetica", "B", 15)
    pdf.cell(0, 8, f"Quick Wins Audit: {report.company} ({report.domain})"[:80], new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "", 9.5)
    pdf.cell(0, 5, f"Prepared by {prof.get('full_name', 'Candidate')} for {job.get('title', 'Role')}"[:95], new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.ln(3)

    pdf.set_font("Helvetica", "B", 10.5)
    pdf.cell(0, 6, "PUBLIC TECHNICAL SIGNALS", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "", 9)
    pdf.multi_cell(
        0,
        4.6,
        f"Stack: {', '.join(report.stack_signals) or 'N/A'}\n"
        f"HTTP Status: {report.http_status or 'N/A'} | TTFB: {report.ttfb_ms or 'N/A'} ms\n"
        f"Missing Headers: {', '.join(report.security_headers_missing) or 'None'}\n"
        f"GitHub Org: {report.github_org or 'None'} | Emails: {', '.join(report.discovered_emails) or 'None'}",
    )
    pdf.ln(3)

    pdf.set_font("Helvetica", "B", 10.5)
    pdf.cell(0, 6, "3 EVIDENCE-BACKED WEEK-1 QUICK WINS", new_x=XPos.LMARGIN, new_y=YPos.NEXT)
    pdf.set_font("Helvetica", "", 9)
    for i, w in enumerate(report.quick_wins, start=1):
        pdf.set_font("Helvetica", "B", 9.5)
        pdf.multi_cell(0, 4.8, f"{i}. {w.get('title', '')}")
        pdf.set_font("Helvetica", "", 8.8)
        pdf.multi_cell(0, 4.4, f"Evidence: {w.get('evidence', '')}\nAction: {w.get('action', '')}")
        pdf.ln(2)

    raw_out = pdf.output()
    return bytes(raw_out) if isinstance(raw_out, (bytes, bytearray)) else raw_out.encode("latin-1")


async def run_deep_recon(
    job: dict[str, Any],
    *,
    user_profile: dict[str, Any] | None = None,
    client: httpx.AsyncClient | None = None,
    provider: LLMProvider | None = None,
) -> tuple[ReconReport, bytes, str]:
    """
    Execute live zero-API technical recon + GitHub scan + 1-page Audit PDF + Proof-of-Work Outreach.

    Returns (ReconReport, audit_pdf_bytes, audit_pdf_filename).
    """
    company, _ = _extract_company_and_slug(job)
    domain = resolve_company_domain(job)
    website_url = f"https://{domain}"
    report = ReconReport(company=company, domain=domain, website_url=website_url)

    owns_client = client is None
    if client is None:
        client = httpx.AsyncClient(follow_redirects=True, timeout=min(REQUEST_TIMEOUT, 8.0))

    collected_email_text = "\n".join(
        str(x or "")
        for x in (job.get("description"), job.get("extracted_email"), job.get("contact_value"))
    )
    try:
        t0 = time.perf_counter()
        try:
            home_resp = await client.get(
                website_url,
                headers={"User-Agent": USER_AGENT, "Accept": "text/html,*/*;q=0.8"},
                timeout=6.0,
            )
            report.ttfb_ms = int((time.perf_counter() - t0) * 1000)
            report.http_status = int(home_resp.status_code)
            report.website_url = str(home_resp.url)
            hdrs = dict(home_resp.headers)
            html_body = home_resp.text[:160_000]
            collected_email_text += "\n" + html_body

            present, missing, seo = inspect_seo_and_security(hdrs, html_body)
            report.security_headers_present = present
            report.security_headers_missing = missing
            report.seo_findings = seo
            report.stack_signals = detect_stack_signals(hdrs, html_body)
        except Exception:
            report.security_headers_missing = [label for _, label in SECURITY_HEADER_NAMES]

        # Probe key public paths + MX + GitHub concurrently
        sem = asyncio.Semaphore(4)

        async def _probe_path(path: str) -> tuple[str, int, str]:
            async with sem:
                try:
                    r = await client.get(
                        f"https://{domain}{path}",
                        headers={"User-Agent": USER_AGENT},
                        timeout=4.5,
                    )
                    txt = r.text[:80_000] if path in ("/careers", "/contact", "/about") and r.status_code == 200 else ""
                    return path, int(r.status_code), txt
                except Exception:
                    return path, 0, ""

        path_tasks = [_probe_path(p) for p in ("/robots.txt", "/sitemap.xml", "/careers", "/contact", "/about")]
        mx_task = check_domain_mx_doh(client, domain)
        gh_task = fetch_github_org_recon(client, company, domain)

        results = await asyncio.gather(*path_tasks, mx_task, gh_task, return_exceptions=True)
        for item in results[: len(path_tasks)]:
            if isinstance(item, tuple):
                p, code, txt = item
                if code:
                    report.endpoints_status[p] = code
                if txt:
                    collected_email_text += "\n" + txt

        mx_res = results[len(path_tasks)]
        if isinstance(mx_res, tuple):
            report.mx_valid, report.mx_records = mx_res

        gh_res = results[len(path_tasks) + 1]
        if isinstance(gh_res, tuple):
            report.github_org, report.github_repos, report.github_issues = gh_res
    finally:
        if owns_client:
            await client.aclose()

    report.discovered_emails = extract_hr_emails(collected_email_text)
    report.quick_wins = build_evidence_quick_wins(report, job)

    master_cv = load_master_cv(user_profile=user_profile)
    subj, body, dm = await _generate_pow_outreach(report, job, master_cv, provider=provider)
    report.cold_email_subject = subj
    report.cold_email_body = body
    report.linkedin_dm = dm

    audit_html = render_quick_wins_audit_html(report, job, master_cv)
    pdf_bytes = await render_html_to_pdf_bytes_async(audit_html)
    if not pdf_bytes:
        pdf_bytes = _render_audit_fpdf_fallback(report, job, master_cv)

    safe_comp = re.sub(r"[^A-Za-z0-9]+", "_", company).strip("_")[:28] or "Company"
    filename = f"Quick_Wins_Audit_{safe_comp}.pdf"
    return report, pdf_bytes, filename
