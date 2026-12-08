"""Login-Free LinkedIn Guest Jobs Sniper via unauthenticated public guest HTML endpoint."""

from __future__ import annotations

import asyncio
import random

import httpx
from bs4 import BeautifulSoup

from config import REQUEST_TIMEOUT, ROTATING_USER_AGENTS
from sources.models import JobListing, clean_text, make_stable_id

LINKEDIN_GUEST_URL = "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search"

LINKEDIN_QUERIES: tuple[str, ...] = (
    "Next.js Developer",
    "Laravel PHP Developer",
    "Python Automation Engineer",
    "Full Stack TypeScript",
)


def parse_linkedin_guest_html(html_text: str, query_label: str = "") -> list[JobListing]:
    """Parse LinkedIn guest search fragment HTML into JobListing items."""
    jobs: list[JobListing] = []
    if not html_text:
        return jobs

    soup = BeautifulSoup(html_text, "html.parser")
    for card in soup.select("li"):
        title_el = card.select_one("h3.base-search-card__title")
        comp_el = card.select_one("h4.base-search-card__subtitle")
        loc_el = card.select_one("span.job-search-card__location")
        time_el = card.select_one("time")
        link_el = card.select_one("a.base-card__full-link") or card.select_one("a[href*='/jobs/view/']")

        title = clean_text(title_el.get_text(" ", strip=True) if title_el else "", max_chars=220)
        company = clean_text(comp_el.get_text(" ", strip=True) if comp_el else "", max_chars=120)
        location = clean_text(loc_el.get_text(" ", strip=True) if loc_el else "", max_chars=120)
        raw_url = str(link_el.get("href") or "").strip() if link_el else ""
        if "?" in raw_url:
            raw_url = raw_url.split("?", 1)[0]

        if not title or not raw_url:
            continue

        published = str(time_el.get("datetime") or "").strip() if time_el else ""
        display_title = f"{title} - {company}" if company else title
        loc_note = f" ({location})" if location else ""
        desc = (
            f"Remote {title} role at {company}{loc_note}."
            if company
            else f"Remote {title} role{loc_note}."
        )

        tags = ["LinkedIn", "Remote"]
        if query_label:
            tags.append(query_label)

        jobs.append(
            JobListing(
                id=make_stable_id("li_guest", raw_url),
                title=display_title,
                source="LinkedIn Guest",
                url=raw_url,
                apply_url=raw_url,
                description=desc,
                published=published,
                author=company,
                contact_method="direct_apply",
                tags=tags[:4],
            )
        )
    return jobs


async def fetch_linkedin_guest_jobs(
    client: httpx.AsyncClient,
    fresh_only: bool = False,
) -> list[JobListing]:
    """Fetch remote developer jobs from LinkedIn's unauthenticated guest endpoint."""
    time_window = "r21600" if fresh_only else "r86400"
    jobs: list[JobListing] = []
    seen_urls: set[str] = set()

    for idx, query in enumerate(LINKEDIN_QUERIES):
        if idx > 0:
            await asyncio.sleep(random.uniform(0.8, 1.5))

        ua = ROTATING_USER_AGENTS[idx % len(ROTATING_USER_AGENTS)]
        headers = {
            "User-Agent": ua,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.9",
        }
        params = {
            "keywords": query,
            "f_WT": "2",
            "f_TPR": time_window,
            "start": "0",
        }
        try:
            resp = await client.get(
                LINKEDIN_GUEST_URL,
                params=params,
                headers=headers,
                timeout=min(REQUEST_TIMEOUT, 10.0),
            )
            if resp.status_code == 429:
                print("[WARN] LinkedIn guest rate limit (429) hit; gracefully preserving fetched leads.")
                break
            if resp.status_code != 200:
                continue
            for job in parse_linkedin_guest_html(resp.text, query_label=query):
                norm = job.url.rstrip("/").lower()
                if norm not in seen_urls:
                    seen_urls.add(norm)
                    jobs.append(job)
        except Exception:
            continue

    return jobs
