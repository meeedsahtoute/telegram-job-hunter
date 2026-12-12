"""Multi-user SQLite persistence with Ghost Job fingerprinting & Follow-Up CRM."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

from config import (
    DB_PATH,
    DEFAULT_USER_SKILLS,
    FOLLOWUP_DAYS,
    MAX_SEEN_IDS,
    MIN_MATCH_SCORE,
    OWNER_PROFILE,
    SEEN_JOBS_PATH,
)
from core.intelligence import normalize_company
from sources.models import JobListing


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def compute_job_hash(url: str, fallback_id: str = "") -> str:
    normalized = (url or fallback_id or "").strip().rstrip("/").lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:24]


def compute_job_fingerprint(company: str, title: str) -> str:
    """Normalize (company, title) to catch recurring reposts across URLs."""
    comp = re.sub(r"[^a-z0-9]+", " ", (company or "").lower()).strip()
    t = re.sub(r"^\s*\[[^\]]+\]\s*", "", (title or "").lower()).strip()
    if comp and t.endswith(f"- {comp}"):
        t = t[: -len(comp) - 2].strip()
    t_norm = re.sub(r"[^a-z0-9]+", " ", t).strip()
    raw = f"{comp}|{t_norm}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:20]


@contextmanager
def _connect(db_path: Path = DB_PATH) -> Iterator[sqlite3.Connection]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def _ensure_columns(
    conn: sqlite3.Connection, table: str, column_defs: dict[str, str]
) -> None:
    existing = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    for col, ddl in column_defs.items():
        if col not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


def _create_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            chat_id TEXT PRIMARY KEY,
            username TEXT DEFAULT '',
            first_name TEXT DEFAULT '',
            skills_json TEXT NOT NULL,
            mode TEXT NOT NULL DEFAULT 'all',
            min_score INTEGER NOT NULL DEFAULT 70,
            portfolio_url TEXT NOT NULL,
            alerts_enabled INTEGER NOT NULL DEFAULT 1,
            full_name TEXT DEFAULT '',
            location TEXT DEFAULT '',
            email TEXT DEFAULT '',
            github_url TEXT DEFAULT '',
            linkedin_url TEXT DEFAULT '',
            linkedin_window TEXT DEFAULT 'r3600',
            ai_enabled INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS jobs (
            job_hash TEXT PRIMARY KEY,
            job_id TEXT DEFAULT '',
            source TEXT NOT NULL,
            title TEXT NOT NULL,
            url TEXT NOT NULL,
            apply_url TEXT DEFAULT '',
            company TEXT DEFAULT '',
            contact_method TEXT DEFAULT 'direct_apply',
            contact_value TEXT DEFAULT '',
            budget TEXT DEFAULT '',
            posted_at TEXT DEFAULT '',
            raw_tags TEXT DEFAULT '[]',
            description TEXT DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active',
            first_seen_at TEXT DEFAULT '',
            seen_count INTEGER NOT NULL DEFAULT 1,
            fingerprint TEXT DEFAULT '',
            location TEXT DEFAULT '',
            applicant_count INTEGER,
            low_competition INTEGER NOT NULL DEFAULT 0,
            posted_ago TEXT DEFAULT '',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS user_leads (
            chat_id TEXT NOT NULL,
            job_hash TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'sent',
            score INTEGER NOT NULL DEFAULT 0,
            darija_summary TEXT DEFAULT '',
            custom_pitch TEXT DEFAULT '',
            telegram_message_id INTEGER,
            applied_at TEXT DEFAULT '',
            follow_up_due TEXT DEFAULT '',
            followup_sent INTEGER NOT NULL DEFAULT 0,
            fit_summary TEXT DEFAULT '',
            missing_skills_json TEXT DEFAULT '[]',
            salary_extracted TEXT DEFAULT '',
            remote_eligibility TEXT DEFAULT '',
            updated_at TEXT NOT NULL,
            PRIMARY KEY (chat_id, job_hash)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS blacklisted_companies (
            chat_id TEXT NOT NULL,
            company_norm TEXT NOT NULL,
            company_display TEXT NOT NULL,
            created_at TEXT NOT NULL,
            PRIMARY KEY (chat_id, company_norm)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS metrics (
            key TEXT PRIMARY KEY,
            value INTEGER NOT NULL DEFAULT 0
        )
        """
    )

    # Auto-migrate older v2 databases safely
    _ensure_columns(
        conn,
        "users",
        {
            "full_name": "TEXT DEFAULT ''",
            "location": "TEXT DEFAULT ''",
            "email": "TEXT DEFAULT ''",
            "github_url": "TEXT DEFAULT ''",
            "linkedin_url": "TEXT DEFAULT ''",
            "linkedin_window": "TEXT DEFAULT 'r3600'",
            "ai_enabled": "INTEGER NOT NULL DEFAULT 1",
        },
    )
    _ensure_columns(
        conn,
        "jobs",
        {
            "first_seen_at": "TEXT DEFAULT ''",
            "seen_count": "INTEGER NOT NULL DEFAULT 1",
            "fingerprint": "TEXT DEFAULT ''",
            "location": "TEXT DEFAULT ''",
            "applicant_count": "INTEGER",
            "low_competition": "INTEGER NOT NULL DEFAULT 0",
            "posted_ago": "TEXT DEFAULT ''",
        },
    )
    _ensure_columns(
        conn,
        "user_leads",
        {
            "applied_at": "TEXT DEFAULT ''",
            "follow_up_due": "TEXT DEFAULT ''",
            "followup_sent": "INTEGER NOT NULL DEFAULT 0",
            "fit_summary": "TEXT DEFAULT ''",
            "missing_skills_json": "TEXT DEFAULT '[]'",
            "salary_extracted": "TEXT DEFAULT ''",
            "remote_eligibility": "TEXT DEFAULT ''",
            "gmail_status_note": "TEXT DEFAULT ''",
        },
    )

    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_job_id ON jobs(job_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_fingerprint ON jobs(fingerprint)")
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_user_leads_status ON user_leads(chat_id, status)"
    )

    # Backfill first_seen_at / fingerprint if migrated
    conn.execute(
        "UPDATE jobs SET first_seen_at = created_at WHERE COALESCE(first_seen_at, '') = ''"
    )

    for key in (
        "total_scanned",
        "paywalls_filtered",
        "non_dev_filtered",
        "leads_sent",
        "ghost_flagged",
    ):
        conn.execute("INSERT OR IGNORE INTO metrics(key, value) VALUES (?, 0)", (key,))


