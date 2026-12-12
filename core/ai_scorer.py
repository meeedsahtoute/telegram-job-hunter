"""Fast LLM provider abstraction for AI Quick Filter, Tailor CV, and Outreach generation."""

from __future__ import annotations

import asyncio
import base64
import copy
import json
import re
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from config import (
    AI_SCORING_ENABLED,
    GEMINI_API_KEY,
    GEMINI_MODEL,
    LLM_PROVIDER,
    OPENAI_API_KEY,
    OPENAI_BASE_URL,
    OPENAI_MODEL,
    REQUEST_TIMEOUT,
)
from core.cv_profile import flatten_cv_skills, load_master_cv
from sources.models import JobListing, extract_budget

JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE | re.MULTILINE)

REMOTE_WORLDWIDE_RE = re.compile(
    r"\b(worldwide|anywhere|global|fully\s+remote|work\s+from\s+anywhere|async)\b",
    re.IGNORECASE,
)
REMOTE_EMEA_RE = re.compile(r"\b(eu|europe|emea|cet|utc[+-]?[0-3])\b", re.IGNORECASE)
REMOTE_US_ONLY_RE = re.compile(
    r"\b(u\.?s\.?\s*only|united\s+states\s+only|usa\s*only|us\s+citizens?\s+only|north\s+america\s+only)\b",
    re.IGNORECASE,
)


class LLMProvider(Protocol):
    name: str

    async def generate_json(
        self,
        prompt: str,
        *,
        system_instruction: str = "",
        response_schema: dict[str, Any] | None = None,
        timeout: float = 20.0,
    ) -> dict[str, Any] | None: ...


def _parse_json_object(raw_text: str) -> dict[str, Any] | None:
    if not raw_text:
        return None
    cleaned = JSON_FENCE_RE.sub("", raw_text.strip()).strip()
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end > start:
            try:
                parsed = json.loads(cleaned[start : end + 1])
                return parsed if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                return None
    return None


@dataclass
class GeminiFlashProvider:
    api_key: str
    model: str = GEMINI_MODEL
    name: str = "gemini-flash"

    async def generate_json(
        self,
        prompt: str,
        *,
        system_instruction: str = "",
        response_schema: dict[str, Any] | None = None,
        timeout: float = 20.0,
    ) -> dict[str, Any] | None:
        if not self.api_key:
            return None
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent?key={self.api_key}"
        )
        gen_cfg: dict[str, Any] = {
            "temperature": 0.2,
            "responseMimeType": "application/json",
        }
        if response_schema:
            gen_cfg["responseSchema"] = response_schema

        payload: dict[str, Any] = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": gen_cfg,
        }
        if system_instruction:
            payload["systemInstruction"] = {"parts": [{"text": system_instruction}]}

        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(url, json=payload)
                if resp.status_code != 200:
                    return None
                data = resp.json()
        except Exception:
            return None

        try:
            candidates = data.get("candidates") or []
            parts = ((candidates[0].get("content") or {}).get("parts")) or []
            raw_text = "".join(str(p.get("text") or "") for p in parts)
            return _parse_json_object(raw_text)
        except (IndexError, AttributeError, TypeError):
            return None

    async def generate_json_with_audio(
        self,
        prompt: str,
        audio_bytes: bytes,
        *,
        mime_type: str = "audio/ogg",
        system_instruction: str = "",
        response_schema: dict[str, Any] | None = None,
        timeout: float = 25.0,
    ) -> dict[str, Any] | None:
        """Send inline audio bytes + prompt directly to Gemini Flash multimodal API."""
        if not self.api_key or not audio_bytes:
            return None
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent?key={self.api_key}"
        )
        gen_cfg: dict[str, Any] = {
            "temperature": 0.25,
            "responseMimeType": "application/json",
        }
        if response_schema:
            gen_cfg["responseSchema"] = response_schema

        b64_audio = base64.b64encode(audio_bytes).decode("ascii")
        payload: dict[str, Any] = {
            "contents": [
                {
                    "role": "user",
                    "parts": [
                        {"inlineData": {"mimeType": mime_type, "data": b64_audio}},
                        {"text": prompt},
                    ],
                }
            ],
            "generationConfig": gen_cfg,
        }
        if system_instruction:
            payload["systemInstruction"] = {"parts": [{"text": system_instruction}]}

        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(url, json=payload)
                if resp.status_code != 200:
                    return None
                data = resp.json()
        except Exception:
            return None

        try:
            candidates = data.get("candidates") or []
            parts = ((candidates[0].get("content") or {}).get("parts")) or []
            raw_text = "".join(str(p.get("text") or "") for p in parts)
            return _parse_json_object(raw_text)
        except (IndexError, AttributeError, TypeError):
            return None


