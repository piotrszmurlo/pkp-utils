# pkp-utils

Personal tool for one PKP Intercity account. It fetches the user's tickets from ebilet.intercity.pl and sends trip reminders and delay alerts. It runs on this laptop, so alerts and token refresh work only while the laptop is awake. The user works remotely from the T3 mobile app, so every step has to run headless on this machine. Ask for credentials with `request_secret` (`delivery: "file"`), never in chat.

## Status (2026-11-28)

- Done: login, token refresh over plain HTTP, ticket list.
- Next: a systemd user service that polls tickets, refreshes tokens, sends reminders and checks delays.
- Open decisions for the user:
  - alert channel (ntfy suggested, or Telegram)
  - reminder timing (suggested: 20:00 the day before; 1 h before; seat info 30 min before; delay changes of ≥5 min, from 2 h before departure until arrival)
  - whether to store the password so the app can log in again by itself (copies of the email and password from the first login still sit in `~/.t3/userdata/secrets/files/`)

## Intercity API

This is the web app's internal API, which is undocumented. It was reverse-engineered from the SPA bundle: `https://ebilet.intercity.pl/static/js/main.*.js` and the runtime config `https://ebilet.intercity.pl/env.js`. When something breaks or you need a new call, download the current bundle and grep it for `metoda:"…"`. Each API call is a JSON POST whose `metoda` field names the operation.

**Read-only rule:** call only the `pobierz*` methods. The same token can also cancel and refund tickets (`anulujBilet`, `zwrocBilet`, …).

### Auth

- OAuth server: `https://sso.intercity.pl/oauth_server`, client `eic_2`. The login form is at `/login`, with fields `#username`, `#password` and button `#submit-btn`.
- [tools/login.py](tools/login.py) logs in with headless system Chromium (`/usr/bin/chromium`). It reads the token from the page's `sessionStorage.eic2Token` and saves it to `data/token.json` with mode 600.
- Token lifetime:
  - access token: 6 h
  - refresh token: 30 days, rotated on every refresh. Always save the new token.
- Refresh request: `POST {sso}/oauth/token`, form-encoded `grant_type=refresh_token&refresh_token=…`, with header `Authorization: Basic ZWljXzI6QGRtaW4hU3pjeg==`. This client credential is public and comes from the bundle.

### Tickets

`POST https://api-gateway.intercity.pl/server/private/endpoint/Sprzedaz`, `Authorization: Bearer <access>`. Every body includes `"urzadzenieNr": "956"`.

| `metoda` | Params | Returns |
|---|---|---|
| `pobierzIdentyfikatoryBiletow` | `biletTyp` (1 single, 2/4 other kinds), `historia` 0 upcoming / 1 past, `listaTyp: 2`, `wynikowNaStronie`, `numerStrony`, `sortowanie: 0` | `identyfikatory[]`: `transakcjaNr`, `biletSeria`, `biletNr`, `waznoscBiletuOd`, `stacjaOd[]`, `stacjaDo[]`, `nrPociagu[]`, `klasa`, `zwrocony`, `anulowany`, `oplacony`; plus `paginacja` |
| `pobierzBilet` | `transakcjaNr`, `biletSeria`, `biletNr`, `biletKod` | ticket details (carriage, seat). Not yet inspected. |
| `pobierzBiletPDF` | `biletSeria`, `biletNr`, `biletJezyk: "PL"` | PDF |

Skip tickets with `zwrocony == 1` (refunded) or `anulowany == 1` (cancelled).

## Akamai gotchas

Both hosts sit behind Akamai Bot Manager. When it blocks a request, the connection **hangs silently** with no error status, so always set a timeout.

- In plain HTTP calls, send browser-like headers (`User-Agent` Chrome, `Accept-Language: pl-PL`, `Origin`/`Referer: https://ebilet.intercity.pl/`). With those, Python `urllib` works.
- For Playwright, set a real Chrome `user_agent` (the default `HeadlessChrome` UA hangs) and pass `--disable-blink-features=AutomationControlled`.
- Dismiss the Cookiebot banner first (`#CybotCookiebotDialogBodyButtonDecline`), because it covers the "Zaloguj się" button.
- Poll at a low rate. Delay data comes from PLK's Portal Pasażera, and PLK has blocked heavy scrapers there before.

## Data

`data/` is gitignored and mode 700. It holds tokens and personal ticket data. Commit nothing from it, and print token metadata (expiry, keys), never token values.
