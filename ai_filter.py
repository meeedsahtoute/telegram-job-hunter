"""Local pre-filtering and Gemini REST API evaluation + pitch generation."""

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
    GEMINI_MODELS,
    MAX_AI_EVALUATIONS,
    REQUEST_TIMEOUT,
)

GEMINI_ENDPOINT_TEMPLATE = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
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
    r"talent\s+operations|onboarding\s+coordinator"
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
        '  "darija_summary": string (1-2 short, natural Moroccan Darija sentences in Latin or Arabic script explaining what the client wants),\n'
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

    raise ValueError("Gemini response did not contain a valid JSON object.")


def _normalize_ai_result(data: dict[str, Any]) -> dict[str, Any]:
    raw_score = data.get("score", 1)
    try:
        score = max(1, min(10, int(raw_score)))
    except (TypeError, ValueError):
        score = 1

    budget = str(data.get("budget") or "Not specified").strip() or "Not specified"
    darija = str(data.get("darija_summary") or "").strip()
    pitch = str(data.get("pitch") or "").strip()
    is_match = bool(data.get("is_match", False))

    return {
        "is_match": is_match,
        "score": score,
        "budget": budget,
        "darija_summary": darija,
        "pitch": pitch,
    }


def _call_gemini_model(model: str, prompt: str, api_key: str) -> dict[str, Any]:
    url = GEMINI_ENDPOINT_TEMPLATE.format(model=model)
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.3,
            "responseMimeType": "application/json",
        },
    }

    resp = requests.post(url, headers=headers, json=payload, timeout=REQUEST_TIMEOUT)
    resp.raise_for_status()
    body = resp.json()

    candidates = body.get("candidates") or []
    if not candidates:
        raise ValueError(f"No candidates returned by {model}")

    parts = candidates[0].get("content", {}).get("parts") or []
    text = "".join(str(part.get("text") or "") for part in parts).strip()
    if not text:
        raise ValueError(f"Empty text returned by {model}")

    parsed = _strip_json_fences(text)
    return _normalize_ai_result(parsed)


def evaluate_job(job: dict[str, str], api_key: str) -> dict[str, Any] | None:
    """Evaluate one job via Gemini REST API with automatic model fallback."""
    prompt = _build_prompt(job)
    last_error: Exception | None = None

    for model in GEMINI_MODELS:
        try:
            return _call_gemini_model(model, prompt, api_key)
        except Exception as exc:
            last_error = exc
            print(f"[WARN] Gemini model {model} failed for '{job.get('title', '')[:60]}': {exc}")

    print(f"[ERROR] All Gemini models failed for job {job.get('id')}: {last_error}")
    return None


def evaluate_jobs(
    jobs: list[dict[str, str]], api_key: str | None = None
) -> tuple[list[dict[str, Any]], list[str]]:
    """Evaluate up to MAX_AI_EVALUATIONS jobs and return (results, evaluated_ids)."""
    key = api_key or os.getenv("GEMINI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("GEMINI_API_KEY environment variable is not set.")

    results: list[dict[str, Any]] = []
    evaluated_ids: list[str] = []
    batch = jobs[:MAX_AI_EVALUATIONS]

    for idx, job in enumerate(batch):
        if idx > 0:
            time.sleep(AI_PACE_SECONDS)
        evaluated_ids.append(job["id"])
        evaluation = evaluate_job(job, key)
        if evaluation is None:
            continue
        results.append({"job": job, "evaluation": evaluation})

    return results, evaluated_ids
