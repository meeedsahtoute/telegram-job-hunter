"""Local pre-filtering, GitHub Models evaluation, and pure Python fallback."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any

import requests

from config import (
    AI_PACE_SECONDS,
    CANDIDATE_PROFILE,
    GITHUB_MODELS_ENDPOINT,
    GITHUB_MODELS_MODEL,
    MAX_AI_EVALUATIONS,
    MIN_ALERT_SCORE,
    REQUEST_TIMEOUT,
)

INCLUDE_KEYWORDS_RE = re.compile(
    r"\b("
    r"web\s*dev(?:eloper|elopment)?|web\s*app|website|frontend|front-end|backend|back-end|"
    r"full[\s-]?stack|react(?:\.?js)?|next(?:\.?js)?|laravel|php|python|"
    r"tailwind(?:\s*css)?|typescript|javascript|html|css|mysql|prisma|"
    r"landing\s*page|bug\s*fix(?:es)?|fix\s+(?:a\s+)?bug|responsive|"
    r"scrap(?:e|er|ing)|automation|api\s*integration|rest\s*api|"
    r"junior\s+(?:software\s+)?dev(?:eloper)?|entry[\s-]?level|"
    r"freelance\s+(?:web|software|dev(?:eloper)?|engineer|react|next|python|php|laravel)|"
    r"rust|script(?:ing)?|ui\s*fix"
    r")\b",
    re.IGNORECASE,
)

EXCLUDE_SENIOR_RE = re.compile(
    r"\b("
    r"senior|sr\.?|staff\s+(?:software\s+)?engineer|principal\s+(?:software\s+)?engineer|"
    r"principal\s+developer|(?:tech|team|qa|engineering)\s+lead|"
    r"lead\s+(?:software\s+|full[\s-]?stack\s+|front[\s-]?end\s+|back[\s-]?end\s+)?(?:engineer|developer)|"
    r"architect|director\s+of\s+engineering|vp\s+of\s+engineering|head\s+of\s+engineering|"
    r"copywriter|content\s+writer|freelance\s+writer|content\s+reviewer|"
    r"talent\s+operations|onboarding\s+coordinator|office\s+assistant|"
    r"customer\s+service|produktspezialist"
    r")\b",
    re.IGNORECASE,
)

EXCLUDE_YEARS_RE = re.compile(
    r"\b(?:[5-9]|1[0-9])\+?\s*(?:years?|yrs?)\s+(?:of\s+)?(?:experience|exp)?\b",
    re.IGNORECASE,
)

EXCLUDE_US_ONLY_RE = re.compile(
    r"\b("
    r"u\.?s\.?\s*citizens?\s*only|must\s+be\s+a\s+u\.?s\.?\s*citizen|"
    r"us\s+citizenship\s+required|security\s+clearance(?:\s+required)?|"
    r"us[\s-]*only\s+(?:candidates|residents|applicants)|"
    r"must\s+reside\s+in\s+the\s+(?:us|u\.s\.|united\s+states)|"
    r"authorized\s+to\s+work\s+in\s+the\s+(?:us|u\.s\.|united\s+states)\s+(?:only|without)"
    r")\b",
    re.IGNORECASE,
)

CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)

BUDGET_LINE_RE = re.compile(
    r"(?:Salary(?:\s+range)?|Budget|Compensation)\s*:\s*([^\n]+)",
    re.IGNORECASE,
)
MONEY_RE = re.compile(
    r"(?:[\$€£]\s?\d[\d,]*(?:\.\d+)?\s*[kK]?(?:\s*[-–to]+\s*[\$€£]?\s?\d[\d,]*(?:\.\d+)?\s*[kK]?)?"
    r"(?:\s*/\s*(?:hr|hour|mo|month|year|yr))?)",
    re.IGNORECASE,
)

FRENCH_HINT_RE = re.compile(
    r"\b(recherche|développeur|developpeur|besoin\s+d['’]|site\s+web|création|"
    r"bonjour|avec\s+expérience|pour\s+notre|télétravail|compétences|temps\s+plein)\b",
    re.IGNORECASE,
)

FLAGSHIP_RE = re.compile(r"\b(rust|gpui|android\s+tv|streaming)\b", re.IGNORECASE)

NON_CORE_STACK_RE = re.compile(
    r"\b(c\+\+|c#|golang|databricks|sap\b|salesforce|ruby\s+on\s+rails|rails|swift|kotlin|"
    r"embedded|firmware|wordpress\s+theme)\b",
    re.IGNORECASE,
)

STACK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Next.js", re.compile(r"\bnext\.?js\b", re.IGNORECASE)),
    ("React", re.compile(r"\breact(?:\.?js)?\b", re.IGNORECASE)),
    ("TypeScript", re.compile(r"\btypescript\b", re.IGNORECASE)),
    ("JavaScript", re.compile(r"\bjavascript\b|\bjs\b", re.IGNORECASE)),
    ("Tailwind CSS", re.compile(r"\btailwind(?:\s*css)?\b", re.IGNORECASE)),
    ("HTML/CSS", re.compile(r"\bhtml\b|\bcss\b", re.IGNORECASE)),
    ("Laravel", re.compile(r"\blaravel\b", re.IGNORECASE)),
    ("PHP", re.compile(r"\bphp\b", re.IGNORECASE)),
    ("MySQL", re.compile(r"\bmysql\b", re.IGNORECASE)),
    ("Prisma", re.compile(r"\bprisma\b", re.IGNORECASE)),
    ("Python", re.compile(r"\bpython\b", re.IGNORECASE)),
    ("Rust", re.compile(r"\brust\b", re.IGNORECASE)),
)


def passes_keyword_prefilter(job: dict[str, str]) -> bool:
    """Fast local filter to keep relevant dev gigs/junior roles and drop obvious mismatches."""
    title = job.get("title", "")
    description = job.get("description", "")
    combined = f"{title}\n{description}"

    if EXCLUDE_SENIOR_RE.search(title):
        return False
    if EXCLUDE_YEARS_RE.search(combined):
        return False
    if EXCLUDE_US_ONLY_RE.search(combined):
        return False

    return bool(INCLUDE_KEYWORDS_RE.search(combined))


def _build_prompt(job: dict[str, str]) -> str:
    profile = CANDIDATE_PROFILE
    stack_str = ", ".join(profile["core_stack"])
    target_str = "; ".join(profile["target_work"])

    return (
        "You are evaluating a freelance gig or remote developer job posting for a candidate.\n\n"
        "CANDIDATE PROFILE:\n"
        f"- Name: {profile['name']}\n"
        f"- Portfolio: {profile['portfolio']}\n"
        f"- GitHub: {profile['github']}\n"
        f"- Flagship project (mention ONLY if relevant to Rust, desktop UI, streaming, or Android TV): {profile['flagship_project']}\n"
        f"- Core stack: {stack_str}\n"
        f"- Target work: {target_str}\n\n"
        "JOB LISTING:\n"
        f"- Source: {job.get('source', '')}\n"
        f"- Title: {job.get('title', '')}\n"
        f"- URL: {job.get('url', '')}\n"
        f"- Description:\n{job.get('description', '')}\n\n"
        "EVALUATION & OUTPUT INSTRUCTIONS:\n"
        "Return ONLY valid JSON with these exact keys:\n"
        "{\n"
        '  "is_match": boolean,\n'
        '  "score": integer from 1 to 10,\n'
        '  "budget": string (extracted budget/rate/salary or "Not specified"),\n'
        '  "darija_summary": string (1-2 short, natural Moroccan Darija sentences explaining what the client wants),\n'
        '  "pitch": string\n'
        "}\n\n"
        "SCORING RULES:\n"
        "- Set is_match=true when score >= 7, and is_match=false when score < 7.\n"
        "- Score 8-10: Strong match for freelance quick fix ($40-$500+), landing page, responsive UI, API integration, Python script/scraper, Laravel/Next.js/React/Tailwind build, or remote junior/freelance dev role.\n"
        "- Score 5-7: Partial match or unclear scope.\n"
        "- Score 1-4 (is_match=false): Requires 5+ years seniority, strict US-only residency/citizenship, unrelated tech stack (e.g. C++ embedded, SAP, Salesforce), or is a [For Hire]/spam/course post.\n\n"
        "PITCH RULES:\n"
        "- Max 85 words.\n"
        "- Written in the SAME language as the job post (English or French).\n"
        "- Natural, direct, human-sounding developer tone. ZERO AI cliches (never say 'I hope this finds you well', 'thrilled to apply', 'look no further', 'leverage', or 'delve').\n"
        "- Address the client's specific problem or deliverable directly.\n"
        f"- Include the portfolio link: {profile['portfolio']}\n"
    )


def _strip_json_fences(raw_text: str) -> dict[str, Any]:
    """Extract and parse JSON object even if wrapped in markdown fences or extra text."""
    text = raw_text.strip()
    text = CODE_FENCE_RE.sub("", text).strip()

    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        candidate = text[start : end + 1]
        parsed = json.loads(candidate)
        if isinstance(parsed, dict):
            return parsed

    raise ValueError("Model response did not contain a valid JSON object.")


def _normalize_ai_result(data: dict[str, Any]) -> dict[str, Any]:
    raw_score = data.get("score", 1)
    try:
        score = max(1, min(10, int(raw_score)))
    except (TypeError, ValueError):
        score = 1

    budget = str(data.get("budget") or "Not specified").strip() or "Not specified"
    darija = str(data.get("darija_summary") or "").strip()
    pitch = str(data.get("pitch") or "").strip()
    is_match = bool(data.get("is_match", score >= MIN_ALERT_SCORE))

    return {
        "is_match": is_match,
        "score": score,
        "budget": budget,
        "darija_summary": darija,
        "pitch": pitch,
    }


def _extract_budget(text: str) -> str:
    line_match = BUDGET_LINE_RE.search(text)
    if line_match:
        candidate = line_match.group(1).strip()
        if candidate and candidate.lower() not in {
            "to be discussed",
            "to be agreed",
            "tbd",
            "n/a",
            "none",
        }:
            return candidate[:80]

    money_match = MONEY_RE.search(text)
    if money_match:
        return money_match.group(0).strip()

    return "Not specified"


def _detect_work_focus(combined_lower: str) -> tuple[str, str]:
    """Return (english_focus, darija_focus) describing the job's core deliverable."""
    if any(k in combined_lower for k in ("landing page", "responsive", "css", "ui fix", "tailwind")):
        return (
            "building a clean, responsive UI and landing page",
            "tqwiyya o tslah dyal UI/landing page responsive",
        )
    if any(k in combined_lower for k in ("bug", "fix", "issue", "error", "debug")):
        return (
            "tracking down and fixing the bugs",
            "tslah dyal chi bugs o mochkilat f l-code",
        )
    if any(k in combined_lower for k in ("scrap", "automation", "script", "bot")):
        return (
            "writing a reliable Python automation/scraping script",
            "script dyal Python l-scraping wla automation",
        )
    if any(k in combined_lower for k in ("api", "integration", "webhook", "backend", "laravel", "mysql")):
        return (
            "handling the backend logic and API integration",
            "khdma f l-backend o integration dyal l-API",
        )
    return (
        "shipping the web features cleanly from frontend to backend",
        "tqwiyya dyal web app wla features jdad",
    )


