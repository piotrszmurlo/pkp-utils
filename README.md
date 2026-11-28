# pkp-utils

Personal tools for PKP Intercity tickets: fetch my tickets from ebilet.intercity.pl, send trip reminders and delay alerts. Runs on the laptop.

## How it works

- **Auth**: OAuth via `sso.intercity.pl` (client `eic_2`). `tools/login.py` logs in once with email/password in headless Chromium (the site sits behind Akamai Bot Manager, so the login form needs a real browser) and saves tokens to `data/token.json` (mode 600, gitignored).
- **Tokens**: access token lives 6 h, refresh token 30 days and rotates on every refresh. Refresh is a plain HTTP `POST https://sso.intercity.pl/oauth_server/oauth/token` (`grant_type=refresh_token`, Basic auth for client `eic_2` as used by the web app). Refreshing at least monthly keeps the session alive without the password.
- **Tickets**: `POST https://api-gateway.intercity.pl/server/private/endpoint/Sprzedaz` with `Authorization: Bearer …`, `urzadzenieNr: "956"` and a `metoda`:
  - `pobierzIdentyfikatoryBiletow` — list (`biletTyp`, `historia` 0/1, `listaTyp: 2`, `wynikowNaStronie`, `numerStrony`, `sortowanie`)
  - `pobierzBilet` — details (`transakcjaNr`, `biletSeria`, `biletNr`, `biletKod`)
  - `pobierzBiletPDF` — PDF (`biletSeria`, `biletNr`, `biletJezyk`)
- Plain HTTP requests need browser-like headers (User-Agent, Accept-Language, Origin/Referer), otherwise Akamai stalls the connection.

Only read-only methods are used. The API is undocumented and may change.

## Setup

```sh
uv venv && uv pip install playwright
.venv/bin/python tools/login.py EMAIL_FILE PASSWORD_FILE data
```
Uses system Chromium at `/usr/bin/chromium`.
