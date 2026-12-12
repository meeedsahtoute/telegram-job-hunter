"""Semi-Auto ATS Form Filler with Playwright Semantic Locators & Telegram Screenshot Gate."""

from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from config import (
    APPLY_ANSWERS_PATH,
    AUTO_APPLY_TIMEOUT_SECONDS,
    COMMON_QA_PATH,
    OWNER_PROFILE,
    USER_AGENT,
)
from core.ai_scorer import LLMProvider, get_llm_provider
from core.cv_generator import generate_tailored_cv_pdf_async
from core.cv_profile import load_master_cv

DEFAULT_APPLY_ANSWERS: dict[str, str] = {
    "full_name": OWNER_PROFILE["full_name"],
    "first_name": OWNER_PROFILE["full_name"].split()[0],
    "last_name": " ".join(OWNER_PROFILE["full_name"].split()[1:]) or OWNER_PROFILE["full_name"],
    "email": OWNER_PROFILE["email"],
    "phone": "",
    "location": OWNER_PROFILE["location"],
    "city": "Nador",
    "country": "Morocco",
    "linkedin_url": OWNER_PROFILE["linkedin_url"],
    "github_url": OWNER_PROFILE["github_url"],
    "portfolio_url": OWNER_PROFILE["portfolio_url"],
    "work_authorization": "Authorized to work remotely worldwide; no visa sponsorship required for remote contractor/EOR roles",
    "requires_sponsorship": "No",
    "years_experience": "2",
    "desired_salary": "Competitive / Open (Remote)",
    "notice_period": "Immediate",
    "pronouns": "He/Him",
}

DEFAULT_COMMON_QA = (
    "# Common Application Q&A Bank\n\n"
    "## Why do you want to work with us?\n"
    "I enjoy building fast, reliable web and automation systems with Next.js, TypeScript, "
    "Laravel/PHP, and Python, and I'd love to contribute production code from week one.\n\n"
    "## Describe a challenging engineering problem you solved.\n"
    "While building Telegram Job Hunter, I engineered an async concurrent scraper pipeline, "
    "fuzzy deduplication, and AI/deterministic scoring with graceful rate-limit fallbacks.\n"
)

DETERMINISTIC_FIELD_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("first_name", re.compile(r"\b(first\s*name|given\s*name|fname)\b", re.IGNORECASE)),
    ("last_name", re.compile(r"\b(last\s*name|family\s*name|surname|lname)\b", re.IGNORECASE)),
    ("full_name", re.compile(r"\b(full\s*name|your\s*name|^name$)\b", re.IGNORECASE)),
    ("email", re.compile(r"\b(e-?mail|email\s*address)\b", re.IGNORECASE)),
    ("phone", re.compile(r"\b(phone|mobile|telephone|whatsapp|tel)\b", re.IGNORECASE)),
    ("linkedin_url", re.compile(r"\blinkedin\b", re.IGNORECASE)),
    ("github_url", re.compile(r"\bgithub\b", re.IGNORECASE)),
    ("portfolio_url", re.compile(r"\b(portfolio|website|personal\s*site|blog|url)\b", re.IGNORECASE)),
    ("city", re.compile(r"\b(city|town)\b", re.IGNORECASE)),
    ("country", re.compile(r"\b(country|nation)\b", re.IGNORECASE)),
    ("location", re.compile(r"\b(location|address|where\s+are\s+you\s+based)\b", re.IGNORECASE)),
    ("requires_sponsorship", re.compile(r"\b(sponsor|sponsorship|visa\s*sponsorship)\b", re.IGNORECASE)),
    ("work_authorization", re.compile(r"\b(work\s*authori[sz]ation|legally\s*authori[sz]ed|eligible\s*to\s*work)\b", re.IGNORECASE)),
    ("years_experience", re.compile(r"\b(years?\s+of\s+experience|how\s+many\s+years)\b", re.IGNORECASE)),
    ("desired_salary", re.compile(r"\b(salary|compensation|expected\s*pay|rate)\b", re.IGNORECASE)),
    ("notice_period", re.compile(r"\b(notice\s*period|start\s*date|when\s+can\s+you\s+start|availability)\b", re.IGNORECASE)),
    ("pronouns", re.compile(r"\bpronouns\b", re.IGNORECASE)),
)

