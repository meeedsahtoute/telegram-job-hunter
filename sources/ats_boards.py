"""Direct ATS company board module re-exporting Greenhouse, Lever & Ashby scrapers."""

from __future__ import annotations

from sources.ats_sniper import (
    ASHBY_SLUGS,
    GREENHOUSE_SLUGS,
    LEVER_SLUGS,
    fetch_ats_sniper_jobs as fetch_ats_boards,
    load_watchlist,
    parse_ashby_payload,
    parse_greenhouse_payload,
    parse_lever_payload,
    save_watchlist,
    update_watchlist,
)

__all__ = [
    "ASHBY_SLUGS",
    "GREENHOUSE_SLUGS",
    "LEVER_SLUGS",
    "fetch_ats_boards",
    "load_watchlist",
    "parse_ashby_payload",
    "parse_greenhouse_payload",
    "parse_lever_payload",
    "save_watchlist",
    "update_watchlist",
]