@dataclass
class OpenAICompatibleProvider:
    api_key: str
    model: str = OPENAI_MODEL
    base_url: str = OPENAI_BASE_URL
    name: str = "openai-compatible"

    async def generate_json(
        self,
        prompt: str,
        *,
        system_instruction: str = "",
        response_schema: dict[str, Any] | None = None,
        timeout: float = 20.0,
    ) -> dict[str, Any] | None:
        if not self.api_key:
            return None
        url = f"{self.base_url}/chat/completions"
        messages = []
        if system_instruction:
            messages.append({"role": "system", "content": system_instruction})
        messages.append({"role": "user", "content": prompt})
        payload = {
            "model": self.model,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": messages,
        }
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(
                    url,
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json=payload,
                )
                if resp.status_code != 200:
                    return None
                data = resp.json()
            content = data["choices"][0]["message"]["content"]
            return _parse_json_object(str(content or ""))
        except Exception:
            return None


def get_llm_provider() -> LLMProvider | None:
    """Return configured fast LLM provider, or None if no API key is set."""
    if not AI_SCORING_ENABLED:
        return None
    if LLM_PROVIDER == "openai" and OPENAI_API_KEY:
        return OpenAICompatibleProvider(api_key=OPENAI_API_KEY, model=OPENAI_MODEL, base_url=OPENAI_BASE_URL)
    if GEMINI_API_KEY:
        return GeminiFlashProvider(api_key=GEMINI_API_KEY, model=GEMINI_MODEL)
    if OPENAI_API_KEY:
        return OpenAICompatibleProvider(api_key=OPENAI_API_KEY, model=OPENAI_MODEL, base_url=OPENAI_BASE_URL)
    return None


def infer_remote_eligibility(job: JobListing | dict[str, Any]) -> str:
    """Infer remote eligibility label cleanly from job title, location, and description."""
    if isinstance(job, JobListing):
        blob = f"{job.title}\n{job.location}\n{' '.join(job.tags)}\n{job.description[:1200]}"
    else:
        blob = (
            f"{job.get('title', '')}\n{job.get('location', '')}\n"
            f"{job.get('description', '')[:1200]}"
        )
    if REMOTE_US_ONLY_RE.search(blob):
        return "US-only"
    if REMOTE_WORLDWIDE_RE.search(blob):
        return "Worldwide"
    if REMOTE_EMEA_RE.search(blob):
        return "EU/EMEA"
    if "remote" in blob.lower():
        return "Worldwide"
    return "Unclear"


def _extract_missing_skills_local(
    job: JobListing, master_cv: dict[str, Any]
) -> list[str]:
    """Identify up to 3 common skills mentioned in JD that are absent from master_cv."""
    cv_skills_lower = {s.lower() for s in flatten_cv_skills(master_cv)}
    jd_blob = f"{job.title}\n{job.description[:2000]}"
    candidate_techs = (
        ("Go", r"\b(?:golang|go\s+developer|go\s+backend)\b"),
        ("Kubernetes", r"\bkubernetes|k8s\b"),
        ("GraphQL", r"\bgraphql\b"),
        ("AWS", r"\baws\b"),
        ("Terraform", r"\bterraform\b"),
        ("Redis", r"\bredis\b"),
        ("PostgreSQL", r"\bpostgres(?:ql)?\b"),
        ("Ruby on Rails", r"\bruby\s+on\s+rails\b"),
        ("Java", r"\bjava\b"),
        ("C#", r"\bc#|\.net\b"),
        ("Vue.js", r"\bvue(?:\.?js)?\b"),
        ("Angular", r"\bangular\b"),
        ("Docker", r"\bdocker\b"),
    )
    missing: list[str] = []
    for label, pat in candidate_techs:
        if label.lower() in cv_skills_lower:
            continue
        if re.search(pat, jd_blob, re.IGNORECASE):
            missing.append(label)
            if len(missing) >= 3:
                break
    return missing


