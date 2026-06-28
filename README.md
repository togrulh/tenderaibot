# Tender Radar

Tender Radar is a Python MVP for monitoring Azerbaijan public procurement opportunities from `etender.gov.az`, matching tenders against a company profile, and serving the workflow through a Telegram bot.

## What it does

- Fetches current public tenders from `etender.gov.az`.
- Scores tenders against configurable company keywords, negative keywords, buyer preferences, and category codes.
- Suggests tender categories during Telegram onboarding.
- Tracks saved opportunities in a local SQLite pipeline.
- Generates DOCX application packs with supplier details and risk notes.
- Sends Telegram commands and automatic alerts from environment-based credentials.

## Project structure

```text
tender_radar/
  cli.py                 # CLI entrypoint
  etender.py             # Public tender API client and response normalization
  scoring.py             # Tender matching and scoring logic
  telegram_bot.py        # Telegram polling bot and command handlers
  storage.py             # SQLite-backed profiles, pipeline, and alert state
  application_pack.py    # DOCX application pack generation
  risk.py                # Rule-based tender risk checks
tests/
  test_scoring.py        # Focused scoring regression tests
```

Runtime files such as SQLite databases, logs, generated DOCX files, local profiles, and bot tokens are intentionally excluded from Git.

## Requirements

- Python 3.11+
- Telegram bot token for bot mode

The current MVP uses the Python standard library only.

## Run locally

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e .
python -m unittest
```

Fetch live public tenders:

```bash
tender-radar smoke --limit 5
```

Create and edit a local company profile:

```bash
tender-radar init-profile --output work/company_profile.json
tender-radar match --profile work/company_profile.json --limit 20 --min-score 35
```

The generated profile is intentionally simple. Before real use, edit `keywords`, `negative_keywords`, `category_codes`, buyer preferences, and company details.

## Telegram bot

Copy `.env.example` into your local environment manager and set a real token outside Git:

```bash
export TELEGRAM_BOT_TOKEN="replace-with-rotated-token"
export TENDER_RADAR_PROFILE="work/company_profile.json"
python3 -m tender_radar.cli bot-diagnose
python3 -m tender_radar.cli bot-poll-once --timeout 30
tender-radar bot
```

Supported commands:

- `/register` restarts company onboarding.
- `/profile` shows the current matching profile.
- `/matches [limit] [min_score]` fetches and scores current tenders.
- `/prepare [tender_id]` generates a DOCX application pack.
- `/risk [tender_id]` summarizes tender risks.
- `/review [tender_id]` shows next steps.
- `/save [tender_id]`, `/pipeline`, and `/status [tender_id] status` manage the tender pipeline.
- `/set_keywords keyword1, keyword2` updates matching keywords.
- `/alerts_on` and `/alerts_off` control automatic alerts.

## Public API contract

The client currently uses public JSON endpoints consumed by `etender.gov.az`:

- `GET https://etender.gov.az/api/events`
- `GET https://etender.gov.az/api/events/count`
- `GET https://etender.gov.az/api/events/{event_id}/base`
- `GET https://etender.gov.az/api/events/{event_id}/bomLines`

These endpoints are not documented as a stable external API, so response normalization is isolated in `tender_radar/etender.py`.

## Security notes

- Never commit `TELEGRAM_BOT_TOKEN`, `.env`, SQLite runtime databases, generated application packs, logs, or real company profiles.
- Treat generated tender documents as potentially sensitive if they contain supplier bank details, VÖEN, certificates, or contact information.
- Rotate any bot token that has been pasted into a chat, shell history, or committed by mistake.

## Portfolio positioning

This project demonstrates a production-style AI/data automation workflow: public data ingestion, deterministic scoring, Telegram bot operations, local persistence, document generation, and security-conscious packaging.
