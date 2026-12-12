"""Voice Mock Interviewer: 4-turn adaptive interview loop via edge-tts + Gemini Flash Audio."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Any

from config import GEMINI_API_KEY, GEMINI_MODEL, VOICE_INTERVIEW_VOICE
from core.ai_scorer import GeminiFlashProvider, LLMProvider, get_llm_provider
from core.cv_profile import flatten_cv_skills, load_master_cv

TURN_TOPICS: tuple[str, ...] = (
    "Intro & Project Deep-Dive",
    "Stack Technical Deep-Dive",
    "Debugging & Architecture Scenario",
    "Dynamic Follow-Up",
)

TURN_EVAL_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "transcript_summary": {"type": "STRING"},
        "quick_feedback": {"type": "STRING"},
        "filler_or_clarity_note": {"type": "STRING"},
        "turn_score": {"type": "INTEGER"},
        "next_question": {"type": "STRING"},
    },
    "required": [
        "transcript_summary",
        "quick_feedback",
        "filler_or_clarity_note",
        "turn_score",
        "next_question",
    ],
}

SCORECARD_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "technical_accuracy": {"type": "INTEGER"},
        "communication_clarity": {"type": "INTEGER"},
        "star_structure": {"type": "INTEGER"},
        "language_coaching": {"type": "STRING"},
        "verdict": {"type": "STRING"},
        "actionable_fixes": {"type": "ARRAY", "items": {"type": "STRING"}},
    },
    "required": [
        "technical_accuracy",
        "communication_clarity",
        "star_structure",
        "language_coaching",
        "verdict",
        "actionable_fixes",
    ],
}


async def synthesize_voice_bytes(
    text: str,
    *,
    voice: str = VOICE_INTERVIEW_VOICE,
) -> bytes | None:
    """Synthesize natural neural speech via free edge-tts (no API key); returns None on failure."""
    clean = re.sub(r"\s+", " ", (text or "")).strip()
    if not clean:
        return None
    try:
        import edge_tts
    except ImportError:
        return None

    try:
        comm = edge_tts.Communicate(clean[:1400], voice=voice)
        buf = bytearray()
        async for chunk in comm.stream():
            if chunk.get("type") == "audio" and chunk.get("data"):
                buf.extend(chunk["data"])
        return bytes(buf) if buf else None
    except Exception:
        return None


def _role_and_company(job: dict[str, Any]) -> tuple[str, str]:
    raw = str(job.get("title") or "Software Engineer").strip()
    comp = str(job.get("company") or job.get("author") or "").strip()
    role = raw
    if comp and role.lower().endswith(f" - {comp.lower()}"):
        role = role[: -len(comp) - 3].strip()
    elif " - " in role and not comp:
        role, comp = [p.strip() for p in role.rsplit(" - ", 1)]
    return role or "Software Engineer", comp or "our engineering team"


def _build_initial_question(job: dict[str, Any], master_cv: dict[str, Any]) -> str:
    role, company = _role_and_company(job)
    projs = master_cv.get("projects") or []
    top_proj = (
        str(projs[0].get("name") or "your recent project").split(" - ", 1)[0]
        if projs and isinstance(projs[0], dict)
        else "your recent engineering project"
    )
    return (
        f"Hi! Thanks for joining the technical screen for the {role} role at {company}. "
        f"To kick off, walk me through {top_proj} — what was your core architecture, "
        "one tough engineering tradeoff you made, and the measurable result?"
    )


def _build_deterministic_next_question(
    turn_idx: int,
    job: dict[str, Any],
    master_cv: dict[str, Any],
    last_answer: str = "",
) -> str:
    role, company = _role_and_company(job)
    skills = flatten_cv_skills(master_cv)
    jd_low = str(job.get("description") or "").lower()
    matched = [s for s in skills if s.lower() in jd_low][:2]
    stack_str = " and ".join(matched) if matched else ", ".join(skills[:2]) or "your primary stack"

    if turn_idx == 2:
        return (
            f"Good context. For {role} at {company}, we rely heavily on {stack_str}. "
            f"How do you structure error handling, state/data flow, and performance optimization in {stack_str}?"
        )
    if turn_idx == 3:
        return (
            "Let's do a debugging scenario: imagine a production endpoint or scraper starts failing "
            "intermittently with latency spikes and 429/500 errors after a deployment. "
            "Walk me through your exact triage steps in the first 15 minutes."
        )
    snippet = re.sub(r"\s+", " ", (last_answer or "")).strip()[:70]
    ref = f'You mentioned "{snippet}" — ' if snippet else ""
    return (
        f"{ref}how would you test and monitor that fix long-term so the team catches regressions before users do?"
    )


@dataclass
class InterviewTurn:
    turn_number: int
    topic: str
    question: str
    answer_summary: str = ""
    feedback: str = ""
    clarity_note: str = ""
    score: int = 0


@dataclass
class InterviewSession:
    chat_id: str
    job_hash: str
    job: dict[str, Any]
    master_cv: dict[str, Any]
    current_turn: int = 1
    max_turns: int = 4
    history: list[InterviewTurn] = field(default_factory=list)
    completed: bool = False
    scorecard: dict[str, Any] | None = None
    created_at: float = field(default_factory=time.time)


class VoiceInterviewManager:
    """Manages active 4-turn Telegram voice/text mock interview sessions per user."""

    def __init__(self) -> None:
        self.sessions: dict[str, InterviewSession] = {}

    def get_session(self, chat_id: str) -> InterviewSession | None:
        sess = self.sessions.get(str(chat_id))
        if sess and sess.completed:
            return None
        return sess

    def end_session(self, chat_id: str) -> InterviewSession | None:
        return self.sessions.pop(str(chat_id), None)

    async def start_interview(
        self,
        chat_id: str,
        job_hash: str,
        job: dict[str, Any],
        *,
        user_profile: dict[str, Any] | None = None,
        provider: LLMProvider | None = None,
        with_audio: bool = True,
    ) -> tuple[InterviewSession, str, bytes | None]:
        """Start a 4-turn mock interview and return (session, question_text, optional_tts_bytes)."""
        cv = load_master_cv(user_profile=user_profile)
        question = _build_initial_question(job, cv)
        llm = provider if provider is not None else get_llm_provider()
        if llm is not None:
            role, company = _role_and_company(job)
            prompt = (
                f"ROLE: {role} at {company}\nJD: {str(job.get('description') or '')[:1000]}\n"
                f"CANDIDATE PROJECTS: {cv.get('projects')}\n\n"
                "Generate Turn 1 (Intro & Project Deep-Dive) as a sharp, conversational Technical Recruiter "
                "(2-3 sentences max, natural spoken style). Return strict JSON {\"question\": \"...\"}."
            )
            res = await llm.generate_json(
                prompt,
                system_instruction="You are a realistic Engineering Manager running a concise voice technical screen.",
                response_schema={"type": "OBJECT", "properties": {"question": {"type": "STRING"}}, "required": ["question"]},
                timeout=12.0,
            )
            if res and str(res.get("question") or "").strip():
                question = str(res["question"]).strip()[:550]

        sess = InterviewSession(
            chat_id=str(chat_id),
            job_hash=job_hash,
            job=dict(job),
            master_cv=cv,
            current_turn=1,
            history=[InterviewTurn(turn_number=1, topic=TURN_TOPICS[0], question=question)],
        )
        self.sessions[str(chat_id)] = sess
        audio_bytes = await synthesize_voice_bytes(question) if with_audio else None
        return sess, question, audio_bytes

    async def process_answer(
        self,
        chat_id: str,
        *,
        text_answer: str = "",
        audio_bytes: bytes | None = None,
        audio_mime_type: str = "audio/ogg",
        provider: LLMProvider | None = None,
        with_audio: bool = True,
    ) -> dict[str, Any] | None:
        """
        Evaluate user's voice note or text answer, advance the 4-turn state machine,
        and return either next question (+ TTS bytes) or final Scorecard.
        """
        sess = self.get_session(chat_id)
        if not sess:
            return None

        active_turn = sess.history[-1]
        turn_num = sess.current_turn
        is_final_turn = turn_num >= sess.max_turns
        next_topic = TURN_TOPICS[turn_num] if not is_final_turn else "Wrap-up"
        role, company = _role_and_company(sess.job)

        llm = provider if provider is not None else get_llm_provider()
        if llm is None and GEMINI_API_KEY:
            llm = GeminiFlashProvider(api_key=GEMINI_API_KEY, model=GEMINI_MODEL)

        eval_prompt = (
            f"INTERVIEW CONTEXT: {role} at {company} | Turn {turn_num}/{sess.max_turns} ({active_turn.topic})\n"
            f"QUESTION ASKED: {active_turn.question}\n"
            f"CANDIDATE TEXT ANSWER (if any): {text_answer or '[Provided via audio voice note]'}\n"
            f"NEXT TOPIC IF NOT FINAL: {next_topic}\n\n"
            "Evaluate the candidate's answer honestly (spoken tone, technical depth, filler words if audio, clarity). "
            "Return strict JSON:\n"
            "- transcript_summary: 1-sentence summary of what the candidate answered\n"
            "- quick_feedback: 1-2 crisp sentences of constructive feedback\n"
            "- filler_or_clarity_note: concise observation on pace/filler words/structure\n"
            "- turn_score: integer 1-10\n"
            f"- next_question: {'short wrap-up thank-you sentence' if is_final_turn else f'conversational spoken question for {next_topic} adapting to their answer'}"
        )

        raw_eval: dict[str, Any] | None = None
        if audio_bytes and isinstance(llm, GeminiFlashProvider):
            raw_eval = await llm.generate_json_with_audio(
                eval_prompt,
                audio_bytes,
                mime_type=audio_mime_type,
                system_instruction="You are a senior Engineering Manager grading a live voice interview.",
                response_schema=TURN_EVAL_SCHEMA,
                timeout=25.0,
            )
        elif llm is not None:
            raw_eval = await llm.generate_json(
                eval_prompt,
                system_instruction="You are a senior Engineering Manager grading a live technical interview.",
                response_schema=TURN_EVAL_SCHEMA,
                timeout=18.0,
            )

        if raw_eval:
            ans_summary = str(raw_eval.get("transcript_summary") or text_answer or "Voice response received").strip()
            quick_fb = str(raw_eval.get("quick_feedback") or "Clear response; keep anchoring on concrete metrics.").strip()
            clarity = str(raw_eval.get("filler_or_clarity_note") or "Steady delivery.").strip()
            try:
                t_score = max(1, min(10, int(round(float(raw_eval.get("turn_score", 7))))))
            except (TypeError, ValueError):
                t_score = 7
            next_q = str(raw_eval.get("next_question") or "").strip()
        else:
            words = len((text_answer or "").split())
            ans_summary = (text_answer[:120] + "...") if len(text_answer) > 120 else (text_answer or "Voice note submitted")
            t_score = 8 if words >= 25 else (6 if words >= 8 or audio_bytes else 5)
            quick_fb = (
                "Solid detail; make sure to highlight measurable outcomes and tradeoffs."
                if t_score >= 7
                else "Try expanding with Situation, Action, and measurable Result (STAR)."
            )
            clarity = "Keep answers crisp (~45-90s) and avoid vague filler phrasing."
            next_q = ""

        if not is_final_turn and not next_q:
            next_q = _build_deterministic_next_question(
                turn_num + 1, sess.job, sess.master_cv, last_answer=ans_summary
            )

        active_turn.answer_summary = ans_summary
        active_turn.feedback = quick_fb
        active_turn.clarity_note = clarity
        active_turn.score = t_score

        if is_final_turn:
            scorecard = await self._build_scorecard(sess, llm=llm)
            sess.scorecard = scorecard
            sess.completed = True
            self.sessions.pop(str(chat_id), None)
            return {
                "completed": True,
                "turn_completed": turn_num,
                "feedback": quick_fb,
                "clarity_note": clarity,
                "scorecard": scorecard,
                "job": sess.job,
                "job_hash": sess.job_hash,
            }

        sess.current_turn = turn_num + 1
        sess.history.append(
            InterviewTurn(
                turn_number=sess.current_turn,
                topic=TURN_TOPICS[sess.current_turn - 1],
                question=next_q,
            )
        )
        audio_out = await synthesize_voice_bytes(next_q) if with_audio else None
        return {
            "completed": False,
            "turn_completed": turn_num,
            "next_turn": sess.current_turn,
            "max_turns": sess.max_turns,
            "next_topic": TURN_TOPICS[sess.current_turn - 1],
            "feedback": quick_fb,
            "clarity_note": clarity,
            "next_question": next_q,
            "audio_bytes": audio_out,
        }

    async def _build_scorecard(
        self, sess: InterviewSession, *, llm: LLMProvider | None = None
    ) -> dict[str, Any]:
        avg = round(sum(t.score for t in sess.history) / max(1, len(sess.history)))
        avg = max(1, min(10, avg))
        verdict = "Hire" if avg >= 8 else ("Lean Hire" if avg >= 6 else "No-Hire")
        fallback = {
            "technical_accuracy": avg,
            "communication_clarity": max(1, min(10, avg)),
            "star_structure": max(1, min(10, avg - (0 if avg >= 7 else 1))),
            "language_coaching": " ".join(
                dict.fromkeys(t.clarity_note for t in sess.history if t.clarity_note)
            )[:240]
            or "Maintain concise STAR pacing and lead with the concrete outcome first.",
            "verdict": verdict,
            "actionable_fixes": [
                "Lead every project explanation with system scale, constraints, and measurable impact.",
                "Explicitly state architectural tradeoffs (latency vs consistency, complexity vs speed).",
                "Close debugging scenarios with verification tests and monitoring alerts.",
            ],
        }
        if llm is None:
            return fallback

        transcript_dump = [
            {
                "turn": t.turn_number,
                "topic": t.topic,
                "question": t.question,
                "answer_summary": t.answer_summary,
                "turn_score": t.score,
                "clarity_note": t.clarity_note,
            }
            for t in sess.history
        ]
        raw = await llm.generate_json(
            f"INTERVIEW TRANSCRIPT:\n{transcript_dump}\n\n"
            "Produce a final honest Interview Scorecard JSON with:\n"
            "- technical_accuracy (1-10)\n"
            "- communication_clarity (1-10)\n"
            "- star_structure (1-10)\n"
            "- language_coaching (filler-word & phrasing advice)\n"
            "- verdict ('Hire' | 'Lean Hire' | 'No-Hire')\n"
            "- actionable_fixes (array of exactly 3 concrete fixes)",
            system_instruction="You are a calibrated Engineering Hiring Committee reviewer.",
            response_schema=SCORECARD_SCHEMA,
            timeout=15.0,
        )
        if not raw:
            return fallback

        def _clamp(val: Any, default: int) -> int:
            try:
                return max(1, min(10, int(round(float(val)))))
            except (TypeError, ValueError):
                return default

        v_raw = str(raw.get("verdict") or fallback["verdict"]).strip()
        if v_raw not in ("Hire", "Lean Hire", "No-Hire"):
            v_raw = fallback["verdict"]
        fixes = [str(f).strip()[:160] for f in (raw.get("actionable_fixes") or []) if str(f).strip()][:3]
        if len(fixes) < 3:
            fixes = (fixes + fallback["actionable_fixes"])[:3]

        return {
            "technical_accuracy": _clamp(raw.get("technical_accuracy"), fallback["technical_accuracy"]),
            "communication_clarity": _clamp(raw.get("communication_clarity"), fallback["communication_clarity"]),
            "star_structure": _clamp(raw.get("star_structure"), fallback["star_structure"]),
            "language_coaching": str(raw.get("language_coaching") or fallback["language_coaching"]).strip()[:280],
            "verdict": v_raw,
            "actionable_fixes": fixes,
        }


VOICE_INTERVIEW_MANAGER = VoiceInterviewManager()