def build_local_ai_verdict(
    job: JobListing,
    local_analysis: dict[str, Any],
    master_cv: dict[str, Any],
) -> dict[str, Any]:
    """Deterministic fallback verdict matching the strict AI scorer JSON schema."""
    matched = local_analysis.get("matched_skills") or []
    stack_str = ", ".join(matched[:3]) if matched else "core software engineering"
    comp = (job.author or "this team").strip()
    fit_summary = (
        f"Strong overlap with {comp}'s stack ({stack_str}) based on your projects and recent full-stack experience."
    )
    budget = local_analysis.get("budget") or job.budget or extract_budget(job.description)
    salary_extracted = None if not budget or budget == "Not specified" else str(budget)
    return {
        "match_score": int(local_analysis.get("match_score") or 0),
        "fit_summary": fit_summary,
        "missing_skills": _extract_missing_skills_local(job, master_cv),
        "salary_extracted": salary_extracted,
        "remote_eligibility": infer_remote_eligibility(job),
    }


MATCH_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "match_score": {"type": "INTEGER"},
        "fit_summary": {"type": "STRING"},
        "missing_skills": {"type": "ARRAY", "items": {"type": "STRING"}},
        "salary_extracted": {"type": "STRING", "nullable": True},
        "remote_eligibility": {"type": "STRING"},
    },
    "required": [
        "match_score",
        "fit_summary",
        "missing_skills",
        "salary_extracted",
        "remote_eligibility",
    ],
}


def normalize_ai_score_payload(
    raw: dict[str, Any],
    fallback: dict[str, Any],
) -> dict[str, Any]:
    """Strictly validate and normalize LLM score JSON."""
    try:
        score = int(round(float(raw.get("match_score", fallback["match_score"]))))
    except (TypeError, ValueError):
        score = int(fallback["match_score"])
    score = max(0, min(100, score))

    fit = str(raw.get("fit_summary") or fallback["fit_summary"]).strip()
    fit = re.sub(r"\s+", " ", fit)[:240]

    raw_missing = raw.get("missing_skills")
    missing: list[str] = []
    if isinstance(raw_missing, list):
        for item in raw_missing:
            s = str(item or "").strip()
            if s and s not in missing:
                missing.append(s[:40])
            if len(missing) >= 3:
                break
    elif isinstance(raw_missing, str) and raw_missing.strip():
        missing = [x.strip()[:40] for x in raw_missing.split(",") if x.strip()][:3]

    sal_raw = raw.get("salary_extracted")
    salary: str | None
    if sal_raw is None or str(sal_raw).strip().lower() in ("", "null", "none", "n/a", "not specified"):
        salary = fallback.get("salary_extracted")
    else:
        salary = str(sal_raw).strip()[:64]

    remote = str(raw.get("remote_eligibility") or fallback["remote_eligibility"]).strip()[:40]
    if not remote:
        remote = fallback["remote_eligibility"]

    return {
        "match_score": score,
        "fit_summary": fit,
        "missing_skills": missing,
        "salary_extracted": salary,
        "remote_eligibility": remote,
    }


