"""Async GitHub Paid Bounties fetcher using GitHub Search Issues API."""

from __future__ import annotations

import asyncio
import os
import re

import httpx

from config import REQUEST_TIMEOUT, USER_AGENT
from sources.models import (
    JobListing,
    clean_text,
    extract_budget,
    extract_email,
    make_stable_id,
)

GITHUB_SEARCH_ISSUES_URL = "https://api.github.com/search/issues"

BOUNTY_SIGNAL_RE = re.compile(
    r"(bounty|algora|\$\s?\d{2,}|reward|paid)",
    re.IGNORECASE,
)

TARGET_LANG_RE = re.compile(
    r"\b(typescript|javascript|python|php|rust|kotlin|react|next\.?js|laravel)\b",
    re.IGNORECASE,
)


async def _run_bounty_query(
    client: httpx.AsyncClient,
    query: str,
    headers: dict[str, str],
) -> list[dict]:
    try:
        resp = await client.get(
            GITHUB_SEARCH_ISSUES_URL,
            params={"q": query, "sort": "updated", "order": "desc", "per_page": 30},
            headers=headers,
            timeout=REQUEST_TIMEOUT,
        )
        if resp.status_code == 403:
            print("[WARN] GitHub Search API rate limit hit; set GITHUB_TOKEN for higher quota.")
            return []
        resp.raise_for_status()
        return resp.json().get("items") or []
    except Exception as exc:
        print(f"[WARN] GitHub bounties query failed: {exc}")
        return []


async def fetch_github_bounties(client: httpx.AsyncClient) -> list[JobListing]:
    """Fetch open paid bounty issues across TypeScript/JS/Python/PHP/Rust/Kotlin repos."""
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = os.getenv("GITHUB_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    # GitHub Search uses comma-separated labels for OR; keep anonymous runs to 1 query
    queries = ["is:issue is:open label:bounty,algora,paid"]
    if token:
        queries.append('is:issue is:open "💎 Bounty"')

    results = await asyncio.gather(
        *[_run_bounty_query(client, q, headers) for q in queries],
        return_exceptions=True,
    )

    jobs: list[JobListing] = []
    seen_issue_ids: set[str] = set()

    for res in results:
        if not isinstance(res, list):
            continue
        for item in res:
            if not isinstance(item, dict):
                continue
            html_url = str(item.get("html_url") or "").strip()
            issue_id = str(item.get("id") or html_url)
            if not html_url or issue_id in seen_issue_ids:
                continue
            seen_issue_ids.add(issue_id)

            raw_title = clean_text(str(item.get("title") or ""), max_chars=240)
            body = clean_text(str(item.get("body") or ""))
            labels = [
                str(lbl.get("name") or "")
                for lbl in (item.get("labels") or [])
                if isinstance(lbl, dict)
            ]
            labels_str = ", ".join(lbl for lbl in labels if lbl)

            repo_name = ""
            repo_url = str(item.get("repository_url") or "")
            if "/repos/" in repo_url:
                repo_name = repo_url.split("/repos/", 1)[-1]

            combined = f"{raw_title}\n{labels_str}\n{body}"
            if not BOUNTY_SIGNAL_RE.search(combined):
                continue
            if not TARGET_LANG_RE.search(f"{repo_name}\n{combined}"):
                continue

            budget = extract_budget(f"{raw_title} {labels_str} {body[:500]}")
            title = f"[{repo_name}] {raw_title}" if repo_name else raw_title
            desc_prefix = f"Repository: {repo_name}\nLabels: {labels_str}\n" if repo_name else ""
            full_desc = f"{desc_prefix}{body}".strip()
            author = str((item.get("user") or {}).get("login") or "").strip()

            jobs.append(
                JobListing(
                    id=make_stable_id("gh", issue_id),
                    title=title,
                    source="GitHub Bounty",
                    url=html_url,
                    apply_url=html_url,
                    description=full_desc or raw_title,
                    published=str(item.get("updated_at") or "").strip(),
                    author=author,
                    contact_method="github_issue",
                    extracted_email=extract_email(full_desc),
                    budget=budget,
                    tags=labels[:5] or ["Bounty"],
                )
            )

    return jobs
