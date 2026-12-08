"""Real AI Analyzer & Hyper-Personalized Pitch Engine (Gemini / Groq / GitHub Models)."""

from __future__ import annotations

import asyncio
import json
import os
import re
from typing import Any

import httpx

from config import (
    AI_PACE_SECONDS,
    CANDIDATE_PROFILE,
    GEMINI_ENDPOINT_TEMPLATE,
    GEMINI_MODEL,
    GITHUB_MODELS_ENDPOINT,
    GITHUB_MODELS_MODEL,
    GROQ_ENDPOINT,
    GROQ_MODEL,
    MAX_AI_EVALUATIONS,
    MIN_MATCH_SCORE,
    REQUEST_TIMEOUT,
)
from core.filters import PAYWALL_PHRASES_RE, has_blacklisted_role, is_geo_locked
from sources.models import JobListing, extract_email

CODE_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)
NON_DEV_BODY_RE = re.compile(
    r"\b(looking\s+for\s+a\s+(?:recruiter|sales\s+rep|account\s+executive|"
    r"marketing\s+specialist|virtual\s+assistant|customer\s+support))\b",
    re.IGNORECASE,
)

STACK_EXTRACT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Next.js", re.compile(r"\bnext\.?js\b", re.IGNORECASE)),
    ("React", re.compile(r"\breact(?:\.?js)?\b", re.IGNORECASE)),
    ("TypeScript", re.compile(r"\btypescript\b", re.IGNORECASE)),
    ("JavaScript", re.compile(r"\bjavascript\b|\bjs\b", re.IGNORECASE)),
    ("Laravel", re.compile(r"\blaravel\b", re.IGNORECASE)),
    ("PHP", re.compile(r"\bphp\b", re.IGNORECASE)),
    ("MySQL", re.compile(r"\bmysql\b", re.IGNORECASE)),
    ("Python", re.compile(r"\bpython\b", re.IGNORECASE)),
    ("Tailwind CSS", re.compile(r"\btailwind(?:\s*css)?\b", re.IGNORECASE)),
    ("Rust", re.compile(r"\brust\b", re.IGNORECASE)),
    ("Kotlin", re.compile(r"\bkotlin\b", re.IGNORECASE)),
    ("Android TV", re.compile(r"\bandroid\s+tv\b", re.IGNORECASE)),
    ("WebGL", re.compile(r"\bwebgl\b|\bglsl\b", re.IGNORECASE)),
    ("Automation", re.compile(r"\bautomation\b|\bscrap(?:ing|er)\b|\bbot\b", re.IGNORECASE)),
)

VALID_CONTACT_METHODS = frozenset(
    {"email", "reddit_dm", "direct_apply", "github_issue"}
)


def _strip_json_fences(raw_text: str) -> dict[str, Any]:
    text = CODE_FENCE_RE.sub("", raw_text.strip()).strip()
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end > start:
        parsed = json.loads(text[start : end + 1])
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("LLM output did not contain a valid JSON object.")


