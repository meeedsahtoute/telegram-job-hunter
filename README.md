# Telegram Job Hunter — Zero-API-Key Direct-Contact Sniper

Autonomous, multi-user Python job intelligence engine and interactive Telegram bot that scans **10+ free job sources concurrently**, eliminates paywalled middleman platforms, runs async **Deep Link X-Ray** redirect/email checks, and scores opportunities locally with **zero external LLM or AI API keys**.

## Why Zero External API Keys?
Only `TELEGRAM_BOT_TOKEN` is required (plus optional `TELEGRAM_CHAT_ID` for GitHub Actions / CLI broadcasts). All scoring, entity extraction, freshness weighting, personalized pitch synthesis, and Moroccan Darija summaries execute locally in pure Python (`core/local_brain.py`).

## Architecture
- `sources/` — Concurrent `asyncio` + `httpx` fetchers across Hacker News (`Who is hiring` + HN Jobs), Reddit (`r/forhire`, `r/freelance_forhire`, `r/hiring`, `r/remotejs`, `r/Jobs4Bitcoins`, `r/laravel`, `r/nextjs` with ETag caching), GitHub & Algora open bounties, Remotive, Himalayas, Jobicy, Arbeitnow, WorkingNomads, RemoteOK, We Work Remotely (Programming + Full-Stack), and Dev.to `#hiring`.
- `core/local_brain.py` — Weighted skill-cluster scoring (0–100), freshness boost (`+15` `<2h`, `+8` `<12h`), direct-contact boost (`+20` email/Reddit DM, `+10` free ATS/bounty), paywall/role/geo hard-nuke filters, dynamic human pitch generator, and Darija summary builder.
- `core/xray.py` — Deep Link X-Ray async probe following redirects to nuke hidden paywalls, detect free ATS portals (`greenhouse.io`, `lever.co`, `ashbyhq.com`, `workable.com`), and harvest `mailto:` / founder emails via `beautifulsoup4`.
- `core/db.py` — Multi-user SQLite database (`users`, `jobs` deduplicated pool, `user_leads`, `metrics`).
- `bot/telegram_bot.py` — Multi-user interactive `/start` onboarding wizard (skill toggles + mode selector), `/scan`, `/fresh`, `/direct`, `/bounties`, `/saved`, `/settings`, `/setportfolio`, `/stats`, and live `Applied` / `Save` / `Skip` card actions.

## Quick Start
```powershell
copy .env.example .env
# Fill TELEGRAM_BOT_TOKEN (and optionally TELEGRAM_CHAT_ID)
pip install -r requirements.txt
python main.py --dry-run
python main.py --bot
```
