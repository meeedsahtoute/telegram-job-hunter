"""CLI entry point for Zero-API-Key Direct-Contact Job Sniper."""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from collections import Counter

from bot.telegram_bot import run_polling_bot, run_scan_cycle, send_test_dashboard
from config import MIN_MATCH_SCORE
from core.ai_scorer import enrich_ranked_with_ai
from core.cv_profile import load_master_cv
from core.db import get_pool_ghost_history
from core.filters import filter_candidates
from core.intelligence import deduplicate_jobs_fuzzy
from core.local_brain import rank_and_analyze_jobs
from sources import JobListing, fetch_all_sources


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Zero-API-Key Direct-Contact Job Sniper: concurrent multi-source scanner "
            "with local weighted scoring, Deep Link X-Ray, and multi-user Telegram bot."
        )
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch all 10+ sources concurrently, run X-Ray + local_brain, and print 5 verified leads.",
    )
    parser.add_argument(
        "--bot",
        action="store_true",
        help="Start multi-user interactive Telegram Command Center (/start, /scan, /fresh, /direct, /bounties).",
    )
    parser.add_argument(
        "--scan",
        action="store_true",
        help="Run a one-shot scan and broadcast to configured Telegram user(s).",
    )
    parser.add_argument(
        "--bounties",
        action="store_true",
        help="Run a one-shot paid bounties scan and alert on Telegram.",
    )
    parser.add_argument(
        "--test-telegram",
        action="store_true",
        help="Send the interactive /start onboarding wizard to TELEGRAM_CHAT_ID.",
    )
    return parser.parse_args()


def _pick_diverse_verified(
    evaluated: list[dict], limit: int = 5
) -> list[dict]:
    """Select top diverse verified leads across sources while preserving top score order."""
    buckets: dict[str, list[dict]] = {}
    for item in evaluated:
        if not item["analysis"].get("should_alert", False):
            continue
        key = item["job"].source.split()[0]
        buckets.setdefault(key, []).append(item)

    picked: list[dict] = []
    while len(picked) < limit and any(buckets.values()):
        for key in list(buckets.keys()):
            group = buckets[key]
            if group:
                picked.append(group.pop(0))
                if len(picked) >= limit:
                    break
    return picked


async def _run_dry_run() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    t0 = time.perf_counter()
    print("[DRY RUN] Fetching live listings concurrently across 10+ zero-API-key sources...")
    all_jobs = await fetch_all_sources(bounties_only=False)
    by_source = Counter(j.source for j in all_jobs)
    print(
        f"[DRY RUN] Total fetched: {len(all_jobs)} in {time.perf_counter() - t0:.2f}s | "
        f"Sources: {dict(by_source)}"
    )

    kept, rejected, fstats = await filter_candidates(
        all_jobs, follow_redirects=True, xray_limit=15
    )
    xray = fstats.xray_stats
    xray_info = (
        f" | X-Ray: inspected={xray.inspected}, ats={xray.ats_detected}, emails={xray.emails_harvested}"
        if xray
        else ""
    )
    print(
        f"[DRY RUN] Filter summary -> Kept: {fstats.kept} | "
        f"Paywalls killed: {fstats.paywalls_blocked} | "
        f"Role blacklisted: {fstats.role_blacklisted} | "
        f"Geo-locked: {fstats.geo_locked} | "
        f"Off-stack: {fstats.off_stack}{xray_info}"
    )

    if not kept:
        print("[DRY RUN] No candidates survived the anti-paywall & relevance filters.")
        return 0

    kept, fuzzy_dups = deduplicate_jobs_fuzzy(kept)
    ghost_history = get_pool_ghost_history(kept)
    evaluated = rank_and_analyze_jobs(kept, ghost_history=ghost_history)
    await enrich_ranked_with_ai(
        evaluated,
        min_score=MIN_MATCH_SCORE,
        master_cv=load_master_cv(),
        max_ai_evals=10,
    )
    verified = [item for item in evaluated if item["analysis"].get("should_alert", False)]
    shown = _pick_diverse_verified(evaluated, limit=5)

    print(
        f"\n[DRY RUN] Intelligence -> Fuzzy dedup removed: {fuzzy_dups} | "
        f"{len(verified)} verified leads >= {MIN_MATCH_SCORE}. Showing top {len(shown)}:\n"
    )

    for idx, item in enumerate(shown, start=1):
        job: JobListing = item["job"]
        ev = item["analysis"]
        ghost_lvl = ev.get("ghost_risk_level", "Low")
        ghost_detail = f" ({ev['ghost_reason']})" if ev.get("ghost_reason") else ""
        comp_flag = " [LOW COMPETITION]" if job.low_competition else ""
        app_info = f"{job.applicant_count} applicants{comp_flag}" if job.applicant_count is not None else "n/a"
        print(
            f"=== Lead #{idx} | Score: {ev['match_score']}/100 | Freshness: {ev['freshness_label']} | Ghost: {ghost_lvl}{ghost_detail} ==="
        )
        print(f"Source        : {job.source} | Remote: {ev.get('remote_eligibility', 'Unclear')} | Applicants: {app_info}")
        print(f"Title         : {job.title}")
        print(f"AI Fit        : {ev.get('fit_summary', '')}")
        if ev.get("missing_skills"):
            print(f"Missing Skills: {', '.join(ev['missing_skills'])}")
        print(f"Contact Type  : {ev['contact_method']}")
        if ev.get("extracted_email"):
            print(f"Direct Email  : {ev['extracted_email']}")
        print(f"Direct Action : {job.apply_url}")
        print(f"Listing URL   : {job.url}")
        print(f"Budget        : {ev.get('salary_extracted') or ev['budget']}\n")

    return 0


async def _async_main() -> int:
    args = parse_args()

    if args.test_telegram:
        ok = await send_test_dashboard()
        if ok:
            print("[OK] Interactive /start onboarding wizard sent successfully.")
            return 0
        print("[ERROR] Failed to send Telegram test dashboard.", file=sys.stderr)
        return 1

    if args.dry_run:
        return await _run_dry_run()

    if args.bot:
        await run_polling_bot()
        return 0

    summary = await run_scan_cycle(bounties_only=args.bounties, notify=True)
    fs = summary["filter_stats"]
    print(
        f"[INFO] Fetched={summary['fetched']} Kept={summary['kept']} "
        f"PaywallsKilled={fs.paywalls_blocked} "
        f"NonDevOrGeo={fs.role_blacklisted + fs.geo_locked + fs.off_stack} "
        f"Sent={summary['sent']}"
    )
    return 0


def main() -> int:
    try:
        return asyncio.run(_async_main())
    except KeyboardInterrupt:
        print("\n[INFO] Stopped by user.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