def _build_prompt(job: JobListing) -> str:
    profile = CANDIDATE_PROFILE
    stack_str = ", ".join(profile["core_stack"])
    target_str = "; ".join(profile["target_work"])

    return (
        "You are an elite technical career agent evaluating a freelance gig, paid bounty, "
        "or remote developer job for Mohammed Assahtout.\n\n"
        "CANDIDATE PROFILE:\n"
        f"- Name: {profile['name']}\n"
        f"- Portfolio: {profile['portfolio']}\n"
        f"- GitHub: {profile['github']}\n"
        f"- Flagship Project (reference ONLY when Rust, Kotlin, Android TV, desktop/media apps, or WebGL are relevant): {profile['flagship_project']}\n"
        f"- Core Stack: {stack_str}\n"
        f"- Target Work: {target_str}\n\n"
        "JOB LISTING:\n"
        f"- Source: {job.source}\n"
        f"- Title: {job.title}\n"
        f"- Listing URL: {job.url}\n"
        f"- Default Contact Method: {job.contact_method}\n"
        f"- Regex Extracted Email: {job.extracted_email or 'None'}\n"
        f"- Extracted Budget: {job.budget}\n"
        f"- Full Description:\n{job.description}\n\n"
        "REQUIRED STRICT JSON OUTPUT (no markdown, no extra keys):\n"
        "{\n"
        '  "is_valid_dev_job": boolean,\n'
        '  "is_free_direct_contact": boolean,\n'
        '  "is_worldwide_or_remote_friendly": boolean,\n'
        '  "match_score": integer (0 to 100),\n'
        '  "contact_method": "email" | "reddit_dm" | "direct_apply" | "github_issue",\n'
        '  "extracted_email": string or null,\n'
        '  "darija_summary": string,\n'
        '  "custom_pitch": string\n'
        "}\n\n"
        "STRICT RULES:\n"
        "1. Set is_valid_dev_job=false if this is NOT genuine coding/software engineering work "
        "(e.g., recruiting, HR, marketing, sales, customer support, video editing, or a freelancer [For Hire] post).\n"
        "2. Set is_free_direct_contact=false if applying/contacting requires paying, buying connects, "
        "or using Upwork/Freelancer/Fiverr/Toptal/FlexJobs/Bark/Thumbtack/Guru.\n"
        "3. Set is_worldwide_or_remote_friendly=false if locked to US-only, UK-only, W2-only, or security clearance.\n"
        "4. match_score (0-100): Score >= 75 ONLY when it genuinely matches Mohammed's stack and is free direct-contact remote/freelance work.\n"
        "5. darija_summary: Exactly 2 crisp lines in natural Moroccan Darija summarizing the ACTUAL real task, tech stack, and budget/rate if mentioned.\n"
        "6. custom_pitch: 4-5 short, human, high-converting sentences tailored directly to the client's ACTUAL problem and tech stack. "
        f"Mention {profile['portfolio']} (and M-Assahtout-TV ONLY if relevant). ZERO robotic AI fluff or generic templates.\n"
    )


def _normalize_ai_result(
    data: dict[str, Any], job: JobListing
) -> dict[str, Any]:
    is_valid_dev = bool(data.get("is_valid_dev_job", False))
    is_free_direct = bool(data.get("is_free_direct_contact", False))
    is_remote_ok = bool(data.get("is_worldwide_or_remote_friendly", False))

    try:
        score = max(0, min(100, int(data.get("match_score", 0))))
    except (TypeError, ValueError):
        score = 0

    contact_method = str(data.get("contact_method") or job.contact_method).strip()
    if contact_method not in VALID_CONTACT_METHODS:
        contact_method = job.contact_method

    raw_email = data.get("extracted_email")
    ai_email = str(raw_email).strip() if isinstance(raw_email, str) and raw_email.strip() else None
    final_email = ai_email or job.extracted_email or extract_email(job.description)
    if final_email and contact_method == "direct_apply":
        contact_method = "email"

    darija = str(data.get("darija_summary") or "").strip()
    pitch = str(data.get("custom_pitch") or "").strip()

    passed_threshold = (
        is_valid_dev
        and is_free_direct
        and is_remote_ok
        and score >= MIN_MATCH_SCORE
        and bool(pitch)
    )

    return {
        "is_valid_dev_job": is_valid_dev,
        "is_free_direct_contact": is_free_direct,
        "is_worldwide_or_remote_friendly": is_remote_ok,
        "match_score": score,
        "contact_method": contact_method,
        "extracted_email": final_email,
        "budget": job.budget,
        "darija_summary": darija,
        "custom_pitch": pitch,
        "should_alert": passed_threshold,
    }


async def _call_gemini(
    client: httpx.AsyncClient, prompt: str, api_key: str
) -> dict[str, Any]:
    url = GEMINI_ENDPOINT_TEMPLATE.format(model=GEMINI_MODEL)
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.25,
            "responseMimeType": "application/json",
        },
    }
    resp = await client.post(
        url,
        params={"key": api_key},
        json=payload,
        timeout=REQUEST_TIMEOUT,
    )
    resp.raise_for_status()
    body = resp.json()
    candidates = body.get("candidates") or []
    if not candidates:
        raise ValueError("Gemini returned no candidates.")
    parts = candidates[0].get("content", {}).get("parts") or []
    text = "".join(str(p.get("text") or "") for p in parts).strip()
    if not text:
        raise ValueError("Gemini returned empty text.")
    return _strip_json_fences(text)