def _evaluate_locally(job: dict[str, str]) -> dict[str, Any]:
    """Pure Python keyword scorer + dynamic pitch & Darija summary fallback."""
    title = job.get("title", "")
    description = job.get("description", "")
    source = job.get("source", "")
    combined = f"{title}\n{description}"
    combined_lower = combined.lower()

    matched_stack = [name for name, pattern in STACK_PATTERNS if pattern.search(combined)]
    budget = _extract_budget(combined)

    score = 5
    score += min(3, len(matched_stack))
    if any(k in source.lower() for k in ("reddit", "forhire", "slavelabour")):
        score += 1
    if any(
        k in combined_lower
        for k in (
            "freelance",
            "contract",
            "quick fix",
            "bug fix",
            "landing page",
            "scraping",
            "automation",
            "junior",
            "entry-level",
            "entry level",
            "full-stack",
            "fullstack",
        )
    ):
        score += 1
    if budget != "Not specified":
        score += 1

    if NON_CORE_STACK_RE.search(combined) and len(matched_stack) <= 1:
        score -= 2
    if any(k in title.lower() for k in ("director", "vp ", "principal", "staff ")):
        score -= 3

    score = max(1, min(10, score))
    is_match = score >= MIN_ALERT_SCORE

    stack_label = ", ".join(matched_stack[:3]) if matched_stack else "Next.js, React, Python, and Laravel"
    en_focus, darija_focus = _detect_work_focus(combined_lower)
    portfolio = CANDIDATE_PROFILE["portfolio"]

    flagship_note_en = ""
    flagship_note_fr = ""
    if FLAGSHIP_RE.search(combined):
        flagship_note_en = " I also built M-Assahtout-TV in Rust/GPUI + Android TV."
        flagship_note_fr = " J'ai aussi développé M-Assahtout-TV en Rust/GPUI et Android TV."

    is_french = len(FRENCH_HINT_RE.findall(combined)) >= 2
    clean_title = title.split(" - ")[0].strip()[:70] or "your project"

    if is_french:
        pitch = (
            f"Bonjour, je suis Mohammed, développeur full-stack ({stack_label}). "
            f"Votre annonce pour \"{clean_title}\" correspond exactement à ce que je fais au quotidien.{flagship_note_fr} "
            f"Je peux m'en charger rapidement avec un code propre et prêt pour la production. "
            f"Voici mon portfolio : {portfolio} — dispo pour en discuter quand vous voulez."
        )
    else:
        pitch = (
            f"Hi! I'm Mohammed, a full-stack developer working daily with {stack_label}. "
            f"I read your post for \"{clean_title}\" and can help by {en_focus} cleanly and quickly.{flagship_note_en} "
            f"You can see my recent work here: {portfolio}. Happy to jump in right away if you'd like to share the details."
        )

    budget_darija = f" (Budget: {budget})" if budget != "Not specified" else ""
    darija_summary = (
        f"Had l-poste f {source or 'remote'} kayqelleb 3la developer f {stack_label} "
        f"bach ydir {darija_focus}{budget_darija}."
    )

    return {
        "is_match": is_match,
        "score": score,
        "budget": budget,
        "darija_summary": darija_summary,
        "pitch": pitch,
    }


