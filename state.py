"""Deduplication state persistence for seen job IDs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable

from config import MAX_SEEN_IDS, SEEN_JOBS_PATH


def load_seen_ids(path: Path = SEEN_JOBS_PATH) -> list[str]:
    """Load ordered list of seen job IDs, initializing the file if missing."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text("[]\n", encoding="utf-8")
        return []

    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return [str(item) for item in raw if item]
    except (OSError, json.JSONDecodeError):
        pass

    return []


def save_seen_ids(seen_ids: Iterable[str], path: Path = SEEN_JOBS_PATH) -> list[str]:
    """Persist seen job IDs, keeping only the latest MAX_SEEN_IDS entries."""
    path.parent.mkdir(parents=True, exist_ok=True)
    deduped: list[str] = []
    seen_set: set[str] = set()
    for job_id in seen_ids:
        key = str(job_id).strip()
        if key and key not in seen_set:
            seen_set.add(key)
            deduped.append(key)

    trimmed = deduped[-MAX_SEEN_IDS:]
    path.write_text(json.dumps(trimmed, indent=2) + "\n", encoding="utf-8")
    return trimmed


def filter_unseen(
    jobs: list[dict[str, str]], seen_ids: Iterable[str]
) -> list[dict[str, str]]:
    """Return only jobs whose IDs are not present in seen_ids."""
    seen_set = set(seen_ids)
    unseen: list[dict[str, str]] = []
    batch_seen: set[str] = set()

    for job in jobs:
        job_id = job.get("id", "")
        if not job_id or job_id in seen_set or job_id in batch_seen:
            continue
        batch_seen.add(job_id)
        unseen.append(job)

    return unseen
