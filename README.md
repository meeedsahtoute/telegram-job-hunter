# Telegram Job Hunter — Zero-Paywall Direct-Contact Sniper

Autonomous developer lead sniper that finds **100% free direct-contact** freelance gigs, paid GitHub bounties, Hacker News founder emails, and worldwide remote roles matching Mohammed Assahtout's stack (`Next.js`, `React`, `TypeScript`, `JavaScript`, `Laravel`, `PHP`, `MySQL`, `Python`, `Tailwind CSS`, `Rust`, `Kotlin`, `Android TV`, `WebGL`, `Automation`).

## Architecture

- `sources/` — Concurrent async fetchers (`httpx`):
  - `reddit.py`: `.json` endpoints from `r/forhire`, `r/freelance_forhire`, `r/hiring`, `r/remotejs`, `r/Jobs4Bitcoins`, `r/laravel`, `r/nextjs` (`[Hiring]` client posts only, with direct `reddit.com/message/compose/?to=...` PM links).
  - `hackernews.py`: Algolia HN API for the latest monthly *"Ask HN: Who is hiring?"* thread, extracting remote developer posts and direct founder/CTO emails.
  - `github_bounties.py`: GitHub Search API for open paid/bounty issues (`bounty`, `💎 Bounty`, `algora`, `paid`) in `TypeScript`, `JavaScript`, `Python`, `PHP`, `Rust`, `Kotlin`.
  - `remote_apis.py`: Remotive API, Himalayas API, Jobicy API, Arbeitnow API, and WeWorkRemotely RSS.
- `core/`:
  - `filters.py`: Anti-paywall killer (URL/text + redirect probe rejecting Upwork, Freelancer, Fiverr, Toptal, FlexJobs, Bark, Thumbtack, Guru, etc.), hard non-engineering title blacklist, geo-lock filter, and stack matcher.
  - `db.py`: SQLite persistence (`data/jobs.db`) tracking seen job hashes/URLs, lead statuses (`new`, `applied`, `skipped`, `rejected`), match scores, and scan metrics.
  - `ai_engine.py`: Structured JSON analyzer via **Gemini**, **Groq**, or **GitHub Models** (with strict local fallback), producing `match_score` (0–100, alert threshold `>= 75`), 2-line Moroccan Darija summary, extracted email, and tailored pitch.
- `bot/telegram_bot.py`: Interactive Telegram command center (`/start`, `/scan`, `/bounties`, `/stats`) with inline `💬 DM on Reddit` / `✉️ Send Email` / `💎 Open Bounty` / `🔗 Open Listing` / `✅ Applied` / `❌ Skip` buttons.

## Quick Setup (Local)

1. Copy `.env.example` to `.env` and fill in your keys:
   ```powershell
   Copy-Item .env.example .env
   ```
   Required: `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, and at least one free LLM key (`GEMINI_API_KEY` or `GROQ_API_KEY`, or `GITHUB_TOKEN`).
2. Install dependencies:
   ```powershell
   pip install -r requirements.txt
   ```
3. Run a live dry-run test (prints 3 verified free direct-contact leads without sending Telegram alerts):
   ```powershell
   python main.py --dry-run
   ```
4. Start the interactive 24/7 Telegram bot (`/start`, `/scan`, `/bounties`, `/stats` + auto-scan every 30m):
   ```powershell
   python main.py --bot
   ```

## Free 24/7 Cloud Deployment Options

- **Scheduled Alerts Only (GitHub Actions — 100% Free):** `.github/workflows/hunt.yml` runs `python main.py` every 30 minutes. Add `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, and `GEMINI_API_KEY` (or `GROQ_API_KEY`) to GitHub Repository Secrets.
- **Full Interactive Bot 24/7 (Render / Railway / Koyeb Free Worker):** Deploy as a background worker running `python main.py --bot` with the `.env` variables configured so `/start`, `/scan`, `/bounties`, `/stats`, and `✅ Applied` / `❌ Skip` buttons respond instantly anytime.