def init_db(db_path: Path = DB_PATH) -> None:
    """Initialize multi-user schema, migrating legacy tables or seen_jobs.json if needed."""
    with _connect(db_path) as conn:
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()]
        if cols and "job_hash" not in cols:
            conn.execute("ALTER TABLE jobs RENAME TO legacy_jobs_v1")
            _create_tables(conn)
            now = _utc_now()
            for row in conn.execute("SELECT * FROM legacy_jobs_v1").fetchall():
                row_d = dict(row)
                url = str(row_d.get("url") or row_d.get("job_id") or "")
                j_hash = str(row_d.get("url_hash") or "")[:24] or compute_job_hash(
                    url, str(row_d.get("job_id") or "")
                )
                title = str(row_d.get("title") or url)
                created = str(row_d.get("created_at") or now)
                conn.execute(
                    """
                    INSERT OR IGNORE INTO jobs(
                        job_hash, job_id, source, title, url, apply_url, company,
                        contact_method, contact_value, budget, posted_at, raw_tags,
                        description, status, first_seen_at, seen_count, fingerprint,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, '', ?, ?, ?, '', '[]', '', ?, ?, 1, ?, ?, ?)
                    """,
                    (
                        j_hash,
                        str(row_d.get("job_id") or j_hash),
                        str(row_d.get("source") or "legacy"),
                        title,
                        url,
                        str(row_d.get("apply_url") or ""),
                        str(row_d.get("contact_method") or "direct_apply"),
                        str(row_d.get("extracted_email") or ""),
                        str(row_d.get("budget") or ""),
                        str(row_d.get("status") or "legacy"),
                        created,
                        compute_job_fingerprint("", title),
                        created,
                        str(row_d.get("updated_at") or now),
                    ),
                )
            conn.execute("DROP TABLE IF EXISTS legacy_jobs_v1")
        else:
            _create_tables(conn)

        count_row = conn.execute("SELECT COUNT(*) AS c FROM jobs").fetchone()
        if count_row and int(count_row["c"]) == 0 and SEEN_JOBS_PATH.exists():
            try:
                legacy = json.loads(SEEN_JOBS_PATH.read_text(encoding="utf-8"))
                if isinstance(legacy, list):
                    now = _utc_now()
                    for old_id in legacy:
                        key = str(old_id).strip()
                        if not key:
                            continue
                        j_hash = compute_job_hash(key, key)
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO jobs(
                                job_hash, job_id, source, title, url, status,
                                first_seen_at, seen_count, fingerprint, created_at, updated_at
                            ) VALUES (?, ?, 'legacy', ?, ?, 'legacy_seen', ?, 1, ?, ?, ?)
                            """,
                            (j_hash, key, key, key, now, compute_job_fingerprint("", key), now, now),
                        )
            except (OSError, json.JSONDecodeError):
                pass
        conn.commit()


def _row_to_user(row: sqlite3.Row) -> dict[str, Any]:
    data = dict(row)
    try:
        skills = json.loads(data.get("skills_json") or "[]")
        if not isinstance(skills, list):
            skills = list(DEFAULT_USER_SKILLS)
    except json.JSONDecodeError:
        skills = list(DEFAULT_USER_SKILLS)
    data["skills"] = skills
    data["alerts_enabled"] = bool(data.get("alerts_enabled", 1))
    data["ai_enabled"] = bool(data.get("ai_enabled", 1))
    data["linkedin_window"] = str(data.get("linkedin_window") or "r3600")
    data["full_name"] = data.get("full_name") or OWNER_PROFILE["full_name"]
    data["location"] = data.get("location") or OWNER_PROFILE["location"]
    data["email"] = data.get("email") or OWNER_PROFILE["email"]
    data["github_url"] = data.get("github_url") or OWNER_PROFILE["github_url"]
    data["linkedin_url"] = data.get("linkedin_url") or OWNER_PROFILE["linkedin_url"]
    data["portfolio_url"] = data.get("portfolio_url") or OWNER_PROFILE["portfolio_url"]
    return data


def get_or_create_user(
    chat_id: str,
    username: str = "",
    first_name: str = "",
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    init_db(db_path)
    cid = str(chat_id).strip()
    now = _utc_now()
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM users WHERE chat_id = ?", (cid,)).fetchone()
        if row:
            if (username and username != row["username"]) or (
                first_name and first_name != row["first_name"]
            ):
                conn.execute(
                    "UPDATE users SET username = COALESCE(NULLIF(?, ''), username), "
                    "first_name = COALESCE(NULLIF(?, ''), first_name), updated_at = ? WHERE chat_id = ?",
                    (username, first_name, now, cid),
                )
                conn.commit()
                row = conn.execute("SELECT * FROM users WHERE chat_id = ?", (cid,)).fetchone()
            return _row_to_user(row)

        conn.execute(
            """
            INSERT INTO users(
                chat_id, username, first_name, skills_json, mode,
                min_score, portfolio_url, alerts_enabled, full_name, location,
                email, github_url, linkedin_url, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 'all', ?, ?, 1, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                cid,
                username,
                first_name,
                json.dumps(DEFAULT_USER_SKILLS),
                MIN_MATCH_SCORE,
                OWNER_PROFILE["portfolio_url"],
                OWNER_PROFILE["full_name"],
                OWNER_PROFILE["location"],
                OWNER_PROFILE["email"],
                OWNER_PROFILE["github_url"],
                OWNER_PROFILE["linkedin_url"],
                now,
                now,
            ),
        )
        conn.commit()
        created = conn.execute("SELECT * FROM users WHERE chat_id = ?", (cid,)).fetchone()
        return _row_to_user(created)