CAPTCHA_OR_LOGIN_RE = re.compile(
    r"("
    r"verify\s+you\s+are\s+human|i['’]?m\s+not\s+a\s+robot|recaptcha|hcaptcha|"
    r"cloudflare\s+turnstile|security\s+check|sign\s+in\s+to\s+apply|log\s+in\s+to\s+continue"
    r")",
    re.IGNORECASE,
)


def ensure_apply_answers_template(
    path: Path = APPLY_ANSWERS_PATH,
    user_profile: dict[str, Any] | None = None,
) -> Path:
    """Create apply_answers.json template if missing."""
    if not path.exists():
        data = dict(DEFAULT_APPLY_ANSWERS)
        if user_profile:
            for k in ("full_name", "email", "location", "portfolio_url", "github_url", "linkedin_url"):
                val = str(user_profile.get(k) or "").strip()
                if val:
                    data[k] = val
            parts = data["full_name"].split()
            if parts:
                data["first_name"] = parts[0]
                data["last_name"] = " ".join(parts[1:]) or parts[0]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return path


def load_apply_answers(
    path: Path = APPLY_ANSWERS_PATH,
    user_profile: dict[str, Any] | None = None,
    create_if_missing: bool = True,
) -> dict[str, str]:
    """Load deterministic form answers, generating apply_answers.json if missing."""
    if create_if_missing and not path.exists():
        ensure_apply_answers_template(path, user_profile=user_profile)

    answers = dict(DEFAULT_APPLY_ANSWERS)
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                for k, v in loaded.items():
                    if v is not None:
                        answers[str(k)] = str(v).strip()
        except (OSError, json.JSONDecodeError):
            pass

    if user_profile:
        for k in ("full_name", "email", "location", "portfolio_url", "github_url", "linkedin_url", "phone"):
            val = str(user_profile.get(k) or "").strip()
            if val:
                answers[k] = val
        if answers.get("full_name"):
            parts = answers["full_name"].split()
            if not answers.get("first_name") or user_profile.get("full_name"):
                answers["first_name"] = parts[0]
            if not answers.get("last_name") or user_profile.get("full_name"):
                answers["last_name"] = " ".join(parts[1:]) or parts[0]
    return answers


def load_common_qa(path: Path = COMMON_QA_PATH, create_if_missing: bool = True) -> str:
    """Load open-ended Q&A bank from common_qa.md."""
    if create_if_missing and not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(DEFAULT_COMMON_QA, encoding="utf-8")
    if path.exists():
        try:
            return path.read_text(encoding="utf-8")
        except OSError:
            pass
    return DEFAULT_COMMON_QA


def match_deterministic_answer(label_text: str, answers: dict[str, str]) -> tuple[str, str] | None:
    """Match a field label/name/placeholder against deterministic keys (0 LLM tokens)."""
    cleaned = re.sub(r"\s+", " ", (label_text or "")).strip()
    if not cleaned:
        return None
    for key, pattern in DETERMINISTIC_FIELD_RULES:
        if pattern.search(cleaned):
            val = str(answers.get(key) or "").strip()
            if val:
                return key, val
    return None


def _fallback_open_ended_answer(
    question: str,
    job: dict[str, Any],
    common_qa: str,
    master_cv: dict[str, Any],
) -> str:
    q_low = (question or "").lower()
    sections = re.split(r"(?m)^##\s+", common_qa)
    for sec in sections[1:]:
        lines = [ln.strip() for ln in sec.splitlines() if ln.strip()]
        if not lines:
            continue
        heading = lines[0].lower()
        body = " ".join(lines[1:])
        if any(w in q_low for w in ("why", "interest", "company", "role")) and "why" in heading:
            return body[:650]
        if any(w in q_low for w in ("challeng", "problem", "hard", "project", "proud")) and "problem" in heading:
            return body[:650]
        if any(w in q_low for w in ("remote", "team", "collaborat")) and "remote" in heading:
            return body[:650]

    company = str(job.get("company") or job.get("author") or "your team").strip()
    role = str(job.get("title") or "this role").strip()
    summary = str(master_cv.get("summary") or "").strip()
    return (
        f"I'm excited about {role} at {company}. {summary}"
        if summary
        else f"I'm excited to contribute to {role} at {company} with my full-stack and automation experience."
    )[:650]


