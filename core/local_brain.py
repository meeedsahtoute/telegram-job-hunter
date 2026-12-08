"""Zero-API-Key Local Intelligence Engine: scoring, entity extraction, and pitch synthesis."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any

from config import DEFAULT_USER_SKILLS, MIN_MATCH_SCORE, PORTFOLIO_URL
from sources.models import JobListing, clean_text, extract_budget

PAYWALL_DOMAINS: tuple[str, ...] = (
    "upwork.com",
    "freelancer.com",
    "fiverr.com",
    "toptal.com",
    "flexjobs.com",
    "bark.com",
    "thumbtack.com",
    "guru.com",
    "peopleperhour.com",
)

PAYWALL_PHRASES_RE = re.compile(
    r"("
    r"connects\s+required|paid\s+membership|subscribe\s+to\s+apply|"
    r"upgrade\s+to\s+apply|buy\s+connects|pay\s+to\s+(?:apply|bid|contact)|"
    r"membership\s+required\s+to\s+contact|upwork\.com|freelancer\.com|fiverr\.com|"
    r"toptal\.com|flexjobs\.com|bark\.com|thumbtack\.com|guru\.com|peopleperhour\.com"
    r")",
    re.IGNORECASE,
)

ROLE_BLACKLIST_RE = re.compile(
    r"\b("
    r"recruiter|talent\s+acquisition|sales|account\s+executive|marketing|"
    r"hr|human\s+resources|customer\s+support|customer\s+service|copywriter|"
    r"video\s+editor|virtual\s+assistant|tutor|nurse|"
    r"sdr|bdr|business\s+development|bookkeeper|accountant|content\s+writer|"
    r"social\s+media\s+manager|community\s+manager|data\s+entry"
    r")\b",
    re.IGNORECASE,
)

FOR_HIRE_TITLE_RE = re.compile(
    r"\[\s*for\s*hire\s*\]|\bfor\s+hire\b|\[\s*offer(?:ing)?\s*\]",
    re.IGNORECASE,
)

GEO_LOCK_RE = re.compile(
    r"\b("
    r"u\.?s\.?\s*only|u\.?s\.?\s*citizens?\s*only|must\s+be\s+based\s+in\s+(?:the\s+)?u\.?s\.?a?|"
    r"must\s+reside\s+in\s+(?:the\s+)?(?:u\.?s\.?a?|united\s+states)|"
    r"w[\s-]?2\s*only|uk\s+only|u\.?k\.?\s*only|security\s+clearance|"
    r"us\s+citizenship\s+required|canada\s+only|eu\s+citizens?\s+only|"
    r"authorized\s+to\s+work\s+in\s+(?:the\s+)?u\.?s\.?\s+only"
    r")\b",
    re.IGNORECASE,
)

FREE_ATS_DOMAINS: tuple[str, ...] = (
    "greenhouse.io",
    "lever.co",
    "ashbyhq.com",
    "workable.com",
    "wellfound.com",
)

# Skill track clusters: (display_label, compiled_regex, weight)
SKILL_CLUSTERS: dict[str, list[tuple[str, re.Pattern[str], int]]] = {
    "nextjs_react": [
        ("Next.js", re.compile(r"\bnext\.?js\b", re.IGNORECASE), 14),
        ("React", re.compile(r"\breact(?:\.?js)?\b", re.IGNORECASE), 13),
        ("Tailwind CSS", re.compile(r"\btailwind(?:\s*css)?\b", re.IGNORECASE), 8),
        ("Frontend", re.compile(r"\b(?:front[\s-]?end|ssr|vite|redux|ui\s+engineer)\b", re.IGNORECASE), 8),
    ],
    "laravel_php": [
        ("Laravel", re.compile(r"\blaravel\b", re.IGNORECASE), 15),
        ("PHP", re.compile(r"\bphp\b", re.IGNORECASE), 12),
        ("MySQL", re.compile(r"\b(?:mysql|mariadb|postgresql|postgres|sql)\b", re.IGNORECASE), 8),
        ("Backend", re.compile(r"\b(?:back[\s-]?end|eloquent|livewire|filament)\b", re.IGNORECASE), 7),
    ],
    "python": [
        ("Python", re.compile(r"\bpython\b", re.IGNORECASE), 14),
        ("Automation / Scraping", re.compile(r"\b(?:automation|scrap(?:e|er|ing)|telegram\s+bot|playwright|selenium|beautifulsoup)\b", re.IGNORECASE), 12),
        ("FastAPI / Django", re.compile(r"\b(?:fastapi|django|flask|asyncio)\b", re.IGNORECASE), 11),
    ],
    "typescript_js": [
        ("TypeScript", re.compile(r"\btypescript\b", re.IGNORECASE), 13),
        ("JavaScript", re.compile(r"\bjavascript\b", re.IGNORECASE), 11),
        ("Node.js", re.compile(r"\b(?:node\.?js|express|nestjs)\b", re.IGNORECASE), 10),
        ("Full-Stack", re.compile(r"\b(?:full[\s-]?stack|fullstack|rest\s*api|graphql|web\s*app)\b", re.IGNORECASE), 9),
    ],
    "rust_kotlin": [
        ("Rust", re.compile(r"\brust\b", re.IGNORECASE), 15),
        ("Kotlin", re.compile(r"\bkotlin\b", re.IGNORECASE), 14),
        ("Android / TV", re.compile(r"\b(?:android\s*tv|android|exoplayer|media3)\b", re.IGNORECASE), 11),
        ("Systems / Native", re.compile(r"\b(?:systems\s+programming|native|gpui|libmpv|webgl)\b", re.IGNORECASE), 10),
    ],
    "mobile_flutter": [
        ("Flutter", re.compile(r"\b(?:flutter|dart)\b", re.IGNORECASE), 14),
        ("React Native", re.compile(r"\b(?:react\s+native|expo)\b", re.IGNORECASE), 14),
        ("Mobile", re.compile(r"\b(?:ios|android|mobile\s+app|swift)\b", re.IGNORECASE), 10),
    ],
    "data_ai": [
        ("AI / LLM", re.compile(r"\b(?:llm|rag|ai\s+agent|langchain|openai|machine\s+learning|pytorch)\b", re.IGNORECASE), 13),
        ("Data Engineering", re.compile(r"\b(?:data\s+pipeline|etl|pandas|analytics|sql|vector\s+db)\b", re.IGNORECASE), 10),
    ],
    "ui_ux": [
        ("UI/UX Design", re.compile(r"\b(?:ui/ux|ui\s+design|ux\s+design|figma|design\s+system)\b", re.IGNORECASE), 14),
        ("CSS / Motion", re.compile(r"\b(?:framer\s+motion|responsive\s+design|tailwind|css3?)\b", re.IGNORECASE), 9),
    ],
}

SENIOR_PENALTY_RE = re.compile(
    r"\b(staff|principal|director|vp\s+of|head\s+of|10\+\s*years|8\+\s*years)\b",
    re.IGNORECASE,
)

TASK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Paid Bounty", re.compile(r"\b(bounty|algora|issue|pr\s+reward)\b", re.IGNORECASE)),
    ("Automation / Bot", re.compile(r"\b(automation|bot|scrap(?:e|er|ing)|crawler|webhook|cron|script)\b", re.IGNORECASE)),
    ("Native / Mobile / TV", re.compile(r"\b(rust|kotlin|android|flutter|react\s+native|ios|desktop|player)\b", re.IGNORECASE)),
    ("Bug Fix / Feature", re.compile(r"\b(bug\s*fix|fix|debug|refactor|feature|speed\s+up|optimize)\b", re.IGNORECASE)),
    ("API / Backend", re.compile(r"\b(api|backend|back-end|database|mysql|postgres|laravel|fastapi|django)\b", re.IGNORECASE)),
    ("UI / Frontend", re.compile(r"\b(ui/ux|figma|landing\s+page|frontend|front-end|tailwind|dashboard)\b", re.IGNORECASE)),
    ("MVP / Web App", re.compile(r"\b(mvp|saas|web\s*app|next\.?js|react|full[\s-]?stack|portal)\b", re.IGNORECASE)),
)

EVERGREEN_SPAM_RE = re.compile(
    r"\b("
    r"evergreen\s+requisition|always\s+accepting\s+applications|"
    r"talent\s+pool|future\s+opportunities|ongoing\s+pipeline|"
    r"general\s+interest\s+application"
    r")\b",
    re.IGNORECASE,
)


def detect_ghost_risk(
    job: JobListing,
    age_hours: float | None,
    pool_meta: tuple[str, int] | None = None,
    now: datetime | None = None,
) -> tuple[bool, str]:
    """Flag stale (>21d), reposted (14d+), or evergreen talent-pool listings."""
    if age_hours is not None and age_hours > 21 * 24:
        return True, "Posted >21d ago"

    combined = f"{job.title}\n{job.description[:1500]}"
    if EVERGREEN_SPAM_RE.search(combined):
        return True, "Evergreen talent pool"

    if pool_meta:
        earliest_iso, seen_count = pool_meta
        earliest_dt = parse_published_datetime(earliest_iso)
        if earliest_dt and seen_count >= 2:
            ref = now or datetime.now(timezone.utc)
            span_days = (ref - earliest_dt.astimezone(timezone.utc)).total_seconds() / 86400.0
            if span_days >= 14.0:
                return True, f"Reposted over {int(span_days)}d (seen {seen_count}x)"

    return False, ""


def parse_published_datetime(published: str | None) -> datetime | None:
    """Parse ISO-8601, RFC-2822 RSS, or UNIX epoch strings into UTC datetime."""
    raw = (published or "").strip()
    if not raw:
        return None
    if raw.isdigit():
        try:
            ts = int(raw)
            if ts > 1_000_000_000_000:
                ts = ts // 1000
            return datetime.fromtimestamp(ts, tz=timezone.utc)
        except (OSError, ValueError):
            return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(raw)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def compute_freshness(published: str | None, now: datetime | None = None) -> tuple[float | None, str, int]:
    """Return (age_hours, label, freshness_boost_pts)."""
    dt = parse_published_datetime(published)
    if not dt:
        return None, "Recent", 0

    ref = now or datetime.now(timezone.utc)
    delta_secs = max(0.0, (ref - dt.astimezone(timezone.utc)).total_seconds())
    age_hours = delta_secs / 3600.0

    if delta_secs < 3600:
        mins = max(1, int(delta_secs // 60))
        label = f"{mins}m ago"
    elif age_hours < 24:
        label = f"{int(age_hours)}h ago"
    else:
        label = f"{max(1, int(age_hours // 24))}d ago"

    if age_hours < 2.0:
        boost = 15
    elif age_hours < 12.0:
        boost = 8
    else:
        boost = 0
    return age_hours, label, boost


def check_hard_nuke(job: JobListing, allow_non_dev: bool = False) -> str | None:
    """Return rejection reason if job hits a paywall, non-dev blacklist, or strict geo-lock."""
    combined_urls = f"{job.url}\n{job.apply_url}"
    combined_all = f"{combined_urls}\n{job.title}\n{job.description}"

    if any(dom in combined_all.lower() for dom in PAYWALL_DOMAINS):
        return "paywall"
    if PAYWALL_PHRASES_RE.search(combined_all):
        return "paywall"
    if FOR_HIRE_TITLE_RE.search(job.title):
        return "role_blacklist"
    if not allow_non_dev and ROLE_BLACKLIST_RE.search(job.title):
        return "role_blacklist"
    if GEO_LOCK_RE.search(f"{job.title}\n{job.description}"):
        return "geo_locked"
    return None


def detect_job_type(job: JobListing) -> str:
    source_lower = job.source.lower()
    if job.contact_method in ("github_issue", "algora_bounty") or "bounty" in source_lower or "algora" in source_lower:
        return "Paid Bounty"
    if job.contact_method == "reddit_dm" or "reddit" in source_lower:
        return "Freelance / Direct Client"
    combined = f"{job.title}\n{job.description[:600]}".lower()
    if any(k in combined for k in ("freelance", "fixed price", "part-time", "contract", "hourly", "/hr")):
        return "Contract"
    return "Full-Time Remote"


def detect_task_category(job: JobListing) -> str:
    combined = f"{job.title}\n{' '.join(job.tags)}\n{job.description[:900]}"
    for label, pattern in TASK_PATTERNS:
        if pattern.search(combined):
            return label
    return "Software Engineering"


METADATA_LABEL_RE = re.compile(
    r"(?:^|\s)(?:search\s+track|title|company|location|locations|region|posted|source|remote|"
    r"salary|tags|repository|labels|external\s+link)\s*:\s*",
    re.IGNORECASE,
)


def _strip_metadata_labels(text: str) -> str:
    """Remove synthetic scraper labels and normalize whitespace."""
    cleaned_lines: list[str] = []
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if re.match(
            r"^(?:search\s+track|title|company|location|locations|region|posted|source|remote|"
            r"salary|tags|repository|labels|external\s+link)\s*:",
            stripped,
            re.IGNORECASE,
        ):
            continue
        cleaned_lines.append(stripped)

    joined = METADATA_LABEL_RE.sub(" ", " ".join(cleaned_lines))
    return re.sub(r"\s+", " ", joined).strip()


def _extract_focus_phrase(job: JobListing) -> str | None:
    """Pull genuine client prose if present; return None when description is only title/metadata."""
    raw = clean_text(_strip_metadata_labels(job.description or ""), max_chars=220)
    if not raw or len(raw) < 35:
        return None

    clean_title = re.sub(r"^\s*\[[^\]]+\]\s*", "", job.title).strip()
    norm_raw = re.sub(r"[^a-z0-9]+", " ", raw.lower()).strip()
    norm_title = re.sub(r"[^a-z0-9]+", " ", clean_title.lower()).strip()
    if norm_raw == norm_title:
        return None
    # Detect stub descriptions like "Remote <title> role at <company> (<location>)."
    if raw.lower().startswith("remote ") and len(raw) < 120 and norm_title[:25] in norm_raw:
        return None

    sentence = re.split(r"(?<=[.!?])\s+", raw)[0].strip()
    if len(sentence) < 28 or re.sub(r"[^a-z0-9]+", " ", sentence.lower()).strip() == norm_title:
        return None
    if len(sentence) > 125:
        sentence = sentence[:122].rsplit(" ", 1)[0].rstrip(" ,;:-") + "..."
    return sentence


def _clean_role_title(job: JobListing) -> str:
    title = re.sub(r"^\s*\[[^\]]+\]\s*", "", job.title).strip()
    author = (job.author or "").strip()
    if author and title.lower().endswith(f" - {author.lower()}"):
        title = title[: -len(author) - 3].strip()
    if len(title) > 80:
        title = title[:77].rsplit(" ", 1)[0].rstrip(" ,;:-|")
    return title or "this role"


def _recipient_greeting(job: JobListing) -> str:
    author = (job.author or "").strip()
    if author and author.startswith("u/"):
        return f"Hey {author},"
    if author and len(author) <= 32 and "@" not in author:
        return f"Hi {author} team,"
    return "Hi there,"


def _build_human_pitch(
    job: JobListing,
    matched_skills: list[str],
    task_category: str,
    job_type: str,
    portfolio_url: str,
) -> str:
    greeting = _recipient_greeting(job)
    role_title = _clean_role_title(job)
    focus_phrase = _extract_focus_phrase(job)
    stack_str = ", ".join(matched_skills[:3])

    if job_type == "Paid Bounty":
        opener = (
            f"{greeting} I reviewed the {role_title} issue"
            + (f" ({stack_str})" if stack_str else "")
            + " and understand the scope."
        )
        middle = (
            f"I can submit a clean, tested PR addressing {focus_phrase.rstrip('.')}."
            if focus_phrase
            else "I can put together a clean, well-tested PR right away."
        )
    elif task_category == "Automation / Bot":
        opener = (
            f"{greeting} Your opening for {role_title} caught my eye"
            + (f" — I work extensively with {stack_str}" if stack_str else "")
            + "."
        )
        middle = (
            f"I build reliable automation and backend workflows like this, and can jump directly into {focus_phrase.rstrip('.')}."
            if focus_phrase
            else "I build reliable automation pipelines and data workflows, and can step in immediately to ship clean, production-ready code."
        )
    elif task_category == "Bug Fix / Feature":
        opener = (
            f"{greeting} I'd be glad to help with {role_title}"
            + (f" using {stack_str}" if stack_str else "")
            + "."
        )
        middle = (
            f"I can trace and ship this cleanly around {focus_phrase.rstrip('.')} without disrupting existing code."
            if focus_phrase
            else "I can trace the issue and ship clean, tested fixes without disrupting existing code."
        )
    else:
        opener = (
            f"{greeting} Your opening for a {role_title} caught my eye"
            + (f" — I work regularly with {stack_str}" if stack_str else "")
            + "."
        )
        middle = (
            f"Looking at the team's focus on {focus_phrase.rstrip('.')}, I can step in directly to deliver production code and steady progress."
            if focus_phrase
            else "I can step in directly to ship clean, production-ready features and keep communication clear and async."
        )

    closing = (
        f"You can check my recent work at {portfolio_url}. "
        "Happy to share a quick implementation note if you're still hiring."
    )
    return f"{opener} {middle} {closing}"


def _build_darija_summary(
    job: JobListing,
    matched_skills: list[str],
    freshness_label: str,
    budget: str,
    contact_method: str,
) -> str:
    stack_text = ", ".join(matched_skills[:4]) if matched_skills else "Full-Stack / Dev"
    clean_title = re.sub(r"^\s*\[[^\]]+\]\s*", "", job.title).strip()[:95]

    contact_darija = {
        "email": "Email mobachir",
        "reddit_dm": "DM f Reddit mobachir",
        "github_issue": "Bounty mobachir f GitHub",
        "algora_bounty": "Bounty mobachir f Algora",
        "direct_ats": "Apply mobachir f ATS (bla paywall)",
        "Direct ATS (Free)": "Apply mobachir f ATS (bla paywall)",
    }.get(contact_method, "Apply mobachir (100% free)")

    budget_text = f"Budget: {budget}" if budget != "Not specified" else "Budget ma mdkourch"
    line1 = f"Post ({freshness_label}) f {job.source} 3la {clean_title} — stack: {stack_text}."
    line2 = f"{budget_text} | {contact_darija}."
    return f"{line1}\n{line2}"


def score_and_analyze_job(
    job: JobListing,
    user_skills: list[str] | None = None,
    portfolio_url: str = PORTFOLIO_URL,
    min_score: int = MIN_MATCH_SCORE,
    allow_non_dev: bool = False,
    now: datetime | None = None,
    pool_meta: tuple[str, int] | None = None,
) -> dict[str, Any]:
    """
    Evaluate a JobListing locally with zero external API keys.

    Returns a rich dict containing match_score, should_alert, contact_method,
    ghost_risk, freshness_label, job_type, task_category, darija_summary, custom_pitch.
    """
    nuke_reason = check_hard_nuke(job, allow_non_dev=allow_non_dev)
    age_hours, freshness_label, freshness_boost = compute_freshness(job.published, now=now)
    budget = job.budget or extract_budget(f"{job.title}\n{job.description}") or "Not specified"

    if nuke_reason:
        return {
            "is_valid_dev_job": nuke_reason != "role_blacklist",
            "is_free_direct_contact": nuke_reason != "paywall",
            "is_worldwide_or_remote_friendly": nuke_reason != "geo_locked",
            "nuke_reason": nuke_reason,
            "match_score": 0,
            "should_alert": False,
            "contact_method": job.contact_method,
            "extracted_email": job.extracted_email,
            "budget": budget,
            "job_type": detect_job_type(job),
            "task_category": detect_task_category(job),
            "matched_skills": [],
            "age_hours": age_hours,
            "freshness_label": freshness_label,
            "ghost_risk": False,
            "ghost_reason": "",
            "darija_summary": "",
            "custom_pitch": "",
            "engine": "local-brain",
        }

    selected_tracks = [s for s in (user_skills or DEFAULT_USER_SKILLS) if s in SKILL_CLUSTERS]
    if not selected_tracks:
        selected_tracks = list(DEFAULT_USER_SKILLS)

    text_blob = f"{job.title}\n{' '.join(job.tags)}\n{job.description}"
    matched_labels: list[str] = []
    skill_score = 0

    # Primary score from user's chosen skill tracks
    for track in selected_tracks:
        for label, regex, weight in SKILL_CLUSTERS[track]:
            if regex.search(text_blob):
                if label not in matched_labels:
                    matched_labels.append(label)
                    skill_score += weight

    # Minor cross-match signal across remaining tracks so matched_skills reflects actual post text
    for track, patterns in SKILL_CLUSTERS.items():
        if track in selected_tracks:
            continue
        for label, regex, weight in patterns:
            if regex.search(text_blob):
                if label not in matched_labels:
                    matched_labels.append(label)
                    skill_score += max(3, weight // 3)

    # Cap raw skill contribution cleanly
    skill_pts = min(48, skill_score)

    # Direct-contact & ATS boost
    contact_method = "email" if job.extracted_email else job.contact_method
    apply_lower = (job.apply_url or job.url or "").lower()
    is_free_ats = contact_method in ("direct_ats", "Direct ATS (Free)") or any(
        dom in apply_lower for dom in FREE_ATS_DOMAINS
    )
    if contact_method in ("email", "reddit_dm"):
        direct_boost = 20
    elif contact_method in ("github_issue", "algora_bounty") or is_free_ats:
        if is_free_ats and contact_method == "direct_apply":
            contact_method = "Direct ATS (Free)"
        direct_boost = 10
    else:
        direct_boost = 4

    base_pts = 28 if matched_labels else 12
    budget_boost = 6 if budget != "Not specified" else 0
    senior_penalty = 15 if SENIOR_PENALTY_RE.search(job.title) else 0
    ghost_risk, ghost_reason = detect_ghost_risk(job, age_hours, pool_meta=pool_meta, now=now)
    ghost_penalty = 15 if ghost_risk else 0

    raw_score = (
        base_pts
        + skill_pts
        + freshness_boost
        + direct_boost
        + budget_boost
        - senior_penalty
        - ghost_penalty
    )
    match_score = max(0, min(99, int(raw_score)))

    # Require at least one matched skill or direct client signal so generic unrelated posts stay low
    if not matched_labels and contact_method not in ("email", "reddit_dm"):
        match_score = min(match_score, 45)

    job_type = detect_job_type(job)
    task_category = detect_task_category(job)
    darija = _build_darija_summary(job, matched_labels, freshness_label, budget, contact_method)
    pitch = _build_human_pitch(
        job, matched_labels, task_category, job_type, portfolio_url or PORTFOLIO_URL
    )

    return {
        "is_valid_dev_job": True,
        "is_free_direct_contact": True,
        "is_worldwide_or_remote_friendly": True,
        "nuke_reason": None,
        "match_score": match_score,
        "should_alert": match_score >= min_score,
        "contact_method": contact_method,
        "extracted_email": job.extracted_email,
        "budget": budget,
        "job_type": job_type,
        "task_category": task_category,
        "matched_skills": matched_labels[:5],
        "age_hours": age_hours,
        "freshness_label": freshness_label,
        "ghost_risk": ghost_risk,
        "ghost_reason": ghost_reason,
        "darija_summary": darija,
        "custom_pitch": pitch,
        "engine": "local-brain",
    }


def rank_and_analyze_jobs(
    jobs: list[JobListing],
    user_skills: list[str] | None = None,
    portfolio_url: str = PORTFOLIO_URL,
    min_score: int = MIN_MATCH_SCORE,
    max_items: int | None = None,
    ghost_history: dict[str, tuple[str, int]] | None = None,
) -> list[dict[str, Any]]:
    """Score all candidate jobs locally and sort by highest score then freshness."""
    from core.db import compute_job_fingerprint

    evaluated: list[dict[str, Any]] = []
    for job in jobs:
        fp = compute_job_fingerprint(job.author, job.title)
        pool_meta = ghost_history.get(fp) if ghost_history else None
        analysis = score_and_analyze_job(
            job,
            user_skills=user_skills,
            portfolio_url=portfolio_url,
            min_score=min_score,
            pool_meta=pool_meta,
        )
        evaluated.append(
            {
                "job": job,
                "analysis": analysis,
                "engine": "local-brain",
            }
        )

    evaluated.sort(
        key=lambda item: (
            item["analysis"]["match_score"],
            -(item["analysis"]["age_hours"] if item["analysis"]["age_hours"] is not None else 9999.0),
        ),
        reverse=True,
    )
    if max_items is not None:
        return evaluated[:max_items]
    return evaluated