def list_alert_users(db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    init_db(db_path)
    default_cid = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if default_cid:
        get_or_create_user(default_cid, db_path=db_path)
    with _connect(db_path) as conn:
        rows = conn.execute("SELECT * FROM users WHERE alerts_enabled = 1").fetchall()
        return [_row_to_user(r) for r in rows]


def toggle_user_skill(chat_id: str, skill_key: str, db_path: Path = DB_PATH) -> dict[str, Any]:
    user = get_or_create_user(chat_id, db_path=db_path)
    skills = list(user["skills"])
    if skill_key in skills:
        if len(skills) > 1:
            skills.remove(skill_key)
    else:
        skills.append(skill_key)
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE users SET skills_json = ?, updated_at = ? WHERE chat_id = ?",
            (json.dumps(skills), _utc_now(), str(chat_id)),
        )
        conn.commit()
    return get_or_create_user(chat_id, db_path=db_path)


def set_user_mode(chat_id: str, mode: str, db_path: Path = DB_PATH) -> dict[str, Any]:
    get_or_create_user(chat_id, db_path=db_path)
    clean_mode = mode if mode in ("all", "direct", "bounties", "remote") else "all"
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE users SET mode = ?, updated_at = ? WHERE chat_id = ?",
            (clean_mode, _utc_now(), str(chat_id)),
        )
        conn.commit()
    return get_or_create_user(chat_id, db_path=db_path)


def set_user_portfolio(chat_id: str, portfolio_url: str, db_path: Path = DB_PATH) -> dict[str, Any]:
    get_or_create_user(chat_id, db_path=db_path)
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE users SET portfolio_url = ?, updated_at = ? WHERE chat_id = ?",
            (portfolio_url.strip(), _utc_now(), str(chat_id)),
        )
        conn.commit()
    return get_or_create_user(chat_id, db_path=db_path)


