"""Multi-user SQLite persistence for users, deduplicated job pool, leads, and stats."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from config import (
    DB_PATH,
    DEFAULT_USER_SKILLS,
    MAX_SEEN_IDS,
    MIN_MATCH_SCORE,
    PORTFOLIO_URL,
    SEEN_JOBS_PATH,
)
from sources.models import JobListing


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def compute_job_hash(url: str, fallback_id: str = "") -> str:
    normalized = (url or fallback_id or "").strip().rstrip("/").lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:24]


@contextmanager
def _connect(db_path: Path = DB_PATH) -> Iterator[sqlite3.Connection]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def _create_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS users (
            chat_id TEXT PRIMARY KEY,
            username TEXT DEFAULT '',
            first_name TEXT DEFAULT '',
            skills_json TEXT NOT NULL,
            mode TEXT NOT NULL DEFAULT 'all',
            min_score INTEGER NOT NULL DEFAULT 65,
            portfolio_url TEXT NOT NULL,
            alerts_enabled INTEGER NOT NULL DEFAULT 1,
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
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_job_id ON jobs(job_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status)")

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
            updated_at TEXT NOT NULL,
            PRIMARY KEY (chat_id, job_hash)
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_user_leads_status ON user_leads(chat_id, status)")

    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS metrics (
            key TEXT PRIMARY KEY,
            value INTEGER NOT NULL DEFAULT 0
        )
        """
    )
    for key in (
        "total_scanned",
        "paywalls_filtered",
        "non_dev_filtered",
        "leads_sent",
    ):
        conn.execute("INSERT OR IGNORE INTO metrics(key, value) VALUES (?, 0)", (key,))


def init_db(db_path: Path = DB_PATH) -> None:
    """Initialize multi-user schema, migrating legacy v1 tables or seen_jobs.json if needed."""
    with _connect(db_path) as conn:
        cols = [
            r["name"]
            for r in conn.execute("PRAGMA table_info(jobs)").fetchall()
        ]
        if cols and "job_hash" not in cols:
            conn.execute("ALTER TABLE jobs RENAME TO legacy_jobs_v1")
            _create_tables(conn)
            now = _utc_now()
            old_rows = conn.execute("SELECT * FROM legacy_jobs_v1").fetchall()
            for row in old_rows:
                row_d = dict(row)
                url = str(row_d.get("url") or row_d.get("job_id") or "")
                j_hash = str(row_d.get("url_hash") or "")[:24] or compute_job_hash(url, str(row_d.get("job_id") or ""))
                conn.execute(
                    """
                    INSERT OR IGNORE INTO jobs(
                        job_hash, job_id, source, title, url, apply_url, company,
                        contact_method, contact_value, budget, posted_at, raw_tags,
                        description, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, '', ?, ?, ?, '', '[]', '', ?, ?, ?)
                    """,
                    (
                        j_hash,
                        str(row_d.get("job_id") or j_hash),
                        str(row_d.get("source") or "legacy"),
                        str(row_d.get("title") or url),
                        url,
                        str(row_d.get("apply_url") or ""),
                        str(row_d.get("contact_method") or "direct_apply"),
                        str(row_d.get("extracted_email") or ""),
                        str(row_d.get("budget") or ""),
                        str(row_d.get("status") or "legacy"),
                        str(row_d.get("created_at") or now),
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
                                job_hash, job_id, source, title, url, status, created_at, updated_at
                            ) VALUES (?, ?, 'legacy', ?, ?, 'legacy_seen', ?, ?)
                            """,
                            (j_hash, key, key, key, now, now),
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
    return data


def get_or_create_user(
    chat_id: str,
    username: str = "",
    first_name: str = "",
    db_path: Path = DB_PATH,
) -> dict[str, Any]:
    """Return existing user profile or register a new multi-user profile."""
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
                min_score, portfolio_url, alerts_enabled, created_at, updated_at
            ) VALUES (?, ?, ?, ?, 'all', ?, ?, 1, ?, ?)
            """,
            (
                cid,
                username,
                first_name,
                json.dumps(DEFAULT_USER_SKILLS),
                MIN_MATCH_SCORE,
                PORTFOLIO_URL,
                now,
                now,
            ),
        )
        conn.commit()
        created = conn.execute("SELECT * FROM users WHERE chat_id = ?", (cid,)).fetchone()
        return _row_to_user(created)