async def _call_openai_compat(
    client: httpx.AsyncClient,
    endpoint: str,
    model: str,
    token: str,
    prompt: str,
    extra_headers: dict[str, str] | None = None,
) -> dict[str, Any]:
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }
    if extra_headers:
        headers.update(extra_headers)
    payload = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": "You evaluate developer jobs and output strictly valid JSON only.",
            },
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.25,
        "response_format": {"type": "json_object"},
    }
    resp = await client.post(
        endpoint, headers=headers, json=payload, timeout=REQUEST_TIMEOUT
    )
    resp.raise_for_status()
    choices = resp.json().get("choices") or []
    if not choices:
        raise ValueError(f"{model} returned no choices.")
    content = str(choices[0].get("message", {}).get("content") or "").strip()
    if not content:
        raise ValueError(f"{model} returned empty content.")
    return _strip_json_fences(content)


def _extract_relevant_snippet(description: str) -> str:
    """Pull a concise factual line from the real job description without template fluff."""
    for line in description.splitlines():
        clean = line.strip(" -•*\t")
        if len(clean) < 28:
            continue
        if clean.lower().startswith(("company:", "location:", "locations:", "tags:", "salary:", "region:")):
            continue
        if len(clean) > 155:
            clean = clean[:155].rsplit(" ", 1)[0]
        return clean.rstrip(".,;:")
    return ""


def _fallback_evaluate_strict(job: JobListing) -> dict[str, Any]:
    """
    Deterministic fallback used only if no LLM API key is configured or API calls fail.
    Strictly rejects non-dev/paywalled/geo-locked listings and refuses to fabricate
    unrelated scraping pitches.
    """
    combined = f"{job.title}\n{job.description}"
    if (
        has_blacklisted_role(job.title)
        or NON_DEV_BODY_RE.search(combined)
        or is_geo_locked(job)
        or PAYWALL_PHRASES_RE.search(combined)
    ):
        return {
            "is_valid_dev_job": False,
            "is_free_direct_contact": False,
            "is_worldwide_or_remote_friendly": False,
            "match_score": 0,
            "contact_method": job.contact_method,
            "extracted_email": job.extracted_email,
            "budget": job.budget,
            "darija_summary": "",
            "custom_pitch": "",
            "should_alert": False,
        }

    matched_stack = [
        name for name, pattern in STACK_EXTRACT_PATTERNS if pattern.search(combined)
    ]

    score = 48
    score += min(36, len(matched_stack) * 12)
    if job.contact_method in ("reddit_dm", "email", "github_issue"):
        score += 12
    if job.budget != "Not specified":
        score += 8
    if any(
        k in combined.lower()
        for k in ("freelance", "bounty", "contract", "remote", "worldwide", "full-stack", "fullstack")
    ):
        score += 6

    if any(k in job.title.lower() for k in ("senior", "sr.", "staff ", "principal ", "director")):
        score -= 15

    score = max(0, min(100, score))
    is_valid_dev = len(matched_stack) >= 1
    should_alert = is_valid_dev and score >= MIN_MATCH_SCORE

    if not should_alert:
        return {
            "is_valid_dev_job": is_valid_dev,
            "is_free_direct_contact": True,
            "is_worldwide_or_remote_friendly": True,
            "match_score": score,
            "contact_method": job.contact_method,
            "extracted_email": job.extracted_email,
            "budget": job.budget,
            "darija_summary": "",
            "custom_pitch": "",
            "should_alert": False,
        }

    stack_str = ", ".join(matched_stack[:4])
    snippet = _extract_relevant_snippet(job.description)
    clean_title = re.sub(r"^\s*\[[^\]]+\]\s*", "", job.title).split(" - ")[0].strip()[:80]
    portfolio = CANDIDATE_PROFILE["portfolio"]

    wants_native_or_webgl = any(
        s in matched_stack for s in ("Rust", "Kotlin", "Android TV", "WebGL")
    )
    project_ref = (
        f" You can also check my Rust + Kotlin Android TV app M-Assahtout-TV and portfolio at {portfolio}."
        if wants_native_or_webgl
        else f" You can review my recent work at {portfolio}."
    )

    task_sentence = (
        f"Your post mentions {snippet}."
        if snippet
        else f"I read through your listing for {clean_title}."
    )
    custom_pitch = (
        f"Hi — I'm Mohammed, a full-stack developer working with {stack_str}. "
        f"{task_sentence} "
        f"I can step in immediately to ship clean, production-ready code for {clean_title}.{project_ref} "
        "Happy to share a concrete implementation plan if you'd like to discuss scope."
    )

    budget_line = f"Budget / Rate: {job.budget}" if job.budget != "Not specified" else "Budget ma mdkourch f l-annonce"
    darija_summary = (
        f"Post f {job.source} kaytlab developer f {stack_str} 3la: {clean_title}.\n"
        f"{budget_line} — contact mobachir ({job.contact_method})."
    )

    return {
        "is_valid_dev_job": True,
        "is_free_direct_contact": True,
        "is_worldwide_or_remote_friendly": True,
        "match_score": score,
        "contact_method": job.contact_method,
        "extracted_email": job.extracted_email,
        "budget": job.budget,
        "darija_summary": darija_summary,
        "custom_pitch": custom_pitch,
        "should_alert": True,
    }


