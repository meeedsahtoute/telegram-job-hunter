<p align="center">
  <img src="logo.png" width="130" height="130" alt="Telegram Job Hunter Logo">
</p>

<h1 align="center">Telegram Job Hunter — v5.0.0 Autonomous Sniper, Deep Recon &amp; Voice Copilot</h1>

<p align="center">
  <strong>First-Hour Job Sniper, Semi-Auto ATS Form Filler with Screenshot Gate, Deep Technical Recon Audit PDFs, Neural Voice Mock Interviewer &amp; Zero-Touch Gmail CRM</strong><br>
  Only <code>TELEGRAM_BOT_TOKEN</code> is required. Add <code>GEMINI_API_KEY</code> for AI match scoring, open-ended Q&amp;A, tailored CV bullets &amp; voice evaluation (graceful local fallbacks included).
</p>

<p align="center">
  <a href="https://github.com/meeedsahtoute/telegram-job-hunter/actions/workflows/ci.yml"><img src="https://github.com/meeedsahtoute/telegram-job-hunter/actions/workflows/ci.yml/badge.svg" alt="CI Tests"></a>
  <img src="https://img.shields.io/badge/python-3.12%2B-blue?logo=python&logoColor=white" alt="Python 3.12+">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-green" alt="MIT License"></a>
  <img src="https://img.shields.io/badge/release-v5.0.0-purple" alt="Release v5.0.0">
</p>

---

## Architecture

```mermaid
flowchart LR
    S["12+ Live Sources\n(LinkedIn Guest 1h, Greenhouse/Lever/Ashby Watchlist,\nHN, Reddit RSS, GitHub/Algora Bounties, Remote APIs)"]
    --> F["Pre-Filter, X-Ray & Intelligence\n(Paywall/Geo Guard, Fuzzy Dedup, Ghost-Job Risk)"]
    --> AI["AI Quick Filter (Gemini Flash)\n(master_cv.json Fit Score, Gaps, Salary, Remote)"]
    --> TG["Telegram Command Center\n(Scannable Cards + Inline Apply Kit)"]
    TG --> CV["📄 Tailor CV (PDF)\nJake's Resume 1-Page A4"]
    TG --> AF["⚡ Auto-Fill Form\nPlaywright + Screenshot Approval Gate"]
    TG --> DR["🩻 Deep Recon\nStack/Headers/GitHub + Quick Wins PDF"]
    TG --> VI["🎙️ Mock Interview\nedge-tts Voice + 4-Turn Scorecard"]
    GM["📬 Gmail IMAP Poller\n(Interview / Rejected / Scam / 30d Ghosted)"] --> TG
```

---

## v5.0.0 Core Features

### 1. First-Hour Sniper & Direct ATS Watchlist
- **LinkedIn Guest (`sources/linkedin_guest.py`):** Queries the unauthenticated guest endpoint with `f_TPR=r3600` (last 1 hour, configurable via `LINKEDIN_TIME_WINDOW` or `/settings`), extracts full job descriptions & external ATS apply links, and flags roles with `< 10` applicants as `🔥 Low Competition`.
- **Direct ATS Boards (`companies_watchlist.json` + `sources/ats_sniper.py`):** Sweeps public **Greenhouse**, **Lever**, and **Ashby** JSON boards, editable live via `/watchlist`.
- **AI Quick Filter (`core/ai_scorer.py`):** Evaluates jobs against `master_cv.json` via Gemini Flash strict JSON (`match_score`, `fit_summary`, `missing_skills`, `salary_extracted`, `remote_eligibility`) with default `MIN_MATCH_SCORE=70`.

### 2. Semi-Auto ATS Form Filler with Human Approval Gate (`core/auto_applier.py`)
- **Hybrid Deterministic + AI Q&A:** Static fields (`full_name`, `email`, `phone`, `linkedin_url`, `github_url`, `work_authorization`, `desired_salary`, `years_experience`, `notice_period`) map deterministically from `apply_answers.json` (0 LLM tokens). Open-ended questions use `common_qa.md` + `master_cv.json`.
- **Semantic Playwright Automation:** Uses `get_by_label` / `get_by_placeholder` / `get_by_role`, auto-attaches `CV_<Company>_<Role>.pdf`, detects CAPTCHAs/login walls cleanly, and **always pauses before Submit** to send you a full-page screenshot with **`🚀 Confirm & Submit`** and **`❌ Cancel`** buttons (with automatic browser session TTL cleanup).

