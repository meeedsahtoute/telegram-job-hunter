"""CLI entry point for the Telegram AI Job Hunter Agent."""

from __future__ import annotations

import argparse
import os
import sys

from ai_filter import evaluate_jobs, passes_keyword_prefilter
from config import MAX_AI_EVALUATIONS, MIN_ALERT_SCORE
from notifier import notify_matches, send_test_message
from scrapers import scrape_all
from state import filter_unseen, load_seen_ids, save_seen_ids


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Hunt freelance & remote dev jobs, filter with Gemini, and alert on Telegram."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Scrape and evaluate/preview candidates without sending Telegram messages or saving state.",
    )
    parser.add_argument(
        "--test-telegram",
        action="store_true",
        help="Send a test confirmation message to Telegram and exit.",
    )
    return parser.parse_args()


def _print_dry_run_candidates(candidates: list[dict[str, str]]) -> None:
    print(f"\n[DRY RUN] GEMINI_API_KEY not set. Showing up to {MAX_AI_EVALUATIONS} pre-filtered candidates:")
    for idx, job in enumerate(candidates[:MAX_AI_EVALUATIONS], start=1):
        print(f"\n--- Candidate {idx} ---")
        print(f"Source : {job['source']}")
        print(f"Title  : {job['title']}")
        print(f"URL    : {job['url']}")
        preview = job["description"].replace("\n", " ")[:220]
        print(f"Preview: {preview}...")


def _print_dry_run_results(evaluated: list[dict]) -> None:
    print(f"\n[DRY RUN] Gemini evaluated {len(evaluated)} candidate(s):")
    for idx, item in enumerate(evaluated, start=1):
        job = item["job"]
        ev = item["evaluation"]
        status = "ALERT" if (ev["is_match"] and ev["score"] >= MIN_ALERT_SCORE) else "SKIP"
        print(f"\n--- Result {idx} [{status}] Score: {ev['score']}/10 ---")
        print(f"Source : {job['source']}")
        print(f"Title  : {job['title']}")
        print(f"Budget : {ev['budget']}")
        print(f"URL    : {job['url']}")
        print(f"Darija : {ev['darija_summary']}")
        print(f"Pitch  : {ev['pitch']}")


def main() -> int:
    args = parse_args()

    if args.test_telegram:
        ok = send_test_message()
        if ok:
            print("[OK] Telegram test alert sent successfully.")
            return 0
        print("[ERROR] Failed to send Telegram test alert.", file=sys.stderr)
        return 1

    seen_ids = load_seen_ids()
    all_jobs = scrape_all()
    print(f"[INFO] Scraped {len(all_jobs)} total listings.")

    unseen_jobs = filter_unseen(all_jobs, seen_ids)
    print(f"[INFO] Found {len(unseen_jobs)} unseen listings.")

    if not unseen_jobs:
        print("[INFO] No new listings to process.")
        return 0

    candidates: list[dict[str, str]] = []
    rejected_ids: list[str] = []
    for job in unseen_jobs:
        if passes_keyword_prefilter(job):
            candidates.append(job)
        else:
            rejected_ids.append(job["id"])

    print(
        f"[INFO] Pre-filter kept {len(candidates)} candidate(s), "
        f"rejected {len(rejected_ids)} listing(s)."
    )

    gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
    if args.dry_run:
        if not candidates:
            print("[DRY RUN] No candidates passed the keyword pre-filter.")
            return 0
        if not gemini_key:
            _print_dry_run_candidates(candidates)
            return 0
        evaluated, _ = evaluate_jobs(candidates, api_key=gemini_key)
        _print_dry_run_results(evaluated)
        return 0

    if not candidates:
        save_seen_ids(seen_ids + rejected_ids)
        print("[INFO] Saved rejected IDs; no Gemini evaluations needed.")
        return 0

    evaluated, evaluated_ids = evaluate_jobs(candidates, api_key=gemini_key)
    sent_count = notify_matches(evaluated)
    print(f"[INFO] Evaluated {len(evaluated_ids)} candidate(s); sent {sent_count} Telegram alert(s).")

    # Mark rejected and actually evaluated jobs as seen; leave capped overflow for next run.
    updated_seen = save_seen_ids(seen_ids + rejected_ids + evaluated_ids)
    print(f"[INFO] Saved {len(updated_seen)} seen job ID(s) to state.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
