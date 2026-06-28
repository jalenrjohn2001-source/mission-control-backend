# Mission Control

**Jchrono Inc.**

Automated outreach pipeline for local business website generation, personalized cold email, and deal management.

## System

- Lead scraping (Apify Google Maps)
- Batch website generation (Claude AI agents + Vercel deployment)
- Personalized cold email with before/after screenshots + revenue loss estimates
- Domain warm-up, send timing, and anti-spam protection
- Reply intelligence with conversational draft editing
- Website QA review with auto-approve logic
- Operator priority engine
- Real-time Mission Control dashboard

## Architecture

```
Lead → Scrape → Build → QA Review → Preview → Outreach → Reply → Draft → Approve → Close → Migration
```

## Tech

Python · Flask · Anthropic SDK · Google API (Gmail) · Apify · Vercel · Docker / Railway

## Setup

```bash
git clone https://github.com/jalenrjohn2001-source/mission-control-backend.git
cd mission-control-backend
pip install -r requirements.txt
cp .env.example .env   # then fill in your keys (see below)
```

### Required environment variables

| Variable | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | Claude API key (or set `CLAUDE_MODE=cli` to use the local `claude` binary) |
| `APIFY_TOKEN` | Lead scraping via Google Maps |
| `VERCEL_TOKEN` / `VERCEL_SCOPE` | Site deployment |
| `GMAIL_CLIENT_SECRET_PATH` / `GMAIL_TOKEN_PATH` | Gmail OAuth for sending email |

All values live in `.env` (gitignored). See `.env.example` for the full list.

## Usage

The pipeline is a set of composable scripts:

```bash
python scrape_leads.py      # 1. Pull leads
python batch_sites.py       # 2. Generate + deploy demo sites
python site_review.py       # 3. QA the generated sites
python batch_outreach.py    # 4. Send personalized cold email
python reply_intel.py       # 5. Triage and draft replies
```

Or run the dashboard to drive everything from one place:

```bash
python3 ~/batch-dashboard/server.py
# Open http://localhost:8080/mission
```

## Deploy

Ships as a container. `Dockerfile` and `railway.json` are included for one-click deploy to [Railway](https://railway.app).

```bash
docker build -t mission-control .
docker run --env-file .env mission-control
```

## License

Copyright 2026 Jchrono Inc. All rights reserved.

---

*Jeremiah 29:11*
