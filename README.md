# Telegram AI Job Hunter Agent

Automated freelance & remote developer job hunter powered by Python, **GitHub Models** (`openai/gpt-4o-mini` via the built-in `GITHUB_TOKEN`, with zero external AI API keys required), Telegram Bot API, and GitHub Actions (runs every 30 minutes).

## Features

- **Multi-Source Scraping (`scrapers.py`)**:
  - Reddit RSS (`r/forhire`, `r/freelance_forhire`, `r/slavelabour`)
  - RemoteOK JSON API
  - Remotive JSON API (`software-dev`)
  - We Work Remotely RSS (`remote-programming-jobs`)
- **Deduplication (`state.py`)**: Tracks up to the latest 1,500 processed job IDs in `data/seen_jobs.json`.
- **AI Filtering & Pitching (`ai_filter.py`)**: Fast local keyword pre-filter + GitHub Models (`openai/gpt-4o-mini` via `https://models.github.ai/inference/chat/completions`) for scoring, Moroccan Darija summary, and concise human pitch — with an automatic pure-Python scorer & pitch generator fallback when `GITHUB_TOKEN` is missing or rate-limited.
- **Telegram Alerts (`notifier.py`)**: Sends matches (`score >= 7`) with clickable job link and one-tap copyable `<pre>` pitch.

## GitHub Secrets Required

Only 2 manual secrets are required under **Settings -> Secrets and variables -> Actions** (`GITHUB_TOKEN` is provided automatically by GitHub Actions with `models: read` permission):

1. `TELEGRAM_BOT_TOKEN` — Token from `@BotFather`.
2. `TELEGRAM_CHAT_ID` — Your Telegram user or group chat ID.

## Local Setup & Testing

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Run a dry-run (scrapes live feeds and previews scored jobs & pitches using `GITHUB_TOKEN` if set, or the local Python fallback if omitted, without sending Telegram alerts or saving `data/seen_jobs.json`):

```powershell
python main.py --dry-run
```

Test Telegram delivery:

```powershell
$env:TELEGRAM_BOT_TOKEN="your-bot-token"
$env:TELEGRAM_CHAT_ID="your-chat-id"
python main.py --test-telegram
```

Run the full pipeline locally (optional `GITHUB_TOKEN` enables GitHub Models; otherwise local fallback runs):

```powershell
$env:GITHUB_TOKEN="your-github-pat-with-models-read"
$env:TELEGRAM_BOT_TOKEN="your-bot-token"
$env:TELEGRAM_CHAT_ID="your-chat-id"
python main.py
```
