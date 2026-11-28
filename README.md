# pkp-utils

Personal tools for PKP Intercity tickets: fetch my tickets from ebilet.intercity.pl, send trip reminders and delay alerts. Runs on the laptop.

How it works (auth, API, gotchas): see [AGENTS.md](AGENTS.md).

## Setup

```sh
uv venv && uv pip install playwright
.venv/bin/python tools/login.py EMAIL_FILE PASSWORD_FILE data
```