async def answer_open_ended_question(
    question: str,
    *,
    job: dict[str, Any],
    common_qa: str,
    master_cv: dict[str, Any],
    provider: LLMProvider | None = None,
) -> tuple[str, str]:
    """Answer an open-ended ATS question via LLM grounded in common_qa.md & master_cv.json."""
    fallback = _fallback_open_ended_answer(question, job, common_qa, master_cv)
    llm = provider if provider is not None else get_llm_provider()
    if llm is None:
        return fallback, "qa-fallback"

    prompt = (
        f"CANDIDATE COMMON Q&A:\n{common_qa[:1800]}\n\n"
        f"CANDIDATE CV SUMMARY:\n{json.dumps({'summary': master_cv.get('summary'), 'projects': master_cv.get('projects'), 'experience': master_cv.get('experience')}, ensure_ascii=False)[:1800]}\n\n"
        f"TARGET ROLE: {job.get('title', '')} at {job.get('company', job.get('author', ''))}\n"
        f"QUESTION TO ANSWER: {question}\n\n"
        "Return strict JSON {\"answer\": \"...\"} with a crisp, honest 2-4 sentence answer "
        "using ONLY facts from CANDIDATE COMMON Q&A and CANDIDATE CV SUMMARY."
    )
    res = await llm.generate_json(
        prompt,
        system_instruction="You answer job application questions honestly using candidate facts only. Strict JSON.",
        response_schema={"type": "OBJECT", "properties": {"answer": {"type": "STRING"}}, "required": ["answer"]},
        timeout=15.0,
    )
    ans = str((res or {}).get("answer") or "").strip()
    if ans:
        return ans[:900], llm.name
    return fallback, "qa-fallback"


@dataclass
class AutoApplySession:
    session_id: str
    chat_id: str
    job_hash: str
    job: dict[str, Any]
    apply_url: str
    status: str = "awaiting_confirmation"  # awaiting_confirmation | blocked | submitted | cancelled | error
    filled_fields: list[dict[str, str]] = field(default_factory=list)
    unresolved_required: list[str] = field(default_factory=list)
    blocker_reason: str | None = None
    screenshot_bytes: bytes | None = None
    confirmation_screenshot_bytes: bytes | None = None
    cv_filename: str = ""
    error_message: str = ""
    created_at: float = field(default_factory=time.time)
    expires_at: float = 0.0
    _playwright: Any = field(default=None, repr=False)
    _browser: Any = field(default=None, repr=False)
    _context: Any = field(default=None, repr=False)
    _page: Any = field(default=None, repr=False)
    _temp_files: list[Path] = field(default_factory=list, repr=False)
    _timeout_task: asyncio.Task[Any] | None = field(default=None, repr=False)

    async def close(self) -> None:
        """Close Playwright browser/context and delete any temp PDF/screenshot files."""
        if self._timeout_task and not self._timeout_task.done():
            current = asyncio.current_task()
            if self._timeout_task is not current:
                self._timeout_task.cancel()
        for obj, method in (
            (self._page, "close"),
            (self._context, "close"),
            (self._browser, "close"),
            (self._playwright, "stop"),
        ):
            if obj is not None:
                try:
                    await getattr(obj, method)()
                except Exception:
                    pass
        self._page = None
        self._context = None
        self._browser = None
        self._playwright = None
        await asyncio.sleep(0.05)

        for tmp in self._temp_files:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
        self._temp_files.clear()


def _detect_blocker_from_text(body_text: str, page_url: str) -> str | None:
    if CAPTCHA_OR_LOGIN_RE.search(body_text or ""):
        return "CAPTCHA or login gate detected on the application page. Please complete manually."
    if any(k in (page_url or "").lower() for k in ("/login", "/signin", "accounts.google.com")):
        return "Login wall detected before reaching the application form."
    return None