def get_user(chat_id: str, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    init_db(db_path)
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM users WHERE chat_id = ?", (str(chat_id),)).fetchone()
        return _row_to_user(row) if row else None


def list_alert_users(db_path: Path = DB_PATH) -> list[dict[str, Any]]:
    """Return all users with alerts_enabled = 1 (ensuring env TELEGRAM_CHAT_ID is registered if set)."""
    init_db(db_path)
    default_cid = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if default_cid:
        get_or_create_user(default_cid, db_path=db_path)
    with _connect(db_path) as conn:
        rows = conn.execute("SELECT * FROM users WHERE alerts_enabled = 1").fetchall()
        return [_row_to_user(r) for r in rows]


def toggle_user_skill(
    chat_id: str, skill_key: str, db_path: Path = DB_PATH
) -> dict[str, Any]:
    user = get_or_create_user(chat_id, db_path=db_path)
    skills = list(user["skills"])
    if skill_key in skills:
        if len(skills) > 1:
            skills.remove(skill_key)
    else:
        skills.append(skill_key)
    now = _utc_now()
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE users SET skills_json = ?, updated_at = ? WHERE chat_id = ?",
            (json.dumps(skills), now, str(chat_id)),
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


def set_user_portfolio(
    chat_id: str, portfolio_url: str, db_path: Path = DB_PATH
) -> dict[str, Any]:
    get_or_create_user(chat_id, db_path=db_path)
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE users SET portfolio_url = ?, updated_at = ? WHERE chat_id = ?",
            (portfolio_url.strip(), _utc_now(), str(chat_id)),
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


def upsert_job_pool(
    job: JobListing, status: str = "active", db_path: Path = DB_PATH
) -> str:
    """Insert or update a job in the deduplicated global pool and return its job_hash."""
    init_db(db_path)
    j_hash = compute_job_hash(job.url, job.id)
    now = _utc_now()
    contact_value = job.extracted_email or (job.author if job.contact_method == "reddit_dm" else job.apply_url)
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO jobs(
                job_hash, job_id, source, title, url, apply_url, company,
                contact_method, contact_value, budget, posted_at, raw_tags,
                description, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_hash) DO UPDATE SET
                apply_url = excluded.apply_url,
                contact_method = excluded.contact_method,
                contact_value = CASE WHEN excluded.contact_value != '' THEN excluded.contact_value ELSE jobs.contact_value END,
                budget = CASE WHEN excluded.budget != '' THEN excluded.budget ELSE jobs.budget END,
                status = CASE WHEN jobs.status = 'active' THEN excluded.status ELSE jobs.status END,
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
                now,
            ),
        )
        conn.commit()
    return j_hash


def get_unseen_jobs_for_user(
    chat_id: str, jobs: list[JobListing], db_path: Path = DB_PATH
) -> list[JobListing]:
    """Return jobs from the batch that have not yet been sent or dismissed by this user."""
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
    db_path: Path = DB_PATH,
) -> str:
    j_hash = upsert_job_pool(job, status="active", db_path=db_path)
    now = _utc_now()
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO user_leads(
                chat_id, job_hash, status, score, darija_summary,
                custom_pitch, telegram_message_id, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(chat_id, job_hash) DO UPDATE SET
                status = excluded.status,
                score = excluded.score,
                darija_summary = excluded.darija_summary,
                custom_pitch = excluded.custom_pitch,
                telegram_message_id = COALESCE(excluded.telegram_message_id, user_leads.telegram_message_id),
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
                now,
            ),
        )
        conn.commit()
    return j_hash


def update_user_lead_status(
    chat_id: str, job_hash: str, status: str, db_path: Path = DB_PATH
) -> dict[str, Any] | None:
    """Update status ('applied', 'saved', 'skipped') and return joined lead + job data."""
    init_db(db_path)
    cid = str(chat_id)
    now = _utc_now()
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE user_leads SET status = ?, updated_at = ? WHERE chat_id = ? AND job_hash = ?",
            (status, now, cid, job_hash),
        )
        conn.commit()
        row = conn.execute(
            """
            SELECT ul.*, j.source, j.title, j.url, j.apply_url, j.company,
                   j.contact_method, j.contact_value, j.budget, j.posted_at
            FROM user_leads ul
            JOIN jobs j ON j.job_hash = ul.job_hash
            WHERE ul.chat_id = ? AND ul.job_hash = ?
            """,
            (cid, job_hash),
        ).fetchone()
        return dict(row) if row else None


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
    """Return global radar stats plus per-user applied/saved/skipped counts."""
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
        "applied_count": by_status.get("applied", 0),
        "saved_count": by_status.get("saved", 0),
        "skipped_count": by_status.get("skipped", 0),
        "sent_count": by_status.get("sent", 0),
        "total_tracked": pool_count,
        "total_users": users_count,
    }


def sync_seen_json(db_path: Path = DB_PATH, json_path: Path = SEEN_JOBS_PATH) -> None:
    """Keep legacy data/seen_jobs.json synced with latest job IDs for GitHub Actions."""
    init_db(db_path)
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT job_id, job_hash FROM jobs ORDER BY updated_at DESC LIMIT ?",
            (MAX_SEEN_IDS,),
        ).fetchall()
    ids = [str(r["job_id"] or r["job_hash"]) for r in reversed(rows) if (r["job_id"] or r["job_hash"])]
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(ids, indent=2) + "\n", encoding="utf-8")