def set_user_profile(
    chat_id: str,
    *,
    full_name: str = "",
    email: str = "",
    portfolio_url: str = "",
    github_url: str = "",
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    get_or_create_user(chat_id, db_path=db_path)
    with _connect(db_path) as conn:
        conn.execute(
            """
            UPDATE users SET
                full_name = COALESCE(NULLIF(?, ''), full_name),
                email = COALESCE(NULLIF(?, ''), email),
                portfolio_url = COALESCE(NULLIF(?, ''), portfolio_url),
                github_url = COALESCE(NULLIF(?, ''), github_url),
                updated_at = ?
            WHERE chat_id = ?
            """,
            (full_name.strip(), email.strip(), portfolio_url.strip(), github_url.strip(), _utc_now(), str(chat_id)),
        )
        conn.commit()
    return get_or_create_user(chat_id, db_path=db_path)


def toggle_user_alerts(chat_id: str, db_path: Path = DB_PATH) -> dict[str, Any]:
    user = get_or_create_user(chat_id, db_path=db_path)
    next_val = 0 if user["alerts_enabled"] else 1
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE users SET alerts_enabled = ?, updated_at = ? WHERE chat_id = ?",
            (next_val, _utc_now(), str(chat_id)),
        )
        conn.commit()
    return get_or_create_user(chat_id, db_path=db_path)


def set_user_min_score(chat_id: str, min_score: int, db_path: Path = DB_PATH) -> dict[str, Any]:
    get_or_create_user(chat_id, db_path=db_path)
    bounded = max(40, min(95, int(min_score)))
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE users SET min_score = ?, updated_at = ? WHERE chat_id = ?",
            (bounded, _utc_now(), str(chat_id)),
        )
        conn.commit()
    return get_or_create_user(chat_id, db_path=db_path)


def toggle_user_ai_enabled(chat_id: str, db_path: Path = DB_PATH) -> dict[str, Any]:
    user = get_or_create_user(chat_id, db_path=db_path)
    next_val = 0 if user.get("ai_enabled", True) else 1
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE users SET ai_enabled = ?, updated_at = ? WHERE chat_id = ?",
            (next_val, _utc_now(), str(chat_id)),
        )
        conn.commit()
    return get_or_create_user(chat_id, db_path=db_path)


def set_user_linkedin_window(
    chat_id: str, window: str, db_path: Path = DB_PATH
) -> dict[str, Any]:
    get_or_create_user(chat_id, db_path=db_path)
    clean_win = window if window in ("r3600", "r21600", "r86400") else "r3600"
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE users SET linkedin_window = ?, updated_at = ? WHERE chat_id = ?",
            (clean_win, _utc_now(), str(chat_id)),
        )
        conn.commit()
    return get_or_create_user(chat_id, db_path=db_path)