async def _inspect_page_fields(page: Any) -> list[dict[str, Any]]:
    """Extract visible form inputs, textareas, and selects using DOM semantic attributes."""
    script = """
    () => {
      const results = [];
      const els = document.querySelectorAll('input, textarea, select');
      for (const el of els) {
        const style = window.getComputedStyle(el);
        if (style.display === 'none' || style.visibility === 'hidden' || el.disabled) continue;
        const type = (el.getAttribute('type') || el.tagName).toLowerCase();
        if (['hidden', 'submit', 'button', 'reset', 'image', 'checkbox', 'radio'].includes(type)) continue;
        let label = '';
        if (el.id) {
          const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
          if (lbl) label = lbl.innerText || '';
        }
        if (!label) {
          const parentLbl = el.closest('label');
          if (parentLbl) label = parentLbl.innerText || '';
        }
        if (!label && el.getAttribute('aria-label')) {
          label = el.getAttribute('aria-label') || '';
        }
        if (!label) {
          const fieldWrap = el.closest('.field, .application-question, .form-group, div');
          if (fieldWrap) {
            const lbl = fieldWrap.querySelector('label, .label, .application-label');
            if (lbl) label = lbl.innerText || '';
          }
        }
        results.push({
          tag: el.tagName.toLowerCase(),
          type: type,
          id: el.id || '',
          name: el.getAttribute('name') || '',
          placeholder: el.getAttribute('placeholder') || '',
          ariaLabel: el.getAttribute('aria-label') || '',
          label: label.replace(/\\s+/g, ' ').trim(),
          required: el.required || el.getAttribute('aria-required') === 'true' || label.includes('*'),
          value: el.value || ''
        });
      }
      return results;
    }
    """
    try:
        fields = await page.evaluate(script)
        return fields if isinstance(fields, list) else []
    except Exception:
        return []


async def _fill_locator_with_semantics(page: Any, field_meta: dict[str, Any], value: str) -> bool:
    """Fill a field using Playwright semantic locators first, then attribute fallback."""
    label = str(field_meta.get("label") or "").strip()
    placeholder = str(field_meta.get("placeholder") or "").strip()
    aria_label = str(field_meta.get("ariaLabel") or "").strip()
    field_id = str(field_meta.get("id") or "").strip()
    field_name = str(field_meta.get("name") or "").strip()

    candidates = []
    if label:
        candidates.append(page.get_by_label(label, exact=False).first)
    if aria_label and aria_label != label:
        candidates.append(page.get_by_label(aria_label, exact=False).first)
    if placeholder:
        candidates.append(page.get_by_placeholder(placeholder, exact=False).first)
    if field_id:
        candidates.append(page.locator(f"#{field_id}").first)
    if field_name:
        candidates.append(page.locator(f'[name="{field_name}"]').first)

    for loc in candidates:
        try:
            if await loc.count() == 0:
                continue
            await loc.scroll_into_view_if_needed(timeout=1500)
            await loc.click(timeout=1500)
            await loc.fill("")
            await loc.type(value, delay=18)
            return True
        except Exception:
            continue
    return False


