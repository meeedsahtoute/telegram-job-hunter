# Telegram AI Job Hunter Agent

Automated freelance & remote developer job hunter powered by Python, Gemini REST API, Telegram Bot API, and GitHub Actions (runs every 30 minutes).

## Features

- **Multi-Source Scraping (`scrapers.py`)**:
  - Reddit RSS (`r/forhire`, `r/freelance_forhire`, `r/slavelabour`)
  - RemoteOK JSON API
  - Remotive JSON API (`software-dev`)
  - We Work Remotely RSS (`remote-programming-jobs`)
- **Deduplication (`state.py`)**: Tracks up to the latest 1,500 processed job IDs in `data/seen_jobs.json`.
- **AI Filtering & Pitching (`ai_filter.py`)**: Fast local keyword pre-filter + Gemini (`gemini-2.5-flash` with fallback to `gemini-2.0-flash`) scoring, Moroccan Darija summary, and concise human pitch.
- **Telegram Alerts (`notifier.py`)**: Sends matches (`score >= 7`) with clickable job link and one-tap copyable `<pre>` pitch.

## GitHub Secrets Required

Add these 3 repository secrets under **Settings -> Secrets and variables -> Actions**:

1. `GEMINI_API_KEY` — Your Google AI Studio Gemini API key.
2. `TELEGRAM_BOT_TOKEN` — Token from `@BotFather`.
3. `TELEGRAM_CHAT_ID` — Your Telegram user or group chat ID.

## Local Setup & Testing

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Run a dry-run (scrapes live feeds and previews pre-filtered / AI-scored jobs without sending Telegram alerts or saving `data/seen_jobs.json`):

```powershell
python main.py --dry-run
```

Test Telegram delivery (requires `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` set in your environment):

```powershell
$env:TELEGRAM_BOT_TOKEN="your-bot-token"
$env:TELEGRAM_CHAT_ID="your-chat-id"
python main.py --test-telegram
```

Run the full pipeline locally:

```powershell
$env:GEMINI_API_KEY="your-gemini-key"
$env:TELEGRAM_BOT_TOKEN="your-bot-token"
$env:TELEGRAM_CHAT_ID="your-chat-id"
python main.py
```