def upsert_job_pool(
    job: JobListing, status: str = "active", db_path: Path = DB_PATH
) -> str:
    """Insert or update a job in the deduplicated pool, tracking first_seen_at & seen_count."""
    init_db(db_path)
    j_hash = compute_job_hash(job.url, job.id)
    fp = compute_job_fingerprint(job.author, job.title)
    now = _utc_now()
    contact_value = job.extracted_email or (
        job.author if job.contact_method == "reddit_dm" else job.apply_url
    )
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO jobs(
                job_hash, job_id, source, title, url, apply_url, company,
                contact_method, contact_value, budget, posted_at, raw_tags,
                description, status, first_seen_at, seen_count, fingerprint,
                location, applicant_count, low_competition, posted_ago,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_hash) DO UPDATE SET
                apply_url = excluded.apply_url,
                contact_method = excluded.contact_method,
                contact_value = CASE WHEN excluded.contact_value != '' THEN excluded.contact_value ELSE jobs.contact_value END,
                budget = CASE WHEN excluded.budget != '' THEN excluded.budget ELSE jobs.budget END,
                description = CASE WHEN length(excluded.description) > length(COALESCE(jobs.description, '')) THEN excluded.description ELSE jobs.description END,
                status = CASE WHEN jobs.status = 'active' THEN excluded.status ELSE jobs.status END,
                seen_count = COALESCE(jobs.seen_count, 1) + 1,
                fingerprint = COALESCE(NULLIF(jobs.fingerprint, ''), excluded.fingerprint),
                first_seen_at = COALESCE(NULLIF(jobs.first_seen_at, ''), excluded.first_seen_at),
                location = COALESCE(NULLIF(excluded.location, ''), jobs.location),
                applicant_count = COALESCE(excluded.applicant_count, jobs.applicant_count),
                low_competition = MAX(COALESCE(jobs.low_competition, 0), excluded.low_competition),
                posted_ago = COALESCE(NULLIF(excluded.posted_ago, ''), jobs.posted_ago),
                updated_at = excluded.updated_at
            """,
            (
                j_hash,
                job.id,
                job.source,
                job.title,
                job.url,
                job.apply_url,
                job.author,
                job.contact_method,
                contact_value or "",
                job.budget,
                job.published,
                json.dumps(job.tags),
                job.description,
                status,
                now,
                fp,
                job.location or "",
                job.applicant_count,
                1 if job.low_competition else 0,
                job.posted_ago or "",
                now,
                now,
            ),
        )
        conn.commit()
    return j_hash


def get_pool_ghost_history(
    jobs: list[JobListing], db_path: Path = DB_PATH
) -> dict[str, tuple[str, int]]:
    """Return fingerprint -> (earliest_seen_iso, total_seen_count) for ghost detection."""
    init_db(db_path)
    fps = {compute_job_fingerprint(j.author, j.title) for j in jobs}
    if not fps:
        return {}
    history: dict[str, tuple[str, int]] = {}
    with _connect(db_path) as conn:
        for fp in fps:
            row = conn.execute(
                """
                SELECT MIN(COALESCE(NULLIF(first_seen_at, ''), created_at)) AS earliest,
                       SUM(COALESCE(seen_count, 1)) AS total_seen
                FROM jobs WHERE fingerprint = ?
                """,
                (fp,),
            ).fetchone()
            if row and row["earliest"]:
                history[fp] = (str(row["earliest"]), int(row["total_seen"] or 1))
    return history


def get_job_for_cv(job_hash: str, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    init_db(db_path)
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM jobs WHERE job_hash = ?", (job_hash,)).fetchone()
        if not row:
            return None
        data = dict(row)
        try:
            data["tags"] = json.loads(data.get("raw_tags") or "[]")
        except json.JSONDecodeError:
            data["tags"] = []
        return data


def get_unseen_jobs_for_user(
    chat_id: str, jobs: list[JobListing], db_path: Path = DB_PATH
) -> list[JobListing]:
    init_db(db_path)
    cid = str(chat_id)
    with _connect(db_path) as conn:
        seen_hashes = {
            r["job_hash"]
            for r in conn.execute(
                "SELECT job_hash FROM user_leads WHERE chat_id = ?", (cid,)
            ).fetchall()
        }
        legacy_blocked = {
            r["job_hash"]
            for r in conn.execute(
                "SELECT job_hash FROM jobs WHERE status LIKE 'rejected_%' OR status = 'legacy_seen'"
            ).fetchall()
        }

    unseen: list[JobListing] = []
    batch_hashes: set[str] = set()
    for job in jobs:
        j_hash = compute_job_hash(job.url, job.id)
        if j_hash in seen_hashes or j_hash in legacy_blocked or j_hash in batch_hashes:
            continue
        batch_hashes.add(j_hash)
        unseen.append(job)
    return unseen


def record_user_lead(
    chat_id: str,
    job: JobListing,
    analysis: dict[str, Any],
    status: str = "sent",
    telegram_message_id: int | None = None,
    now_dt: datetime | None = None,
    db_path: Path = DB_PATH,
) -> str:
    j_hash = upsert_job_pool(job, status="active", db_path=db_path)
    ref_dt = now_dt or datetime.now(timezone.utc)
    now = ref_dt.isoformat()
    applied_at = now if status == "applied" else ""
    follow_up_due = (
        (ref_dt + timedelta(days=FOLLOWUP_DAYS)).isoformat() if status == "applied" else ""
    )
    missing_json = json.dumps(list(analysis.get("missing_skills") or []))
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO user_leads(
                chat_id, job_hash, status, score, darija_summary,
                custom_pitch, telegram_message_id, applied_at, follow_up_due,
                followup_sent, fit_summary, missing_skills_json, salary_extracted,
                remote_eligibility, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)
            ON CONFLICT(chat_id, job_hash) DO UPDATE SET
                status = excluded.status,
                score = excluded.score,
                darija_summary = excluded.darija_summary,
                custom_pitch = excluded.custom_pitch,
                telegram_message_id = COALESCE(excluded.telegram_message_id, user_leads.telegram_message_id),
                applied_at = CASE WHEN excluded.status = 'applied' AND COALESCE(user_leads.applied_at, '') = '' THEN excluded.applied_at ELSE user_leads.applied_at END,
                follow_up_due = CASE WHEN excluded.status = 'applied' AND COALESCE(user_leads.follow_up_due, '') = '' THEN excluded.follow_up_due ELSE user_leads.follow_up_due END,
                fit_summary = excluded.fit_summary,
                missing_skills_json = excluded.missing_skills_json,
                salary_extracted = excluded.salary_extracted,
                remote_eligibility = excluded.remote_eligibility,
                updated_at = excluded.updated_at
            """,
            (
                str(chat_id),
                j_hash,
                status,
                int(analysis.get("match_score") or 0),
                str(analysis.get("darija_summary") or ""),
                str(analysis.get("custom_pitch") or ""),
                telegram_message_id,
                applied_at,
                follow_up_due,
                str(analysis.get("fit_summary") or ""),
                missing_json,
                str(analysis.get("salary_extracted") or ""),
                str(analysis.get("remote_eligibility") or ""),
                now,
            ),
        )
        conn.commit()
    return j_hash


