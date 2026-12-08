"""SQLite persistence for seen jobs, lead tracking, and bot statistics."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from config import DB_PATH, MAX_SEEN_IDS, SEEN_JOBS_PATH
from sources.models import JobListing


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _url_hash(url: str) -> str:
    normalized = (url or "").strip().rstrip("/").lower()
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:32]


@contextmanager
def _connect(db_path: Path = DB_PATH) -> Iterator[sqlite3.Connection]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


def init_db(db_path: Path = DB_PATH) -> None:
    """Create tables if missing and migrate any legacy seen_jobs.json IDs once."""
    with _connect(db_path) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS jobs (
                job_id TEXT PRIMARY KEY,
                url_hash TEXT,
                url TEXT NOT NULL,
                apply_url TEXT,
                title TEXT NOT NULL,
                source TEXT NOT NULL,
                contact_method TEXT,
                extracted_email TEXT,
                budget TEXT,
                match_score INTEGER DEFAULT 0,
                darija_summary TEXT,
                custom_pitch TEXT,
                status TEXT NOT NULL DEFAULT 'new',
                telegram_message_id INTEGER,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_jobs_url_hash ON jobs(url_hash)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status)"
        )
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
            conn.execute(
                "INSERT OR IGNORE INTO metrics(key, value) VALUES (?, 0)", (key,)
            )

        # Migrate legacy seen_jobs.json entries if DB is fresh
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
                        conn.execute(
                            """
                            INSERT OR IGNORE INTO jobs(
                                job_id, url_hash, url, apply_url, title, source,
                                status, created_at, updated_at
                            ) VALUES (?, ?, ?, ?, ?, ?, 'legacy_seen', ?, ?)
                            """,
                            (key, _url_hash(key), key, "", key, "legacy", now, now),
                        )
            except (OSError, json.JSONDecodeError):
                pass
        conn.commit()


def is_seen(job_id: str, url: str, db_path: Path = DB_PATH) -> bool:
    """Return True if a job ID or normalized URL has already been processed."""
    u_hash = _url_hash(url) if url else ""
    with _connect(db_path) as conn:
        if u_hash:
            row = conn.execute(
                "SELECT 1 FROM jobs WHERE job_id = ? OR url_hash = ? LIMIT 1",
                (job_id, u_hash),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT 1 FROM jobs WHERE job_id = ? LIMIT 1", (job_id,)
            ).fetchone()
        return row is not None


def filter_unseen_jobs(
    jobs: list[JobListing], db_path: Path = DB_PATH
) -> list[JobListing]:
    """Return unseen jobs, deduplicating within the current batch as well."""
    init_db(db_path)
    unseen: list[JobListing] = []
    batch_ids: set[str] = set()
    batch_urls: set[str] = set()

    with _connect(db_path) as conn:
        seen_rows = conn.execute("SELECT job_id, url_hash FROM jobs").fetchall()
        seen_ids = {r["job_id"] for r in seen_rows if r["job_id"]}
        seen_hashes = {r["url_hash"] for r in seen_rows if r["url_hash"]}

    for job in jobs:
        u_hash = _url_hash(job.url) if job.url else ""
        if job.id in seen_ids or job.id in batch_ids:
            continue
        if u_hash and (u_hash in seen_hashes or u_hash in batch_urls):
            continue
        batch_ids.add(job.id)
        if u_hash:
            batch_urls.add(u_hash)
        unseen.append(job)

    return unseen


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


def record_filtered(
    job: JobListing, status: str = "rejected", db_path: Path = DB_PATH
) -> None:
    """Persist a rejected/filtered listing so it is not re-evaluated on future scans."""
    init_db(db_path)
    now = _utc_now()
    u_hash = _url_hash(job.url) if job.url else ""
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO jobs(
                job_id, url_hash, url, apply_url, title, source,
                contact_method, extracted_email, budget, match_score,
                status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
            """,
            (
                job.id,
                u_hash,
                job.url,
                job.apply_url,
                job.title,
                job.source,
                job.contact_method,
                job.extracted_email,
                job.budget,
                status,
                now,
                now,
            ),
        )
        conn.commit()


