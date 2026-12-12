<p align="center">
  <img src="logo.png" width="130" height="130" alt="Telegram Job Hunter Logo">
</p>

<h1 align="center">Telegram Job Hunter — v4.0.0 Sniper + One-Click Apply Kit</h1>

<p align="center">
  <strong>First-Hour LinkedIn &amp; Direct ATS Job Sniper, AI Quick Filter (Gemini Flash), 1-Click Jake's Resume PDF Generator &amp; Outreach Kit</strong><br>
  Only <code>TELEGRAM_BOT_TOKEN</code> is required. Add <code>GEMINI_API_KEY</code> to unlock AI fit scoring, bullet tailoring &amp; outreach generation (graceful local fallback when omitted).
</p>

<p align="center">
  <a href="https://github.com/meeedsahtoute/telegram-job-hunter/actions/workflows/ci.yml"><img src="https://github.com/meeedsahtoute/telegram-job-hunter/actions/workflows/ci.yml/badge.svg" alt="CI Tests"></a>
  <img src="https://img.shields.io/badge/python-3.12%2B-blue?logo=python&logoColor=white" alt="Python 3.12+">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="MIT License"></a>
  <img src="https://img.shields.io/badge/release-v4.0.0-purple" alt="Release v4.0.0">
</p>

---

## What's New in v4.0.0

- **First-Hour LinkedIn Guest Sniper (`sources/linkedin_guest.py`):** Queries LinkedIn's unauthenticated guest endpoint with `f_TPR=r3600` (last 1 hour, configurable via `LINKEDIN_TIME_WINDOW` or `/settings`), fetches full job posting details (`jobPosting/{id}`), extracts external apply links, and flags roles with `< 10` applicants as `🔥 Low Competition`.
- **Watchlist-Driven Direct ATS Boards (`companies_watchlist.json` + `sources/ats_sniper.py`):** Sweeps public JSON APIs for **Greenhouse**, **Lever**, and **Ashby** companies listed in `companies_watchlist.json` (manageable live via `/watchlist`).
- **AI Quick Filter & Match Scorer (`core/ai_scorer.py`):** Evaluates scraped jobs against `master_cv.json` using **Gemini Flash** (with clean provider abstraction and automatic local fallback) returning strict JSON: `match_score`, `fit_summary`, `missing_skills`, `salary_extracted`, and `remote_eligibility`. Only alerts jobs scoring `>= MIN_MATCH_SCORE` (default `70`).
- **Upgraded Job Cards & One-Click Apply Kit (`bot/telegram_bot.py`):**
  - `📄 Tailor CV (PDF)`: Rewrites & reorders bullets/skills against the JD with a strict **anti-hallucination validator** (never invents companies, titles, degrees, dates, or tools), injects into a single-page A4 **Jake's Resume** HTML/CSS template (zero tables/graphics), and renders PDF via **Playwright Chromium** (`fpdf2` fallback) as `CV_<CompanyName>_<Role>.pdf`.
  - `✉️ Cold Email / DM`: Generates a crisp 4–5 line Cold Email + a `<= 300`-char LinkedIn DM grounded in your real `master_cv.json` projects, formatted in copyable monospace blocks.
  - `✅ Mark Applied`: Logs the role in SQLite CRM and schedules a 5-day follow-up reminder.
  - `🚫 Blacklist Company`: Persistently blocks the company from future alerts and updates the card.
- **Anti-Ghost & Deduplication (`core/intelligence.py`, `core/db.py`):** Normalizes `(company, title)` fingerprints, deduplicates cross-source postings preferring direct email/ATS, and scores ghost-job risk (`Low / Medium / High`).

## Bot Commands

| Command | Description |
| :--- | :--- |
| `/start` | Interactive onboarding wizard (skills, scan mode, launch) |
| `/scan` | Live scan across ATS watchlist, LinkedIn Guest & free feeds |
| `/fresh` | First-mover leads posted recently |
| `/direct` | Direct founder emails & Reddit DMs only |
| `/bounties` | Open paid GitHub & Algora bounties |
| `/settings [score]` | Toggle alerts, AI Quick Filter, `MIN_MATCH_SCORE` (default 70), LinkedIn window (`1h`/`6h`/`24h`) |
| `/watchlist` | View or edit `companies_watchlist.json` (`/watchlist add greenhouse stripe`, `/watchlist remove lever outreach`) |
| `/blacklist` | View or edit blacklisted companies (`/blacklist add Acme`, `/blacklist remove Acme`) |
| `/pipeline` | Mini-CRM overview: applied jobs, pending 5-day follow-ups & blacklist |
| `/followups` | Check applied leads due for a 5-day follow-up |
| `/saved` | View bookmarked opportunities |
| `/setprofile` | Update CV contact info: `Name \| Email \| Portfolio \| GitHub` |
| `/stats` | Personal & global radar stats |

## `master_cv.json` Format

If `master_cv.json` does not exist at startup, a clean sample template is generated automatically. Customize it with your real experience and projects:

```json
{
  "profile": {
    "full_name": "Your Name",
    "headline": "Full-Stack Web & Automation Engineer",
    "location": "Remote / Worldwide",
    "email": "you@example.com",
    "phone": "",
    "portfolio_url": "https://your-portfolio.dev",
    "github_url": "https://github.com/yourhandle",
    "linkedin_url": "https://linkedin.com/in/yourhandle"
  },
  "summary": "Concise 2-sentence engineering summary.",
  "skills": {
    "languages": ["TypeScript", "Python", "SQL"],
    "frameworks": ["Next.js", "React", "FastAPI"],
    "tools_and_infra": ["PostgreSQL", "Docker", "Playwright"]
  },
  "experience": [
    {
      "title": "Software Engineer",
      "company": "Acme Corp",
      "location": "Remote",
      "start_date": "Jan 2025",
      "end_date": "Present",
      "bullets": ["Real achievement grounded in metrics/tools you actually used."]
    }
  ],
  "projects": [
    {
      "name": "Project Name",
      "tech": ["Python", "Playwright", "SQLite"],
      "url": "https://github.com/yourhandle/project",
      "bullets": ["What you built and shipped."]
    }
  ],
  "education": [
    {
      "degree": "B.Sc. Computer Science",
      "institution": "University Name",
      "location": "City",
      "start_date": "2021",
      "end_date": "2025"
    }
  ],
  "languages": ["English (Fluent)"],
  "availability": "Immediate remote availability"
}
```

## Quick Start (Local)

```powershell
copy .env.example .env
# Fill TELEGRAM_BOT_TOKEN (and optionally GEMINI_API_KEY, TELEGRAM_CHAT_ID)
pip install -r requirements.txt
playwright install chromium
python main.py --dry-run
python main.py --bot
```

## Self-Hosting with Docker

```powershell
copy .env.example .env
# Fill TELEGRAM_BOT_TOKEN (and GEMINI_API_KEY) in .env
docker compose up -d --build
```

## Running Tests

```powershell
pytest -v
python -m compileall -q .
```

## License

MIT © 2026 Mohammed Assahtout — see [LICENSE](LICENSE).
