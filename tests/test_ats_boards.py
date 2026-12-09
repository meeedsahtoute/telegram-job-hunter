"""Unit tests for Direct ATS scrapers (mocked JSON responses, no live network)."""

from __future__ import annotations

import asyncio

import httpx

import sources.ats_sniper as ats_sniper
from sources.ats_boards import (
    fetch_ats_boards,
    parse_ashby_payload,
    parse_greenhouse_payload,
    parse_lever_payload,
)


def test_parse_greenhouse_filters_remote_only():
    payload = {
        "jobs": [
            {
                "id": 101,
                "title": "Senior Frontend Engineer",
                "location": {"name": "Remote - Worldwide"},
                "absolute_url": "https://job-boards.greenhouse.io/vercel/jobs/101",
                "updated_at": "2026-12-09T09:00:00Z",
                "content": "<p>Build Next.js and React applications.</p>",
            },
            {
                "id": 102,
                "title": "Backend Engineer",
                "location": {"name": "San Francisco, CA (On-Site Only)"},
                "absolute_url": "https://job-boards.greenhouse.io/vercel/jobs/102",
                "updated_at": "2026-12-09T09:00:00Z",
                "content": "<p>Onsite engineering.</p>",
            },
        ]
    }
    jobs = parse_greenhouse_payload("vercel", payload)
    assert len(jobs) == 1
    assert jobs[0].source == "Greenhouse (Vercel)"
    assert jobs[0].contact_method == "Direct ATS (Free)"
    assert "Next.js" in jobs[0].description


def test_parse_lever_payload():
    payload = [
        {
            "id": "lev-1",
            "text": "Python Platform Developer",
            "hostedUrl": "https://jobs.lever.co/neon/lev-1",
            "applyUrl": "https://jobs.lever.co/neon/lev-1/apply",
            "categories": {"location": "Remote EMEA"},
            "workplaceType": "remote",
            "createdAt": 1796750000000,
            "descriptionPlain": "Python automation and PostgreSQL infrastructure.",
        },
        {
            "id": "lev-2",
            "text": "Platform Engineer",
            "hostedUrl": "https://jobs.lever.co/neon/lev-2",
            "categories": {"location": "US Only"},
            "workplaceType": "remote",
            "descriptionPlain": "US Only",
        },
    ]
    jobs = parse_lever_payload("neon", payload)
    assert len(jobs) == 1
    assert jobs[0].source == "Lever (Neon)"
    assert jobs[0].contact_method == "Direct ATS (Free)"
    assert jobs[0].published != ""


def test_parse_ashby_payload():
    payload = {
        "jobs": [
            {
                "id": "ash-1",
                "title": "Product Engineer (TypeScript)",
                "location": "Europe / Remote",
                "isRemote": True,
                "jobUrl": "https://jobs.ashbyhq.com/linear/ash-1",
                "applyUrl": "https://jobs.ashbyhq.com/linear/ash-1/application",
                "publishedAt": "2026-12-09T08:00:00Z",
                "descriptionPlain": "React and TypeScript craft.",
            },
            {
                "id": "ash-2",
                "title": "Product Engineer",
                "location": "United States Only",
                "isRemote": True,
                "jobUrl": "https://jobs.ashbyhq.com/linear/ash-2",
                "descriptionPlain": "Restricted to US",
            },
        ]
    }
    jobs = parse_ashby_payload("linear", payload)
    assert len(jobs) == 1
    assert jobs[0].source == "Ashby (Linear)"
    assert jobs[0].contact_method == "Direct ATS (Free)"


def test_fetch_ats_boards_concurrent_mock(monkeypatch):
    monkeypatch.setattr(ats_sniper, "GREENHOUSE_SLUGS", ("vercel",))
    monkeypatch.setattr(ats_sniper, "LEVER_SLUGS", ("neon",))
    monkeypatch.setattr(ats_sniper, "ASHBY_SLUGS", ("linear",))

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "greenhouse.io" in url:
            return httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "id": 1,
                            "title": "Full-Stack Engineer",
                            "location": {"name": "Remote - Global"},
                            "absolute_url": "https://job-boards.greenhouse.io/vercel/jobs/1",
                            "content": "Next.js & TypeScript",
                        }
                    ]
                },
            )
        if "lever.co" in url:
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "2",
                        "text": "Backend Engineer",
                        "hostedUrl": "https://jobs.lever.co/neon/2",
                        "categories": {"location": "Remote EMEA"},
                        "descriptionPlain": "Python & Rust",
                    }
                ],
            )
        return httpx.Response(
            200,
            json={
                "jobs": [
                    {
                        "id": "3",
                        "title": "Software Engineer",
                        "location": "Anywhere",
                        "isRemote": True,
                        "jobUrl": "https://jobs.ashbyhq.com/linear/3",
                        "descriptionPlain": "TypeScript",
                    }
                ]
            },
        )

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            return await fetch_ats_boards(client)

    jobs = asyncio.run(run())
    assert len(jobs) == 3
    assert {j.source for j in jobs} == {
        "Greenhouse (Vercel)",
        "Lever (Neon)",
        "Ashby (Linear)",
    }