def _call_github_models(prompt: str, token: str) -> dict[str, Any]:
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "Accept": "application/vnd.github+json",
    }
    payload = {
        "model": GITHUB_MODELS_MODEL,
        "messages": [
            {
                "role": "system",
                "content": (
                    "You evaluate freelance and developer job postings for a candidate. "
                    "Return ONLY a valid JSON object matching the requested schema."
                ),
            },
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.3,
        "response_format": {"type": "json_object"},
    }

    resp = requests.post(
        GITHUB_MODELS_ENDPOINT,
        headers=headers,
        json=payload,
        timeout=REQUEST_TIMEOUT,
    )
    resp.raise_for_status()
    body = resp.json()

    choices = body.get("choices") or []
    if not choices:
        raise ValueError("No choices returned by GitHub Models.")

    content = str(choices[0].get("message", {}).get("content") or "").strip()
    if not content:
        raise ValueError("Empty content returned by GitHub Models.")

    parsed = _strip_json_fences(content)
    return _normalize_ai_result(parsed)


def evaluate_job(job: dict[str, str], github_token: str | None = None) -> tuple[dict[str, Any], str]:
    """Evaluate one job via GitHub Models, falling back to local Python scoring."""
    token = (github_token if github_token is not None else os.getenv("GITHUB_TOKEN", "")).strip()
    if not token:
        return _evaluate_locally(job), "local-fallback"

    try:
        prompt = _build_prompt(job)
        return _call_github_models(prompt, token), GITHUB_MODELS_MODEL
    except Exception as exc:
        print(
            f"[WARN] GitHub Models failed for '{job.get('title', '')[:60]}' ({exc}); "
            "using local fallback."
        )
        return _evaluate_locally(job), "local-fallback"


def evaluate_jobs(
    jobs: list[dict[str, str]], github_token: str | None = None
) -> tuple[list[dict[str, Any]], list[str]]:
    """Evaluate up to MAX_AI_EVALUATIONS jobs and return (results, evaluated_ids)."""
    token = (github_token if github_token is not None else os.getenv("GITHUB_TOKEN", "")).strip()
    if not token:
        print("[INFO] GITHUB_TOKEN not set; using local Python scorer & pitch fallback.")

    results: list[dict[str, Any]] = []
    evaluated_ids: list[str] = []
    batch = jobs[:MAX_AI_EVALUATIONS]
    ai_rate_limited = False

    for idx, job in enumerate(batch):
        use_token = "" if ai_rate_limited else token
        if idx > 0 and use_token:
            time.sleep(AI_PACE_SECONDS)

        evaluated_ids.append(job["id"])
        if not use_token:
            evaluation = _evaluate_locally(job)
            engine = "local-fallback"
        else:
            try:
                evaluation = _call_github_models(_build_prompt(job), use_token)
                engine = GITHUB_MODELS_MODEL
            except requests.HTTPError as exc:
                status = exc.response.status_code if exc.response is not None else None
                if status in (401, 403, 429):
                    ai_rate_limited = True
                print(
                    f"[WARN] GitHub Models HTTP error for '{job.get('title', '')[:60]}' ({exc}); "
                    "falling back to local evaluator."
                )
                evaluation = _evaluate_locally(job)
                engine = "local-fallback"
            except Exception as exc:
                print(
                    f"[WARN] GitHub Models failed for '{job.get('title', '')[:60]}' ({exc}); "
                    "falling back to local evaluator."
                )
                evaluation = _evaluate_locally(job)
                engine = "local-fallback"

        results.append({"job": job, "evaluation": evaluation, "engine": engine})

    return results, evaluated_ids
