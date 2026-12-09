<p align="center">
  <img src="logo.png" width="130" height="130" alt="Telegram Job Hunter Logo">
</p>

<h1 align="center">Telegram Job Hunter — v3.0.0 Zero-API-Key Direct-Contact Sniper</h1>

<p align="center">
  <strong>Autonomous, multi-user Python job intelligence engine &amp; interactive Telegram Mini-CRM requiring zero external LLM/AI API keys and zero account logins</strong><br>
  Only <code>TELEGRAM_BOT_TOKEN</code> is required (<code>TELEGRAM_CHAT_ID</code> optional for CLI / GitHub Actions).
</p>

<p align="center">
  <a href="https://github.com/meeedsahtoute/telegram-job-hunter/actions/workflows/ci.yml"><img src="https://github.com/meeedsahtoute/telegram-job-hunter/actions/workflows/ci.yml/badge.svg" alt="CI Tests"></a>
  <img src="https://img.shields.io/badge/python-3.12%2B-blue?logo=python&logoColor=white" alt="Python 3.12+">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="MIT License"></a>
  <img src="https://img.shields.io/badge/release-v3.0.0-purple" alt="Release v3.0.0">
</p>

---

## v3.0.0 Highlights
- **Direct ATS Company Boards (`sources/ats_boards.py` / `sources/ats_sniper.py`):** Sweeps **40** verified remote-friendly tech companies directly from unauthenticated **Greenhouse**, **Lever**, and **Ashby** JSON APIs before listings saturate aggregators (configurable via `ATS_*_COMPANIES` env vars).
- **Fuzzy Cross-Source Deduplication (`core/intelligence.py`):** Normalizes company + title with `rapidfuzz` (automatic `difflib` fallback) so duplicate postings across LinkedIn Guest and ATS boards never alert twice.
- **Ghost-Job Risk Detector (`Low / Medium / High`):** Scores posting age (`>30d`), repeated repost fingerprints in SQLite history, and evergreen talent-pool copy, displaying a clear badge on every lead card.
- **Telegram Mini-CRM & Recruiter Sniper (`bot/telegram_bot.py`):**
  - `🎯 Find Recruiter`: One-tap pre-filled LinkedIn people search (`Technical Recruiter OR Hiring Manager`) for the target company.
  - `📄 Tailored CV`: Instant single-page ATS PDF resume tailored in pure Python (`fpdf2`) to the role's stack and projects.
  - `✅ Mark Applied`: Records `{applied_at, follow_up_due (+5 days)}` in SQLite and automatically pings you when 5-day follow-ups come due (`/followups`).
  - `🚫 Blacklist Company`: Persistently filters unwanted companies out of future scans.
  - `/pipeline`: Live Mini-CRM overview of applied roles, pending follow-ups, and blacklisted companies.
- **Zero-Noise Git History & Docker Self-Hosting:** Scheduled GitHub Actions state snapshots live on a dedicated orphan `state` branch (`main` stays 100% pure source code), backed by multi-stage `Dockerfile`, `docker-compose.yml`, and `pytest` CI.

## Architecture

```mermaid
flowchart LR
    S["12+ Free Sources\n(Greenhouse, Lever, Ashby, LinkedIn Guest,\nHN, Reddit RSS, GitHub/Algora Bounties, Remote APIs)"]
    --> F["Pre-Filter & Deep Link X-Ray\n(Paywall Nuker, Role/Geo Guard, Email Harvest)"]
    --> I["Intelligence Engine\n(rapidfuzz Dedup + Ghost-Job Risk Score)"]
    --> B["LocalBrain & CV Builder\n(0-API Weighted Score, Pitch, Darija, 1-Page PDF)"]
    --> CRM["Telegram Mini-CRM\n(Find Recruiter, Tailored CV, Applied +5d Follow-up, Blacklist)"]
```

## Quick Start (Local)

```powershell
copy .env.example .env
# Fill TELEGRAM_BOT_TOKEN (and optionally TELEGRAM_CHAT_ID)
pip install -r requirements.txt
python main.py --dry-run
python main.py --bot
```

## Self-Hosting with Docker

```powershell
copy .env.example .env
# Fill TELEGRAM_BOT_TOKEN in .env
docker compose up -d --build
```

## Running Tests

```powershell
pytest -v
python -m compileall -q .
```

## License

MIT © 2026 Mohammed Assahtout — see [LICENSE](LICENSE).