async def evaluate_job_with_ai(
    job: JobListing,
    local_analysis: dict[str, Any],
    *,
    master_cv: dict[str, Any] | None = None,
    provider: LLMProvider | None = None,
) -> dict[str, Any]:
    """Score a job against master_cv.json using LLM with strict JSON + deterministic fallback."""
    cv = master_cv or load_master_cv()
    fallback = build_local_ai_verdict(job, local_analysis, cv)
    llm = provider if provider is not None else get_llm_provider()
    if llm is None:
        return {**fallback, "ai_engine": "local-fallback"}

    compact_cv = {
        "headline": cv.get("profile", {}).get("headline", ""),
        "location": cv.get("profile", {}).get("location", ""),
        "skills": flatten_cv_skills(cv),
        "experience": [
            {
                "title": e.get("title"),
                "company": e.get("company"),
                "bullets": (e.get("bullets") or [])[:3],
            }
            for e in (cv.get("experience") or [])[:3]
        ],
        "projects": [
            {"name": p.get("name"), "tech": p.get("tech")}
            for p in (cv.get("projects") or [])[:4]
        ],
    }

    system_prompt = (
        "You are an expert technical recruiter evaluating job-to-candidate fit. "
        "Return STRICT JSON only. Be realistic and concise."
    )
    user_prompt = (
        f"CANDIDATE CV:\n{json.dumps(compact_cv, ensure_ascii=False)}\n\n"
        f"JOB LISTING:\nTitle: {job.title}\nCompany: {job.author}\n"
        f"Location: {job.location}\nSource: {job.source}\n"
        f"Description:\n{job.description[:2400]}\n\n"
        "Return JSON with:\n"
        "- match_score: integer 0-100\n"
        "- fit_summary: 1 concise sentence explaining why it matches\n"
        "- missing_skills: array of 1-3 key gaps (or [] if strong match)\n"
        "- salary_extracted: string if salary/rate/budget is stated, else null\n"
        "- remote_eligibility: one of 'Worldwide', 'EU/EMEA', 'US-only', 'Hybrid/Onsite', 'Unclear'"
    )

    raw = await llm.generate_json(
        user_prompt,
        system_instruction=system_prompt,
        response_schema=MATCH_SCHEMA,
        timeout=min(REQUEST_TIMEOUT, 15.0),
    )
    if not raw:
        return {**fallback, "ai_engine": "local-fallback"}

    normalized = normalize_ai_score_payload(raw, fallback)
    return {**normalized, "ai_engine": llm.name}


async def enrich_ranked_with_ai(
    ranked_items: list[dict[str, Any]],
    *,
    min_score: int,
    master_cv: dict[str, Any] | None = None,
    provider: LLMProvider | None = None,
    max_ai_evals: int = 20,
) -> list[dict[str, Any]]:
    """
    Evaluate top candidate jobs via AI Quick Filter (or local fallback if no API key),
    updating match_score, fit_summary, missing_skills, salary_extracted, remote_eligibility,
    and should_alert >= min_score.
    """
    cv = master_cv or load_master_cv()
    llm = provider if provider is not None else get_llm_provider()
    sem = asyncio.Semaphore(4)

    async def _eval_item(idx: int, item: dict[str, Any]) -> None:
        job: JobListing = item["job"]
        analysis: dict[str, Any] = item["analysis"]
        if analysis.get("nuke_reason"):
            return
        use_llm = llm if idx < max_ai_evals else None
        async with sem:
            verdict = await evaluate_job_with_ai(
                job,
                analysis,
                master_cv=cv,
                provider=use_llm,
            )
        # Preserve ghost penalty when AI scores an aging/reposted job
        ghost_penalty = 20 if analysis.get("ghost_risk_level") == "High" else (10 if analysis.get("ghost_risk_level") == "Medium" else 0)
        final_score = max(0, min(100, int(verdict["match_score"]) - (ghost_penalty if verdict["ai_engine"] != "local-fallback" else 0)))
        analysis["match_score"] = final_score
        analysis["fit_summary"] = verdict["fit_summary"]
        analysis["missing_skills"] = verdict["missing_skills"]
        analysis["salary_extracted"] = verdict["salary_extracted"]
        analysis["remote_eligibility"] = verdict["remote_eligibility"]
        analysis["ai_engine"] = verdict["ai_engine"]
        if verdict["salary_extracted"] and analysis.get("budget") in ("", "Not specified", None):
            analysis["budget"] = verdict["salary_extracted"]
        analysis["should_alert"] = final_score >= min_score

    await asyncio.gather(*[_eval_item(i, item) for i, item in enumerate(ranked_items)])
    ranked_items.sort(
        key=lambda item: (
            item["analysis"]["match_score"],
            -(item["analysis"]["age_hours"] if item["analysis"]["age_hours"] is not None else 9999.0),
        ),
        reverse=True,
    )
    return ranked_items


OUTREACH_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "email_subject": {"type": "STRING"},
        "cold_email": {"type": "STRING"},
        "linkedin_dm": {"type": "STRING"},
    },
    "required": ["email_subject", "cold_email", "linkedin_dm"],
}


def _clean_role_and_company(job: dict[str, Any]) -> tuple[str, str]:
    raw_title = str(job.get("title") or "Software Engineer").strip()
    company = str(job.get("company") or job.get("author") or "").strip()
    role = re.sub(r"^\s*\[[^\]]+\]\s*", "", raw_title).strip()
    if company and role.lower().endswith(f" - {company.lower()}"):
        role = role[: -len(company) - 3].strip()
    elif " - " in role and not company:
        role, company = [p.strip() for p in role.rsplit(" - ", 1)]
    return role or "Software Engineer", company or "your team"


