"""Async multi-source zero-API-key job fetchers package."""

from __future__ import annotations

import asyncio

import httpx

from config import REQUEST_TIMEOUT
from sources.ats_sniper import fetch_ats_sniper_jobs
from sources.github_bounties import fetch_github_bounties
from sources.hackernews import fetch_hackernews_jobs
from sources.linkedin_guest import fetch_linkedin_guest_jobs
from sources.models import JobListing
from sources.reddit import fetch_reddit_jobs
from sources.remote_apis import fetch_remote_api_jobs


async def fetch_all_sources(
    bounties_only: bool = False,
    fresh_only: bool = False,
    linkedin_time_window: str | None = None,
) -> list[JobListing]:
    """Fetch jobs concurrently across ATS Sniper, LinkedIn Guest, Reddit, HN, Bounties & Remote APIs."""
    limits = httpx.Limits(max_keepalive_connections=16, max_connections=32)
    async with httpx.AsyncClient(
        follow_redirects=True, timeout=REQUEST_TIMEOUT, limits=limits
    ) as client:
        if bounties_only:
            return await fetch_github_bounties(client)

        results = await asyncio.gather(
            fetch_ats_sniper_jobs(client),
            fetch_linkedin_guest_jobs(
                client,
                fresh_only=fresh_only,
                time_window=linkedin_time_window,
            ),
            fetch_reddit_jobs(client),
            fetch_hackernews_jobs(client),
            fetch_github_bounties(client),
            fetch_remote_api_jobs(client),
            return_exceptions=True,
        )

    all_jobs: list[JobListing] = []
    seen_keys: set[str] = set()
    for res in results:
        if not isinstance(res, list):
            continue
        for job in res:
            key = (job.url or job.id).rstrip("/").lower()
            if key in seen_keys:
                continue
            seen_keys.add(key)
            all_jobs.append(job)
    return all_jobs


__all__ = [
    "JobListing",
    "fetch_all_sources",
    "fetch_ats_sniper_jobs",
    "fetch_github_bounties",
    "fetch_hackernews_jobs",
    "fetch_linkedin_guest_jobs",
    "fetch_reddit_jobs",
    "fetch_remote_api_jobs",
]