async def analyze_job(
    client: httpx.AsyncClient, job: JobListing
) -> tuple[dict[str, Any], str]:
    """Analyze a single job via Gemini -> Groq -> GitHub Models -> strict fallback."""
    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    groq_key = os.getenv("GROQ_API_KEY", "").strip()
    github_token = os.getenv("GITHUB_TOKEN", "").strip()

    prompt = _build_prompt(job)

    if gemini_key:
        try:
            raw = await _call_gemini(client, prompt, gemini_key)
            return _normalize_ai_result(raw, job), f"gemini/{GEMINI_MODEL}"
        except Exception as exc:
            print(f"[WARN] Gemini analysis failed for '{job.title[:50]}': {exc}")

    if groq_key:
        try:
            raw = await _call_openai_compat(
                client, GROQ_ENDPOINT, GROQ_MODEL, groq_key, prompt
            )
            return _normalize_ai_result(raw, job), f"groq/{GROQ_MODEL}"
        except Exception as exc:
            print(f"[WARN] Groq analysis failed for '{job.title[:50]}': {exc}")

    if github_token:
        try:
            raw = await _call_openai_compat(
                client,
                GITHUB_MODELS_ENDPOINT,
                GITHUB_MODELS_MODEL,
                github_token,
                prompt,
                extra_headers={"Accept": "application/vnd.github+json"},
            )
            return _normalize_ai_result(raw, job), GITHUB_MODELS_MODEL
        except Exception as exc:
            print(f"[WARN] GitHub Models failed for '{job.title[:50]}': {exc}")

    return _fallback_evaluate_strict(job), "local-strict-fallback"


async def analyze_jobs(
    jobs: list[JobListing], max_items: int = MAX_AI_EVALUATIONS
) -> list[dict[str, Any]]:
    """Evaluate candidate jobs cleanly with pacing and return structured analysis items."""
    batch = jobs[:max_items]
    has_llm = any(
        os.getenv(k, "").strip()
        for k in ("GEMINI_API_KEY", "GROQ_API_KEY", "GITHUB_TOKEN")
    )
    if not has_llm:
        print(
            "[INFO] No GEMINI_API_KEY / GROQ_API_KEY / GITHUB_TOKEN set; "
            "using strict local analyzer."
        )

    results: list[dict[str, Any]] = []
    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT) as client:
        for idx, job in enumerate(batch):
            if idx > 0 and has_llm:
                await asyncio.sleep(AI_PACE_SECONDS)
            analysis, engine = await analyze_job(client, job)
            results.append({"job": job, "analysis": analysis, "engine": engine})

    return results