def _deterministic_outreach(
    job: dict[str, Any], master_cv: dict[str, Any]
) -> dict[str, str]:
    role, company = _clean_role_and_company(job)
    prof = master_cv.get("profile") or {}
    name = str(prof.get("full_name") or "Candidate").strip()
    portfolio = str(prof.get("portfolio_url") or prof.get("github_url") or "").strip()

    projects = master_cv.get("projects") or []
    blob = f"{role}\n{job.get('description', '')}".lower()
    picked_proj = projects[0] if projects else None
    best_hits = -1
    for p in projects:
        techs = p.get("tech") or []
        hits = sum(1 for t in techs if str(t).lower() in blob)
        if hits > best_hits:
            best_hits = hits
            picked_proj = p

    proj_name = (
        str(picked_proj.get("name", "")).split(" - ", 1)[0].strip()
        if isinstance(picked_proj, dict)
        else "production web & automation tools"
    )
    proj_tech = (
        ", ".join(str(t) for t in (picked_proj.get("tech") or [])[:4])
        if isinstance(picked_proj, dict)
        else "Next.js, TypeScript, Python"
    )

    subject = f"{role} @ {company} — {name}"[:90]
    email_lines = [
        f"Hi {company} team,",
        f"Saw your {role} opening and wanted to reach out directly.",
        f"I recently built {proj_name} ({proj_tech}) and shipped full-stack features at Joepify.",
        f"Portfolio & code: {portfolio}" if portfolio else "Happy to share code samples and walk through my recent builds.",
        f"Open to a quick 10-min chat this week? — {name}",
    ]
    cold_email = "\n".join(email_lines[:5])

    dm = (
        f"Hi! Saw the {role} role at {company}. I've shipped {proj_name} ({proj_tech}) "
        f"and full-stack work at Joepify. Work: {portfolio} — worth a quick chat?"
    )
    if len(dm) > 300:
        dm = (
            f"Hi! Saw {role} at {company}. Built {proj_name} ({proj_tech}). "
            f"{portfolio} — open to a quick chat?"
        )[:297]
        if len(dm) > 300:
            dm = dm[:297].rstrip() + "..."

    return {
        "email_subject": subject,
        "cold_email": cold_email,
        "linkedin_dm": dm,
    }


async def generate_outreach_kit(
    job: dict[str, Any],
    *,
    master_cv: dict[str, Any] | None = None,
    provider: LLMProvider | None = None,
) -> dict[str, str]:
    """Generate a tailored Cold Email (<=5 lines) + LinkedIn DM (<=300 chars) grounded in master_cv."""
    cv = master_cv or load_master_cv()
    fallback = _deterministic_outreach(job, cv)
    llm = provider if provider is not None else get_llm_provider()
    if llm is None:
        return fallback

    role, company = _clean_role_and_company(job)
    prof = cv.get("profile") or {}
    compact_cv = {
        "name": prof.get("full_name"),
        "portfolio": prof.get("portfolio_url"),
        "github": prof.get("github_url"),
        "experience": [
            {"title": e.get("title"), "company": e.get("company"), "bullets": (e.get("bullets") or [])[:2]}
            for e in (cv.get("experience") or [])[:2]
        ],
        "projects": [
            {"name": p.get("name"), "tech": p.get("tech"), "bullets": (p.get("bullets") or [])[:1]}
            for p in (cv.get("projects") or [])[:3]
        ],
    }

    system_prompt = (
        "Write crisp, zero-fluff developer outreach strictly grounded in the candidate's real projects "
        "and experience. Never invent fake metrics, employers, or projects. Return STRICT JSON."
    )
    user_prompt = (
        f"CANDIDATE:\n{json.dumps(compact_cv, ensure_ascii=False)}\n\n"
        f"TARGET JOB:\nRole: {role}\nCompany: {company}\n"
        f"Description:\n{str(job.get('description') or '')[:1800]}\n\n"
        "Generate JSON with:\n"
        "- email_subject: short, specific subject line\n"
        "- cold_email: max 4-5 crisp lines, direct, zero corporate fluff, referencing a real project from CANDIDATE\n"
        "- linkedin_dm: STRICTLY <= 300 characters, natural dev-to-hiring-manager tone"
    )

    raw = await llm.generate_json(
        user_prompt,
        system_instruction=system_prompt,
        response_schema=OUTREACH_SCHEMA,
        timeout=min(REQUEST_TIMEOUT, 18.0),
    )
    if not raw:
        return fallback

    subject = str(raw.get("email_subject") or fallback["email_subject"]).strip()[:100]
    cold_email_lines = [
        line.strip()
        for line in str(raw.get("cold_email") or "").splitlines()
        if line.strip()
    ][:5]
    cold_email = "\n".join(cold_email_lines) if cold_email_lines else fallback["cold_email"]

    linkedin_dm = re.sub(r"\s+", " ", str(raw.get("linkedin_dm") or "")).strip()
    if not linkedin_dm:
        linkedin_dm = fallback["linkedin_dm"]
    if len(linkedin_dm) > 300:
        linkedin_dm = linkedin_dm[:297].rsplit(" ", 1)[0].rstrip(" ,;:-") + "..."

    return {
        "email_subject": subject,
        "cold_email": cold_email,
        "linkedin_dm": linkedin_dm,
    }


