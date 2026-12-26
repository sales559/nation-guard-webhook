# NationGuard webhook

Bland.ai post-call webhook for Nation Guard Insurance. It receives completed-call data and updates the Airtable CRM.

This repository is **public**. Never commit tokens, passwords, `.env` files, or personal phone numbers.

## What it does

- Accepts Bland.ai call-complete events
- Writes the lead into Airtable
- Can send a follow-up SMS when the caller asked for the application link

## Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

Set these environment variables on the host. Do not put the values in git:

- `AIRTABLE_TOKEN`
- `TWILIO_ACCOUNT_SID`
- `TWILIO_AUTH_TOKEN`
- `TWILIO_FROM_NUMBER`

## Run locally

```bash
python bland_webhook_handler.py
```

CI compiles the handler and fails if a secret file is tracked.