def update_user_lead_status(
    chat_id: str,
    job_hash: str,
    status: str,
    now_dt: datetime | None = None,
    db_path: Path = DB_PATH,
) -> dict[str, Any] | None:
    """Update lead status ('applied', 'saved', 'skipped') and schedule +5d follow_up_due."""
    init_db(db_path)
    cid = str(chat_id)
    ref_dt = now_dt or datetime.now(timezone.utc)
    now = ref_dt.isoformat()
    follow_up_due = (ref_dt + timedelta(days=FOLLOWUP_DAYS)).isoformat()
    with _connect(db_path) as conn:
        if status == "applied":
            conn.execute(
                """
                UPDATE user_leads
                SET status = ?,
                    applied_at = CASE WHEN COALESCE(applied_at, '') = '' THEN ? ELSE applied_at END,
                    follow_up_due = CASE WHEN COALESCE(follow_up_due, '') = '' THEN ? ELSE follow_up_due END,
                    updated_at = ?
                WHERE chat_id = ? AND job_hash = ?
                """,
                (status, now, follow_up_due, now, cid, job_hash),
            )
        else:
            conn.execute(
                "UPDATE user_leads SET status = ?, updated_at = ? WHERE chat_id = ? AND job_hash = ?",
                (status, now, cid, job_hash),
            )
        conn.commit()
        row = conn.execute(
            """
            SELECT ul.*, j.source, j.title, j.url, j.apply_url, j.company,
                   j.contact_method, j.contact_value, j.budget, j.posted_at,
                   j.location, j.applicant_count, j.low_competition, j.posted_ago
            FROM user_leads ul
            JOIN jobs j ON j.job_hash = ul.job_hash
            WHERE ul.chat_id = ? AND ul.job_hash = ?
            """,
            (cid, job_hash),
        ).fetchone()
        if not row:
            return None
        data = dict(row)
        try:
            data["missing_skills"] = json.loads(data.get("missing_skills_json") or "[]")
        except json.JSONDecodeError:
            data["missing_skills"] = []
        return data


def get_due_followups(
    chat_id: str | None = None,
    days: int = FOLLOWUP_DAYS,
    now: datetime | None = None,
    db_path: Path = DB_PATH,
) -> list[dict[str, Any]]:
    """Return applied leads whose 5-day follow_up_due has elapsed and followup_sent == 0."""
    init_db(db_path)
    ref = now or datetime.now(timezone.utc)
    ref_iso = ref.isoformat()
    cutoff = (ref - timedelta(days=days)).isoformat()
    with _connect(db_path) as conn:
        query = """
            SELECT ul.*, j.source, j.title, j.url, j.apply_url, j.company,
                   j.contact_method, j.contact_value, j.budget,
                   u.full_name, u.portfolio_url
            FROM user_leads ul
            JOIN jobs j ON j.job_hash = ul.job_hash
            LEFT JOIN users u ON u.chat_id = ul.chat_id
            WHERE ul.status = 'applied'
              AND COALESCE(ul.followup_sent, 0) = 0
              AND (
                  (COALESCE(ul.follow_up_due, '') != '' AND ul.follow_up_due <= ?)
                  OR (COALESCE(ul.applied_at, '') != '' AND ul.applied_at <= ?)
              )
        """
        params: list[Any] = [ref_iso, cutoff]
        if chat_id:
            query += " AND ul.chat_id = ?"
            params.append(str(chat_id))
        query += " ORDER BY ul.applied_at ASC LIMIT 15"
        rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]


