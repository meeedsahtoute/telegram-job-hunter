<p align="center">
  <img src="logo.png" width="130" height="130" alt="Telegram Job Hunter Logo">
</p>

<h1 align="center">Telegram Job Hunter — GOD-MODE++ (Zero External API Keys)</h1>

<p align="center">
  <strong>Autonomous, multi-user Python job intelligence engine and interactive Telegram bot requiring zero external LLM/AI API keys and zero account logins</strong><br>
  Only <code>TELEGRAM_BOT_TOKEN</code> is required (<code>TELEGRAM_CHAT_ID</code> optional for CLI / GitHub Actions).
</p>

## Core Modules
- **`sources/ats_sniper.py` (Direct ATS Company Sniper):** Sweeps ~40 verified active remote-friendly companies directly from public Greenhouse, Lever, and Ashby JSON APIs concurrently (`asyncio.Semaphore(10)`, `6s` timeout).
- **`sources/linkedin_guest.py` (Login-Free LinkedIn Guest Sniper):** Pulls fresh remote developer postings (`f_WT=2`) from LinkedIn's unauthenticated public guest search endpoint via `BeautifulSoup` with rotating headers and graceful `429` handling.
- **`sources/` (10+ Concurrent Feeds):** Hacker News (`Who is hiring` + startup posts), Reddit RSS feeds, GitHub & Algora open bounties, Remotive, Himalayas, Jobicy, Arbeitnow, WorkingNomads, RemoteOK, We Work Remotely, and Dev.to `#hiring`.
- **`core/cv_generator.py` (1-Click Local PDF CV Generator):** Pure-Python `fpdf2` generator producing single-page ATS resumes dynamically tailored to each job's detected skills and project relevance (**Telegram Job Hunter**, **M-Assahtout-TV**, **Joepify / Portfolio**), delivered directly in Telegram via `📄 Tailored CV`.
- **`core/local_brain.py` & `core/xray.py`:** Local weighted skill scoring (`0–99`), freshness boosts, Deep Link X-Ray (redirect paywall killer, ATS detection, email harvesting), dynamic human pitches, Moroccan Darija summaries, and **Ghost Job Detector** (`>21d` stale, `14d+` repost fingerprints, evergreen talent pools).
- **`core/db.py` & `bot/telegram_bot.py`:** Multi-user SQLite database (`users`, `jobs` pool, `user_leads` CRM) supporting `/start`, `/scan`, `/fresh`, `/direct`, `/bounties`, `/saved`, `/followups` (automatic 4-day follow-up reminders), `/setprofile`, `/settings`, and `/stats`.

## Quick Start
```powershell
copy .env.example .env
# Fill TELEGRAM_BOT_TOKEN (and optionally TELEGRAM_CHAT_ID)
pip install -r requirements.txt
python main.py --dry-run
python main.py --bot
```