TAILOR_CV_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "headline": {"type": "STRING"},
        "summary": {"type": "STRING"},
        "ordered_skills": {"type": "ARRAY", "items": {"type": "STRING"}},
        "experience_bullets": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "company": {"type": "STRING"},
                    "bullets": {"type": "ARRAY", "items": {"type": "STRING"}},
                },
                "required": ["company", "bullets"],
            },
        },
        "projects_order": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "name": {"type": "STRING"},
                    "bullets": {"type": "ARRAY", "items": {"type": "STRING"}},
                },
                "required": ["name", "bullets"],
            },
        },
    },
    "required": ["headline", "summary", "ordered_skills", "experience_bullets", "projects_order"],
}


def validate_tailored_cv_against_master(
    tailored: dict[str, Any] | None,
    master_cv: dict[str, Any],
    jd_blob: str,
) -> dict[str, Any]:
    """
    Strictly enforce anti-hallucination against master_cv.json:
    - Titles, companies, dates, locations, education, and contact links come ONLY from master_cv.json.
    - Skills are filtered to canonical skills present in master_cv.json, prioritized by JD relevance.
    - Rewritten bullets are accepted only for exact existing companies/projects in master_cv.json.
    """
    cv = copy.deepcopy(master_cv)
    canonical_skills = flatten_cv_skills(cv)
    canonical_map = {s.lower(): s for s in canonical_skills}
    jd_lower = (jd_blob or "").lower()

    # Deterministic JD-keyword ordering as baseline
    matched_skills = [s for s in canonical_skills if s.lower() in jd_lower]
    unmatched_skills = [s for s in canonical_skills if s.lower() not in jd_lower]
    ordered_skills = matched_skills + unmatched_skills

    headline = str(cv.get("profile", {}).get("headline") or "Software Engineer")
    summary = str(cv.get("summary") or "")

    master_exps = list(cv.get("experience") or [])
    master_projs = list(cv.get("projects") or [])

    if tailored and isinstance(tailored, dict):
        cand_skills: list[str] = []
        for s in tailored.get("ordered_skills") or []:
            canon = canonical_map.get(str(s or "").strip().lower())
            if canon and canon not in cand_skills:
                cand_skills.append(canon)
        for s in canonical_skills:
            if s not in cand_skills:
                cand_skills.append(s)
        if cand_skills:
            # Keep JD-matched skills at front
            ordered_skills = [s for s in cand_skills if s.lower() in jd_lower] + [
                s for s in cand_skills if s.lower() not in jd_lower
            ]

        raw_headline = str(tailored.get("headline") or "").strip()
        if raw_headline and len(raw_headline) <= 90:
            headline = raw_headline

        raw_summary = str(tailored.get("summary") or "").strip()
        if raw_summary and 30 <= len(raw_summary) <= 450:
            summary = raw_summary

        # Update ONLY bullets for existing companies (never allow new companies/titles/dates)
        exp_bullet_map: dict[str, list[str]] = {}
        for item in tailored.get("experience_bullets") or []:
            if isinstance(item, dict):
                comp_key = str(item.get("company") or "").strip().lower()
                bullets = [str(b).strip() for b in (item.get("bullets") or []) if str(b).strip()]
                if comp_key and bullets:
                    exp_bullet_map[comp_key] = bullets[:4]

        for exp in master_exps:
            ckey = str(exp.get("company") or "").strip().lower()
            if ckey in exp_bullet_map:
                exp["bullets"] = exp_bullet_map[ckey]

        # Reorder and optionally refine bullets ONLY for existing project names
        proj_by_name = {
            str(p.get("name") or "").strip().lower(): copy.deepcopy(p)
            for p in master_projs
            if isinstance(p, dict)
        }
        reordered_projs: list[dict[str, Any]] = []
        used_names: set[str] = set()
        for item in tailored.get("projects_order") or []:
            if not isinstance(item, dict):
                continue
            pname = str(item.get("name") or "").strip().lower()
            if pname in proj_by_name and pname not in used_names:
                proj = proj_by_name[pname]
                bullets = [str(b).strip() for b in (item.get("bullets") or []) if str(b).strip()]
                if bullets:
                    proj["bullets"] = bullets[:3]
                reordered_projs.append(proj)
                used_names.add(pname)
        for p in master_projs:
            pname = str(p.get("name") or "").strip().lower()
            if pname not in used_names:
                reordered_projs.append(p)
        if reordered_projs:
            master_projs = reordered_projs
    else:
        # Deterministic project ordering by JD keyword hits
        def _proj_hits(proj: dict[str, Any]) -> int:
            techs = proj.get("tech") or []
            return sum(1 for t in techs if str(t).lower() in jd_lower)

        master_projs.sort(key=_proj_hits, reverse=True)

    return {
        "profile": cv.get("profile") or {},
        "headline": headline,
        "summary": summary,
        "matched_skills": matched_skills[:6],
        "ordered_skills": ordered_skills,
        "experience": master_exps,
        "projects": master_projs,
        "education": cv.get("education") or [],
        "languages": cv.get("languages") or [],
        "availability": cv.get("availability") or "",
    }