def blacklist_company(
    chat_id: str, company_name: str, db_path: Path = DB_PATH
) -> str:
    """Persistently blacklist a company for this user and return normalized name."""
    init_db(db_path)
    norm = normalize_company(company_name)
    if not norm:
        return ""
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO blacklisted_companies(chat_id, company_norm, company_display, created_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(chat_id, company_norm) DO UPDATE SET
                company_display = excluded.company_display
            """,
            (str(chat_id), norm, company_name.strip(), _utc_now()),
        )
        conn.commit()
    return norm


def get_blacklisted_companies(
    chat_id: str, db_path: Path = DB_PATH
) -> list[dict[str, str]]:
    init_db(db_path)
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT company_norm, company_display, created_at FROM blacklisted_companies "
            "WHERE chat_id = ? ORDER BY created_at DESC",
            (str(chat_id),),
        ).fetchall()
        return [dict(r) for r in rows]


def get_blacklisted_company_norms(
    chat_id: str, db_path: Path = DB_PATH
) -> set[str]:
    return {r["company_norm"] for r in get_blacklisted_companies(chat_id, db_path=db_path)}


def unblacklist_company(
    chat_id: str, company_name: str, db_path: Path = DB_PATH
) -> bool:
    """Remove a company from the user's blacklist."""
    init_db(db_path)
    norm = normalize_company(company_name)
    if not norm:
        return False
    with _connect(db_path) as conn:
        cur = conn.execute(
            "DELETE FROM blacklisted_companies WHERE chat_id = ? AND company_norm = ?",
            (str(chat_id), norm),
        )
        conn.commit()
        return cur.rowcount > 0


def get_pipeline_summary(
    chat_id: str, db_path: Path = DB_PATH
) -> dict[str, Any]:
    """Return active applied leads, pending 5-day follow-ups, and blacklisted companies."""
    init_db(db_path)
    cid = str(chat_id)
    with _connect(db_path) as conn:
        applied_rows = [
            dict(r)
            for r in conn.execute(
                """
                SELECT ul.job_hash, ul.score, ul.applied_at, ul.follow_up_due, ul.followup_sent,
                       ul.status, ul.gmail_status_note, j.title, j.company, j.source, j.url
                FROM user_leads ul
                JOIN jobs j ON j.job_hash = ul.job_hash
                WHERE ul.chat_id = ? AND ul.status IN ('applied', 'interview', 'ghosted', 'rejected', 'scam_flagged')
                ORDER BY ul.updated_at DESC
                LIMIT 20
                """,
                (cid,),
            ).fetchall()
        ]
    active_applied = [r for r in applied_rows if r.get("status") == "applied"]
    interviews = [r for r in applied_rows if r.get("status") == "interview"]
    ghosted = [r for r in applied_rows if r.get("status") == "ghosted"]
    pending_followups = [r for r in active_applied if not int(r.get("followup_sent") or 0)]
    blacklisted = get_blacklisted_companies(cid, db_path=db_path)
    return {
        "applied_jobs": applied_rows,
        "active_applied": active_applied,
        "interviews": interviews,
        "ghosted_jobs": ghosted,
        "pending_followups": pending_followups,
        "blacklisted_companies": blacklisted,
    }


def get_applied_leads_for_sync(
    chat_id: str | None = None, db_path: Path = DB_PATH
) -> list[dict[str, Any]]:
    """Return applied leads with company & timestamp for Gmail IMAP matching and 30d ghosting."""
    init_db(db_path)
    with _connect(db_path) as conn:
        query = """
            SELECT ul.*, j.source, j.title, j.url, j.apply_url, j.company,
                   j.contact_method, j.contact_value
            FROM user_leads ul
            JOIN jobs j ON j.job_hash = ul.job_hash
            WHERE ul.status = 'applied'
        """
        params: list[Any] = []
        if chat_id:
            query += " AND ul.chat_id = ?"
            params.append(str(chat_id))
        query += " ORDER BY ul.applied_at DESC LIMIT 100"
        rows = conn.execute(query, params).fetchall()
        return [dict(r) for r in rows]


def update_lead_crm_outcome(
    chat_id: str,
    job_hash: str,
    status: str,
    note: str = "",
    db_path: Path = DB_PATH,
) -> dict[str, Any] | None:
    """Update a lead's CRM outcome ('interview', 'rejected', 'ghosted', 'scam_flagged')."""
    init_db(db_path)
    now = _utc_now()
    with _connect(db_path) as conn:
        conn.execute(
            """
            UPDATE user_leads
            SET status = ?, gmail_status_note = ?, updated_at = ?
            WHERE chat_id = ? AND job_hash = ?
            """,
            (status, note[:240], now, str(chat_id), job_hash),
        )
        conn.commit()
        row = conn.execute(
            """
            SELECT ul.*, j.source, j.title, j.url, j.apply_url, j.company
            FROM user_leads ul
            JOIN jobs j ON j.job_hash = ul.job_hash
            WHERE ul.chat_id = ? AND ul.job_hash = ?
            """,
            (str(chat_id), job_hash),
        ).fetchone()
        return dict(row) if row else None


def mark_stale_applied_as_ghosted(
    chat_id: str | None = None,
    days: int = 30,
    now: datetime | None = None,
    db_path: Path = DB_PATH,
) -> list[dict[str, Any]]:
    """Auto-mark applied leads with no reply after `days` (default 30) as 'ghosted'."""
    init_db(db_path)
    ref = now or datetime.now(timezone.utc)
    cutoff = (ref - timedelta(days=days)).isoformat()
    now_iso = ref.isoformat()
    with _connect(db_path) as conn:
        query = """
            SELECT ul.chat_id, ul.job_hash, ul.applied_at, j.title, j.company
            FROM user_leads ul
            JOIN jobs j ON j.job_hash = ul.job_hash
            WHERE ul.status = 'applied'
              AND COALESCE(ul.applied_at, '') != ''
              AND ul.applied_at <= ?
        """
        params: list[Any] = [cutoff]
        if chat_id:
            query += " AND ul.chat_id = ?"
            params.append(str(chat_id))
        stale = [dict(r) for r in conn.execute(query, params).fetchall()]
        for item in stale:
            conn.execute(
                """
                UPDATE user_leads
                SET status = 'ghosted',
                    gmail_status_note = 'No reply after 30d',
                    updated_at = ?
                WHERE chat_id = ? AND job_hash = ?
                """,
                (now_iso, item["chat_id"], item["job_hash"]),
            )
        conn.commit()
        return stale


def find_job_for_interview(
    query: str, db_path: Path = DB_PATH
) -> dict[str, Any] | None:
    """Resolve a job_hash, job_id, or company/title query for /interview."""
    init_db(db_path)
    q = (query or "").strip()
    if not q:
        return None
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM jobs WHERE job_hash = ? OR job_id = ? LIMIT 1",
            (q, q),
        ).fetchone()
        if not row:
            like = f"%{q}%"
            row = conn.execute(
                "SELECT * FROM jobs WHERE title LIKE ? OR company LIKE ? ORDER BY updated_at DESC LIMIT 1",
                (like, like),
            ).fetchone()
        if not row:
            return None
        data = dict(row)
        try:
            data["tags"] = json.loads(data.get("raw_tags") or "[]")
        except json.JSONDecodeError:
            data["tags"] = []
        return data


