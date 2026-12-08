"""CLI entry point for Zero-Paywall Direct-Contact Job Sniper."""

from __future__ import annotations

import argparse
import asyncio
import sys
from collections import Counter

from bot.telegram_bot import run_polling_bot, run_scan_cycle, send_test_dashboard
from core.ai_engine import analyze_jobs
from core.filters import filter_candidates
from sources import JobListing, fetch_all_sources


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Zero-Paywall Direct-Contact Job Sniper: hunts free client gigs, "
            "HN direct emails, GitHub bounties, and worldwide remote dev roles."
        )
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Fetch live listings, run anti-paywall/blacklist/AI scoring, and print 3 verified leads.",
    )
    parser.add_argument(
        "--bot",
        action="store_true",
        help="Start interactive Telegram Command Center (/start, /scan, /bounties, /stats + buttons).",
    )
    parser.add_argument(
        "--bounties",
        action="store_true",
        help="Run a one-shot GitHub Paid Bounties scan and alert on Telegram.",
    )
    parser.add_argument(
        "--test-telegram",
        action="store_true",
        help="Send the interactive Telegram dashboard test message and exit.",
    )
    return parser.parse_args()


def _pick_diverse_candidates(
    candidates: list[JobListing], limit: int = 12
) -> list[JobListing]:
    """Interleave candidates across source groups so dry-run previews diverse leads."""
    buckets: dict[str, list[JobListing]] = {}
    for job in candidates:
        key = job.source.split()[0]
        buckets.setdefault(key, []).append(job)

    picked: list[JobListing] = []
    while len(picked) < limit and any(buckets.values()):
        for key in list(buckets.keys()):
            group = buckets[key]
            if group:
                picked.append(group.pop(0))
                if len(picked) >= limit:
                    break
    return picked


async def _run_dry_run() -> int:
    # Ensure Windows UTF-8 console output does not fail on emojis/Darija/Arabic
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    print("[DRY RUN] Fetching live listings from Reddit, HN, GitHub Bounties & Remote APIs...")
    all_jobs = await fetch_all_sources(bounties_only=False)
    by_source = Counter(j.source for j in all_jobs)
    print(f"[DRY RUN] Total fetched: {len(all_jobs)} | Sources: {dict(by_source)}")

    kept, rejected, fstats = await filter_candidates(all_jobs, follow_redirects=True)
    print(
        f"[DRY RUN] Filter summary -> Kept: {fstats.kept} | "
        f"Paywalls killed: {fstats.paywalls_blocked} | "
        f"Role blacklisted: {fstats.role_blacklisted} | "
        f"Geo-locked: {fstats.geo_locked} | "
        f"Off-stack: {fstats.off_stack} (total rejected: {len(rejected)})"
    )

    if not kept:
        print("[DRY RUN] No candidates survived the anti-paywall & relevance filters.")
        return 0

    sample = _pick_diverse_candidates(kept, limit=15)
    evaluated = await analyze_jobs(sample, max_items=15)
    verified = [
        item for item in evaluated if item["analysis"].get("should_alert", False)
    ]

    print(
        f"\n[DRY RUN] Verified free direct-contact leads ({len(verified)} passed >= threshold). "
        "Showing top 3:\n"
    )

    shown = verified[:3]
    if not shown:
        print("[DRY RUN] No candidate reached MIN_MATCH_SCORE in this batch.")
        return 0

    for idx, item in enumerate(shown, start=1):
        job: JobListing = item["job"]
        ev = item["analysis"]
        engine = item["engine"]
        print(f"=== Lead #{idx} | Score: {ev['match_score']}/100 | Engine: {engine} ===")
        print(f"Source        : {job.source}")
        print(f"Title         : {job.title}")
        print(f"Contact Type  : {ev['contact_method']}")
        if ev.get("extracted_email"):
            print(f"Direct Email  : {ev['extracted_email']}")
        print(f"Direct Action : {job.apply_url}")
        print(f"Listing URL   : {job.url}")
        print(f"Budget        : {ev['budget']}")
        print(f"Darija        : {ev['darija_summary']}")
        print(f"Custom Pitch  : {ev['custom_pitch']}\n")

    return 0


async def _async_main() -> int:
    args = parse_args()

    if args.test_telegram:
        ok = await send_test_dashboard()
        if ok:
            print("[OK] Interactive Telegram dashboard sent successfully.")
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
        f"[INFO] Fetched={summary['fetched']} Unseen={summary['unseen']} "
        f"PaywallsBlocked={fs.paywalls_blocked} "
        f"NonDevOrGeo={fs.role_blacklisted + fs.geo_locked + fs.off_stack} "
        f"Evaluated={summary['evaluated']} Sent={summary['sent']}"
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
