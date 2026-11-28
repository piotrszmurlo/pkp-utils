# pkp-utils

Personal tool for one PKP Intercity account. It fetches the user's tickets from ebilet.intercity.pl and syncs them into a dedicated Google Calendar ("Pociągi"). Each train segment becomes one event with the carriage, seat, reservation number and refund deadline, plus a 1 h popup reminder and the ticket's Aztec code attached as an image. It runs on this laptop, so alerts and token refresh work only while the laptop is awake. The user works remotely from the T3 mobile app, so every step has to run headless on this machine. Ask for credentials with `request_secret` (`delivery: "file"`), never in chat.

## Layout and running

- `sync.py` is the entry point. Use `--dry-run` to print events without touching Google, and add `--history` to build them from past tickets for testing. It exits with 3 when the Intercity login is needed and 4 when the Google one is.
- `pkp/intercity.py` is the read-only API client. `pkp/events.py` turns a ticket into events. `pkp/gcal.py` is the Google Calendar client.
- `systemd/pkp-sync.{service,timer}` runs it every 3 hours (00:00, 03:00, …; missed runs catch up after wake). Both are symlinked into `~/.config/systemd/user/` and the timer is enabled. Logs: `journalctl --user -u pkp-sync`.
- Event ids are `pkp` + sha1(transakcjaNr-biletNr-segment). A sync upserts every wanted event and deletes the calendar's future events that are no longer wanted. Refunded and cancelled tickets drop out this way.

## Google Calendar

- Google Cloud project `pkp-utils` (not miso's), with a Desktop app OAuth client. The scopes are `calendar.app.created` and `drive.file`, so the script only sees calendars and Drive files it created itself. The Calendar and Drive APIs are both enabled in the project.
- Ticket codes: `pobierzBilet` returns `kod2D`, a base64 79×79 PNG of the Aztec code. `pkp/png.py` upscales it (stdlib only), the sync uploads it once per event into the Drive folder `/automation/pkp-utils` (tagged `appProperties.pkpKind=code`, `pkpKey`) and attaches it to the event (`supportsAttachments=true`). The folder id is saved as `drive_folder_id` in `data/google.json`, so the user may move it. `drive.file` can't see folders the user made, so the app creates its own `automation` folder. Codes of finished trips and of tickets no longer wanted are deleted from Drive and detached from their events. Without the Drive scope in the token the sync skips attachments.
- The OAuth app is **published** (In production, unverified) since 2026-11-28, so refresh tokens no longer expire after 7 days. Re-authorized the same day. While in Testing, Google revoked them after 7 days. To publish (no Google review needed; leave the logo empty, since uploading one triggers review), the Branding page needs a home page, privacy policy and authorized domain. These are served by GitHub Pages from `docs/`: `https://piotrszmurlo.github.io/pkp-utils/` and `…/privacy.html`, domain `piotrszmurlo.github.io`.
- The repo is public. Commit as the GitHub no-reply address (set in local git config), never the personal email.
- To re-authorize from the phone:
  1. Run `tools/google_auth.py url ID_FILE SECRET_FILE` for the consent URL. The client is already in `data/google.json`, so `gcal.auth_url` can rebuild it too.
  2. Get the redirect URL via `request_secret`. It is `http://localhost:8765/?code=…`, and the page fails to load on the phone, which is expected.
  3. Run `tools/google_auth.py code URL_FILE`.

## Status (2026-11-28)

- Running: the sync works end to end. It was tested with a temporary future event: create, update, delete, and restoring a deleted id.
- Verified with 5 real upcoming tickets. Not yet seen: multi-segment trips and `biletTyp` 4 (other ticket kinds).
- Ticket code attachments added 2026-11-28 (Drive scope granted the same day).
- Later: push alerts for delays (ntfy), as a separate step.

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
| `pobierzIdentyfikatoryBiletow` | `biletTyp` (1 single, 2/4 other kinds), `historia` 0 upcoming / 1 past, `listaTyp` 0 active / 2 refunded (2 is NOT the main list), `wynikowNaStronie`, `numerStrony`, `sortowanie: 0` | `identyfikatory[]`: `transakcjaNr`, `biletSeria`, `biletNr`, `waznoscBiletuOd`, `stacjaOd[]`, `stacjaDo[]`, `nrPociagu[]`, `klasa`, `zwrocony`, `anulowany`, `oplacony`; plus `paginacja` |
| `pobierzBilet` | `transakcjaNr`, `biletSeria`, `biletNr`, `biletKod` | ticket details: `bilety[].odcinki[]` (train, times, `miejsca[]` carriage/seat, reservation no.), refund/exchange deadlines, `kod2D` (base64 PNG Aztec code), `kodKontrolny` |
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