class AutoApplyManager:
    """Manages active human-in-the-loop Playwright form-filling sessions with TTL cleanup."""

    def __init__(self, timeout_seconds: int = AUTO_APPLY_TIMEOUT_SECONDS) -> None:
        self.timeout_seconds = max(60, int(timeout_seconds))
        self.sessions: dict[str, AutoApplySession] = {}

    @staticmethod
    def _key(chat_id: str, job_hash: str) -> str:
        return f"{chat_id}:{job_hash}"

    def get_session(self, chat_id: str, job_hash: str) -> AutoApplySession | None:
        return self.sessions.get(self._key(chat_id, job_hash))

    async def _reap_after_ttl(self, key: str, ttl: int) -> None:
        try:
            await asyncio.sleep(ttl)
            sess = self.sessions.pop(key, None)
            if sess is not None:
                sess.status = "expired"
                await sess.close()
        except asyncio.CancelledError:
            pass

    async def cleanup_expired(self) -> int:
        now = time.time()
        expired_keys = [k for k, s in self.sessions.items() if s.expires_at and now >= s.expires_at]
        for key in expired_keys:
            sess = self.sessions.pop(key, None)
            if sess:
                await sess.close()
        return len(expired_keys)

    async def close_all(self) -> None:
        for key in list(self.sessions.keys()):
            sess = self.sessions.pop(key, None)
            if sess:
                await sess.close()

    async def start_session(
        self,
        chat_id: str,
        job_hash: str,
        job: dict[str, Any],
        user_profile: dict[str, Any] | None = None,
        *,
        provider: LLMProvider | None = None,
    ) -> AutoApplySession:
        """Open ATS URL, fill form fields + attach CV PDF, screenshot & pause before Submit."""
        key = self._key(chat_id, job_hash)
        existing = self.sessions.pop(key, None)
        if existing:
            await existing.close()

        apply_url = str(job.get("apply_url") or job.get("url") or "").strip()
        session = AutoApplySession(
            session_id=key,
            chat_id=str(chat_id),
            job_hash=job_hash,
            job=dict(job),
            apply_url=apply_url,
            expires_at=time.time() + self.timeout_seconds,
        )

        if not apply_url.startswith(("http://", "https://")):
            session.status = "blocked"
            session.blocker_reason = "No direct HTTP(S) application URL available for browser autofill."
            return session

        answers = load_apply_answers(user_profile=user_profile)
        common_qa = load_common_qa()
        master_cv = load_master_cv(user_profile=user_profile)

        # Auto-generate tailored CV PDF into a clean temp file for upload
        pdf_bytes, cv_meta = await generate_tailored_cv_pdf_async(
            job, user_profile=user_profile, master_cv=master_cv, provider=provider
        )
        session.cv_filename = cv_meta["filename"]
        tmp_dir = Path(tempfile.mkdtemp(prefix="autofill_cv_"))
        cv_tmp_path = tmp_dir / session.cv_filename
        cv_tmp_path.write_bytes(pdf_bytes)
        session._temp_files.append(cv_tmp_path)

        try:
            from playwright.async_api import async_playwright
        except ImportError:
            session.status = "error"
            session.error_message = "Playwright is not installed."
            await session.close()
            return session

        try:
            pw = await async_playwright().start()
            session._playwright = pw
            browser = await pw.chromium.launch(headless=True)
            session._browser = browser
            context = await browser.new_context(
                user_agent=USER_AGENT,
                viewport={"width": 1280, "height": 900},
                locale="en-US",
            )
            session._context = context
            page = await context.new_page()
            session._page = page

            await page.goto(apply_url, wait_until="domcontentloaded", timeout=20000)
            await page.wait_for_timeout(1200)

            # On job description pages (e.g. Lever/Ashby), click Apply button if form isn't shown yet
            fields = await _inspect_page_fields(page)
            if len(fields) < 2:
                for btn_name in (r"apply\s+for\s+this\s+job", r"apply\s+now", r"^apply$"):
                    try:
                        apply_btn = page.get_by_role("link", name=re.compile(btn_name, re.I)).first
                        if await apply_btn.count() > 0:
                            await apply_btn.click(timeout=2500)
                            await page.wait_for_timeout(1200)
                            break
                        apply_btn2 = page.get_by_role("button", name=re.compile(btn_name, re.I)).first
                        if await apply_btn2.count() > 0:
                            await apply_btn2.click(timeout=2500)
                            await page.wait_for_timeout(1200)
                            break
                    except Exception:
                        continue

            body_text = ""
            try:
                body_text = await page.inner_text("body")
            except Exception:
                pass

            blocker = _detect_blocker_from_text(body_text, page.url)
            if blocker:
                session.status = "blocked"
                session.blocker_reason = blocker
                session.screenshot_bytes = await page.screenshot(full_page=True)
                await session.close()
                return session

            # Attach CV PDF if a file input exists
            file_inputs = page.locator('input[type="file"]')
            if await file_inputs.count() > 0:
                try:
                    await file_inputs.first.set_input_files(str(cv_tmp_path))
                    session.filled_fields.append({"field": "Resume / CV", "source": "tailored_pdf", "value": session.cv_filename})
                    await page.wait_for_timeout(500)
                except Exception:
                    pass

            fields = await _inspect_page_fields(page)
            for f in fields:
                if f.get("type") == "file":
                    continue
                prompt_label = f"{f.get('label', '')} {f.get('ariaLabel', '')} {f.get('placeholder', '')} {f.get('name', '')}".strip()
                det = match_deterministic_answer(prompt_label, answers)
                if det:
                    det_key, det_val = det
                    ok = await _fill_locator_with_semantics(page, f, det_val)
                    if ok:
                        session.filled_fields.append({"field": det_key, "source": "deterministic", "value": det_val[:60]})
                    continue

                if f.get("tag") == "textarea" or (
                    f.get("required") and f.get("type") in ("text", "textarea") and not f.get("value")
                ):
                    q_text = f.get("label") or f.get("placeholder") or f.get("name") or "Application question"
                    ans, ans_src = await answer_open_ended_question(
                        q_text,
                        job=job,
                        common_qa=common_qa,
                        master_cv=master_cv,
                        provider=provider,
                    )
                    ok = await _fill_locator_with_semantics(page, f, ans)
                    if ok:
                        session.filled_fields.append({"field": q_text[:45], "source": ans_src, "value": ans[:60]})
                    elif f.get("required"):
                        session.unresolved_required.append(q_text[:60])
                elif f.get("required") and not f.get("value"):
                    q_text = f.get("label") or f.get("placeholder") or f.get("name") or "Required field"
                    session.unresolved_required.append(q_text[:60])

            # Mandatory stop right before submit -> full-page screenshot for human approval
            session.screenshot_bytes = await page.screenshot(full_page=True)
            session.status = "awaiting_confirmation"
            self.sessions[key] = session
            session._timeout_task = asyncio.create_task(
                self._reap_after_ttl(key, self.timeout_seconds)
            )
            return session
        except Exception as exc:
            session.status = "error"
            session.error_message = f"Autofill stopped safely: {exc}"
            if session._page is not None:
                try:
                    session.screenshot_bytes = await session._page.screenshot(full_page=True)
                except Exception:
                    pass
            await session.close()
            return session

    async def confirm_and_submit(self, chat_id: str, job_hash: str) -> AutoApplySession | None:
        """Click the final Submit button after explicit Telegram confirmation and clean up."""
        key = self._key(chat_id, job_hash)
        session = self.sessions.pop(key, None)
        if not session:
            return None
        if session._page is None:
            session.status = "error"
            session.error_message = "Browser session expired or closed."
            await session.close()
            return session

        page = session._page
        try:
            body_text = await page.inner_text("body")
            blocker = _detect_blocker_from_text(body_text, page.url)
            if blocker:
                session.status = "blocked"
                session.blocker_reason = blocker
                session.confirmation_screenshot_bytes = await page.screenshot(full_page=True)
                await session.close()
                return session

            submit_btn = page.get_by_role(
                "button",
                name=re.compile(r"submit\s*(application)?|send\s*application|complete\s*application", re.I),
            ).first
            if await submit_btn.count() == 0:
                submit_btn = page.locator('button[type="submit"], input[type="submit"]').first

            if await submit_btn.count() == 0:
                session.status = "blocked"
                session.blocker_reason = "Could not locate a safe Submit button on this form."
                session.confirmation_screenshot_bytes = await page.screenshot(full_page=True)
                await session.close()
                return session

            await submit_btn.scroll_into_view_if_needed(timeout=2000)
            await submit_btn.click(timeout=5000)
            await page.wait_for_timeout(2500)
            session.confirmation_screenshot_bytes = await page.screenshot(full_page=True)
            session.status = "submitted"
        except Exception as exc:
            session.status = "error"
            session.error_message = f"Submit failed safely: {exc}"
            try:
                session.confirmation_screenshot_bytes = await page.screenshot(full_page=True)
            except Exception:
                pass
        finally:
            await session.close()
        return session

    async def cancel_session(self, chat_id: str, job_hash: str) -> bool:
        """Abort an open autofill session and free Playwright resources."""
        key = self._key(chat_id, job_hash)
        session = self.sessions.pop(key, None)
        if not session:
            return False
        session.status = "cancelled"
        await session.close()
        return True


AUTO_APPLY_MANAGER = AutoApplyManager()
