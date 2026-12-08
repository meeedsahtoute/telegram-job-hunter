"""Async zero-token paid bounties fetcher (GitHub Public Search + Algora HTML)."""

from __future__ import annotations

import asyncio
import re

import httpx
from bs4 import BeautifulSoup

from config import REQUEST_TIMEOUT, USER_AGENT
from sources.models import (
    JobListing,
    clean_text,
    extract_budget,
    extract_email,
    make_stable_id,
)

GITHUB_SEARCH_ISSUES_URL = "https://api.github.com/search/issues"
ALGORA_PUBLIC_URL = "https://console.algora.io"

BOUNTY_SIGNAL_RE = re.compile(r"(bounty|algora|\$\s?\d{2,}|reward|paid)", re.IGNORECASE)
TARGET_LANG_RE = re.compile(
    r"\b(typescript|javascript|python|php|rust|kotlin|react|next\.?js|laravel|flutter|dart|go)\b",
    re.IGNORECASE,
)


async def _fetch_github_public_bounties(client: httpx.AsyncClient) -> list[JobListing]:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        resp = await client.get(
            GITHUB_SEARCH_ISSUES_URL,
            params={
                "q": "is:issue is:open label:bounty,algora,paid",
                "sort": "updated",
                "order": "desc",
                "per_page": 30,
            },
            headers=headers,
            timeout=REQUEST_TIMEOUT,
        )
        if resp.status_code == 403:
            print("[WARN] GitHub public Search API rate limit reached; continuing cleanly.")
            return []
        resp.raise_for_status()
        items = resp.json().get("items") or []
    except Exception as exc:
        print(f"[WARN] GitHub bounties query failed: {exc}")
        return []

    jobs: list[JobListing] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        html_url = str(item.get("html_url") or "").strip()
        issue_id = str(item.get("id") or html_url)
        if not html_url or issue_id in seen:
            continue
        seen.add(issue_id)

        raw_title = clean_text(str(item.get("title") or ""), max_chars=240)
        body = clean_text(str(item.get("body") or ""))
        labels = [
            str(lbl.get("name") or "")
            for lbl in (item.get("labels") or [])
            if isinstance(lbl, dict)
        ]
        labels_str = ", ".join(lbl for lbl in labels if lbl)
        repo_url = str(item.get("repository_url") or "")
        repo_name = repo_url.split("/repos/", 1)[-1] if "/repos/" in repo_url else ""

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


async def _fetch_algora_public_bounties(client: httpx.AsyncClient) -> list[JobListing]:
    """Scrape public Algora bounty references via BeautifulSoup (graceful no-op if client-rendered)."""
    jobs: list[JobListing] = []
    try:
        resp = await client.get(
            ALGORA_PUBLIC_URL,
            headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
            follow_redirects=True,
            timeout=REQUEST_TIMEOUT,
        )
        if resp.status_code != 200:
            return jobs
        soup = BeautifulSoup(resp.text, "html.parser")
        seen_urls: set[str] = set()
        for anchor in soup.find_all("a", href=True):
            href = str(anchor.get("href") or "").strip()
            if "github.com/" not in href or "/issues/" not in href:
                continue
            if href in seen_urls:
                continue
            seen_urls.add(href)
            container = anchor.find_parent(["div", "article", "li"]) or anchor
            text = clean_text(container.get_text(" ", strip=True), max_chars=400)
            title = clean_text(anchor.get_text(" ", strip=True), max_chars=180) or "Algora Paid Bounty"
            jobs.append(
                JobListing(
                    id=make_stable_id("algora", href),
                    title=title,
                    source="Algora Bounties",
                    url=href,
                    apply_url=href,
                    description=text or title,
                    contact_method="algora_bounty",
                    budget=extract_budget(text),
                    tags=["Algora", "Bounty"],
                )
            )
    except Exception:
        return []
    return jobs


async def fetch_github_bounties(client: httpx.AsyncClient) -> list[JobListing]:
    """Fetch open paid bounty issues concurrently using zero API keys."""
    gh_res, algora_res = await asyncio.gather(
        _fetch_github_public_bounties(client),
        _fetch_algora_public_bounties(client),
        return_exceptions=True,
    )
    merged: list[JobListing] = []
    seen_urls: set[str] = set()
    for batch in (gh_res, algora_res):
        if not isinstance(batch, list):
            continue
        for job in batch:
            norm = job.url.rstrip("/").lower()
            if norm in seen_urls:
                continue
            seen_urls.add(norm)
            merged.append(job)
    return merged