def upsert_lead(
    job: JobListing,
    analysis: dict[str, Any],
    status: str = "new",
    telegram_message_id: int | None = None,
    db_path: Path = DB_PATH,
) -> None:
    """Insert or update an evaluated job lead in SQLite."""
    init_db(db_path)
    now = _utc_now()
    u_hash = _url_hash(job.url) if job.url else ""
    with _connect(db_path) as conn:
        conn.execute(
            """
            INSERT INTO jobs(
                job_id, url_hash, url, apply_url, title, source,
                contact_method, extracted_email, budget, match_score,
                darija_summary, custom_pitch, status, telegram_message_id,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(job_id) DO UPDATE SET
                contact_method = excluded.contact_method,
                extracted_email = excluded.extracted_email,
                budget = excluded.budget,
                match_score = excluded.match_score,
                darija_summary = excluded.darija_summary,
                custom_pitch = excluded.custom_pitch,
                status = excluded.status,
                telegram_message_id = COALESCE(excluded.telegram_message_id, jobs.telegram_message_id),
                updated_at = excluded.updated_at
            """,
            (
                job.id,
                u_hash,
                job.url,
                job.apply_url,
                job.title,
                job.source,
                str(analysis.get("contact_method") or job.contact_method),
                analysis.get("extracted_email") or job.extracted_email,
                str(analysis.get("budget") or job.budget),
                int(analysis.get("match_score") or 0),
                str(analysis.get("darija_summary") or ""),
                str(analysis.get("custom_pitch") or ""),
                status,
                telegram_message_id,
                now,
                now,
            ),
        )
        conn.commit()


def update_lead_status(
    job_id: str, status: str, db_path: Path = DB_PATH
) -> dict[str, Any] | None:
    """Update lead status ('applied' or 'skipped') and return the lead row."""
    init_db(db_path)
    now = _utc_now()
    with _connect(db_path) as conn:
        conn.execute(
            "UPDATE jobs SET status = ?, updated_at = ? WHERE job_id = ?",
            (status, now, job_id),
        )
        conn.commit()
        row = conn.execute(
            "SELECT * FROM jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        return dict(row) if row else None


def get_lead(job_id: str, db_path: Path = DB_PATH) -> dict[str, Any] | None:
    init_db(db_path)
    with _connect(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM jobs WHERE job_id = ?", (job_id,)
        ).fetchone()
        return dict(row) if row else None


def get_stats(db_path: Path = DB_PATH) -> dict[str, int]:
    """Return aggregate scanner and application metrics."""
    init_db(db_path)
    with _connect(db_path) as conn:
        metrics_rows = conn.execute("SELECT key, value FROM metrics").fetchall()
        metrics = {r["key"]: int(r["value"]) for r in metrics_rows}

        status_rows = conn.execute(
            "SELECT status, COUNT(*) AS c FROM jobs GROUP BY status"
        ).fetchall()
        by_status = {r["status"]: int(r["c"]) for r in status_rows}

    return {
        "total_scanned": metrics.get("total_scanned", 0),
        "paywalls_filtered": metrics.get("paywalls_filtered", 0),
        "non_dev_filtered": metrics.get("non_dev_filtered", 0),
        "leads_sent": metrics.get("leads_sent", 0),
        "applied_count": by_status.get("applied", 0),
        "skipped_count": by_status.get("skipped", 0),
        "new_count": by_status.get("new", 0),
        "total_tracked": sum(by_status.values()),
    }


def sync_seen_json(db_path: Path = DB_PATH, json_path: Path = SEEN_JOBS_PATH) -> None:
    """Keep legacy data/seen_jobs.json synced with latest job IDs for GitHub Actions."""
    init_db(db_path)
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT job_id FROM jobs ORDER BY updated_at ASC"
        ).fetchall()
    ids = [r["job_id"] for r in rows if r["job_id"]][-MAX_SEEN_IDS:]
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(json.dumps(ids, indent=2) + "\n", encoding="utf-8")