### 3. Deep Technical Recon & Proof-of-Work Audit PDF (`core/deep_recon.py`)
- **Zero-Paid-API Company X-Ray:** Measures homepage TTFB latency, inspects HTTP security headers (`CSP`, `HSTS`, `X-Frame-Options`, `X-Content-Type-Options`) and SEO meta tags, detects frontend/edge stack signals (`Next.js`, `React`, `Cloudflare`, `Vercel`, `AWS`), checks domain MX records via DoH, harvests public `careers@`/`jobs@` emails, and queries public GitHub org repos & open issues.
- **Deliverables:** Sends a technical briefing + Proof-of-Work Cold Email & LinkedIn DM + a 1-page **`Quick_Wins_Audit_<Company>.pdf`** strictly grounded in live scan evidence.

### 4. Voice Mock Interviewer inside Telegram (`core/voice_interviewer.py`)
- **Free Neural Voice (`edge-tts`):** Speaks realistic Engineering Manager interview questions as Telegram voice notes (with automatic text fallback).
- **4-Turn Adaptive Loop + Gemini Multimodal Audio:** Reply with a Telegram **Voice Note** (English or French) or text across 4 adaptive turns (Intro/Project -> Stack Deep-Dive -> Debugging/Architecture -> Dynamic Follow-Up) and finish with a graded **Interview Scorecard** (`Technical Accuracy`, `Communication & Clarity`, `STAR Structure`, language coaching, `Hire / Lean Hire / No-Hire` verdict, and 3 actionable fixes).

### 5. Zero-Touch Gmail IMAP Auto-Tracker (`core/gmail_sync.py`)
- Optional read-only `imaplib` background poller (`GMAIL_EMAIL` + `GMAIL_APP_PASSWORD`) that never stores full email bodies.
- Detects `🎉 Interview` (pushes high-priority alert with a 1-tap `🎙️ Mock Interview` launcher), silently updates `❌ Rejected`, flags `⚠️ Potential Scam` replies, and marks 30-day silent applications as `👻 Ghosted` in `/pipeline`.

---

## Demo Walkthrough

1. Tap **`⚡ Auto-Fill Form`** on a Greenhouse/Lever/Ashby card -> bot tailors `CV_<Company>_<Role>.pdf`, attaches it, fills fields, and sends a full-page screenshot -> review and tap **`🚀 Confirm & Submit`** (or **`❌ Cancel`**).
2. Tap **`🩻 Deep Recon`** -> receive live stack/headers/GitHub findings, a tailored proof-of-work pitch, and a 1-page `Quick_Wins_Audit_<Company>.pdf`.
3. Tap **`🎙️ Mock Interview`** (or run `/interview <company>`) -> receive Voice Note Q1 -> reply with your voice note -> complete 4 adaptive turns -> get your Hire/No-Hire Scorecard.
4. Run `/syncgmail` (or let background sync run every 15m) -> `/pipeline` updates automatically with `🎉 Interviews`, `❌ Rejections`, and `👻 30d Ghosted`.

---

## Bot Commands

| Command | Description |
| :--- | :--- |
| `/start` | Interactive onboarding wizard (skills, scan mode, launch) |
| `/scan` | Live scan across ATS watchlist, LinkedIn Guest & free feeds |
| `/fresh` | First-mover leads posted recently |
| `/direct` | Direct founder emails & Reddit DMs only |
| `/bounties` | Open paid GitHub & Algora bounties |
| `/interview [job]` | Launch a 4-turn Voice Mock Interview (`/endinterview` to stop) |
| `/syncgmail` | Poll Gmail read-only IMAP for replies & mark 30d ghosted apps |
| `/settings [score]` | Toggle alerts, AI Quick Filter, `MIN_MATCH_SCORE` (default 70), LinkedIn window |
| `/watchlist` | Manage `companies_watchlist.json` (`/watchlist add greenhouse stripe`) |
| `/blacklist` | Manage blacklisted companies (`/blacklist add Acme`) |
| `/pipeline` | Mini-CRM: interviews, applied, ghosted, follow-ups & blacklist |
| `/followups` | Check 5-day applied leads due for follow-up |
| `/saved` | View bookmarked opportunities |
| `/setprofile` | Update CV contact info: `Name \| Email \| Portfolio \| GitHub` |
| `/stats` | Personal & global radar stats |

---

## Quick Start (Local)

```powershell
copy .env.example .env
copy apply_answers.example.json apply_answers.json
# Fill TELEGRAM_BOT_TOKEN (and optionally GEMINI_API_KEY, GMAIL_EMAIL, GMAIL_APP_PASSWORD)
pip install -r requirements.txt
playwright install chromium
python main.py --dry-run
python main.py --bot
```

## Running Tests

```powershell
pytest -v
python -m compileall -q .
```

## License

MIT © 2026 Mohammed Assahtout — see [LICENSE](LICENSE).