def mark_followup_sent(chat_id: str, job_hash: str, db_path: Path = DB_PATH) -> None:
    init_db(db_path)
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE user_leads SET followup_sent = 1, updated_at = ? WHERE chat_id = ? AND job_hash = ?",
            (_utc_now(), str(chat_id), job_hash),
        )
        conn.commit()


def get_saved_leads(
    chat_id: str, limit: int = 10, db_path: Path = DB_PATH
) -> list[dict[str, Any]]:
    init_db(db_path)
    with _connect(db_path) as conn:
        rows = conn.execute(
            """
            SELECT ul.*, j.source, j.title, j.url, j.apply_url, j.company,
                   j.contact_method, j.contact_value, j.budget, j.posted_at
            FROM user_leads ul
            JOIN jobs j ON j.job_hash = ul.job_hash
            WHERE ul.chat_id = ? AND ul.status = 'saved'
            ORDER BY ul.updated_at DESC
            LIMIT ?
            """,
            (str(chat_id), limit),
        ).fetchall()
        return [dict(r) for r in rows]


def increment_metric(key: str, amount: int = 1, db_path: Path = DB_PATH) -> None:
    if amount <= 0:
        return
    init_db(db_path)
    with _connect(db_path) as conn:
        conn.execute(
            "INSERT INTO metrics(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = value + excluded.value",
            (key, amount),
        )
        conn.commit()


def get_stats(chat_id: str | None = None, db_path: Path = DB_PATH) -> dict[str, int]:
    init_db(db_path)
    with _connect(db_path) as conn:
        metrics = {
            r["key"]: int(r["value"])
            for r in conn.execute("SELECT key, value FROM metrics").fetchall()
        }
        pool_count = int(conn.execute("SELECT COUNT(*) AS c FROM jobs").fetchone()["c"])
        users_count = int(conn.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"])

        if chat_id:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS c FROM user_leads WHERE chat_id = ? GROUP BY status",
                (str(chat_id),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS c FROM user_leads GROUP BY status"
            ).fetchall()
        by_status = {r["status"]: int(r["c"]) for r in rows}

    return {
        "total_scanned": metrics.get("total_scanned", 0),
        "paywalls_filtered": metrics.get("paywalls_filtered", 0),
        "non_dev_filtered": metrics.get("non_dev_filtered", 0),
        "leads_sent": metrics.get("leads_sent", 0),
        "ghost_flagged": metrics.get("ghost_flagged", 0),
        "applied_count": by_status.get("applied", 0),
        "interview_count": by_status.get("interview", 0),
        "rejected_count": by_status.get("rejected", 0),
        "ghosted_count": by_status.get("ghosted", 0),
        "saved_count": by_status.get("saved", 0),
        "skipped_count": by_status.get("skipped", 0),
        "sent_count": by_status.get("sent", 0),
        "total_tracked": pool_count,
        "total_users": users_count,
    }


def sync_seen_json(db_path: Path = DB_PATH, json_path: Path = SEEN_JOBS_PATH) -> None:
    init_db(db_path)
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT job_id, job_hash FROM jobs ORDER BY updated_at DESC LIMIT ?",
            (MAX_SEEN_IDS,),
        ).fetchall()
    ids = [str(r["job_id"] or r["job_hash"]) for r in reversed(rows) if (r["job_id"] or r["job_hash"])]
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(ids, indent=2) + "\n", encoding="utf-8")