async def tailor_cv_content_with_llm(
    job: dict[str, Any],
    *,
    master_cv: dict[str, Any] | None = None,
    provider: LLMProvider | None = None,
) -> dict[str, Any]:
    """Tailor CV bullets/skills to mirror JD keywords with strict anti-hallucination guard."""
    cv = master_cv or load_master_cv()
    jd_blob = f"{job.get('title', '')}\n{job.get('description', '')}"
    llm = provider if provider is not None else get_llm_provider()
    if llm is None:
        return validate_tailored_cv_against_master(None, cv, jd_blob)

    system_prompt = (
        "You are an ATS resume editor. STRICT ANTI-HALLUCINATION RULE: "
        "NEVER invent fake job titles, companies, degrees, dates, metrics, or tools not present in master_cv.json. "
        "Only reorder skills, reorder existing projects, and refine bullet phrasing using real facts/tools from master_cv.json "
        "so they mirror relevant keywords from the target Job Description. Return STRICT JSON."
    )
    user_prompt = (
        f"MASTER CV (SOURCE OF TRUTH):\n{json.dumps(cv, ensure_ascii=False)}\n\n"
        f"TARGET JOB:\nTitle: {job.get('title', '')}\nCompany: {job.get('company', job.get('author', ''))}\n"
        f"Description:\n{str(job.get('description') or '')[:2600]}\n\n"
        "Return JSON tailoring ONLY from MASTER CV facts:\n"
        "- headline: concise target role headline grounded in candidate's real stack\n"
        "- summary: 2-sentence ATS summary mirroring JD keywords honestly\n"
        "- ordered_skills: candidate's real skills from MASTER CV reordered with JD-matched skills first\n"
        "- experience_bullets: array of {company, bullets} using exact company names from MASTER CV\n"
        "- projects_order: array of {name, bullets} using exact project names from MASTER CV, ordered by relevance"
    )
    raw = await llm.generate_json(
        user_prompt,
        system_instruction=system_prompt,
        response_schema=TAILOR_CV_SCHEMA,
        timeout=min(REQUEST_TIMEOUT, 20.0),
    )
    return validate_tailored_cv_against_master(raw, cv, jd_blob)
