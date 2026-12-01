# pkp-utils

Personal tool for one PKP Intercity account. It fetches the user's tickets from ebilet.intercity.pl and syncs them into a dedicated Google Calendar ("Pociągi"). Each train segment becomes one event with the carriage, seat, reservation number and refund deadline, plus a 1 h popup reminder and the ticket's Aztec code attached as an image. It runs on this machine, which stays on most of the time. The user works remotely from the T3 mobile app, so every step has to run headless here. Ask for credentials with `request_secret` (`delivery: "file"`), never in chat.

## Layout and running

- `sync.py` is the entry point. Use `--dry-run` to print events without touching Google, and add `--history` to build them from past tickets for testing. It exits with 3 when the Intercity login is needed and 4 when the Google one is.
- `pkp/intercity.py` is the read-only API client. `pkp/events.py` turns a ticket into events. `pkp/gcal.py` is the Google Calendar client.
- `systemd/pkp-sync.{service,timer}` runs it every 3 hours (00:00, 03:00, …; missed runs catch up after wake). Both are symlinked into `~/.config/systemd/user/` and the timer is enabled. Logs: `journalctl --user -u pkp-sync`.
- Event ids are `pkp` + sha1(transakcjaNr-biletNr-segment). A sync upserts every wanted event and deletes the calendar's future events that are no longer wanted, except ones that already departed. Refunded and cancelled tickets drop out this way.
- Tests: `.venv/bin/python -m unittest discover tests` (stdlib only, no network).

## Delays

- `delays.py` watches each trip's train from 3 h before departure until 10 min after the expected arrival. It polls every 5 min, and every 2 min in the last 30 min before departure. `systemd/pkp-delays.{service,timer}` fires it every 2 min, and it exits right away when nothing is due. Logs: `journalctl --user -u pkp-delays`. `--dry-run --all` polls every trip once and writes nothing.
- Input is `data/trips.json`, written by `sync.py`: each segment with its train number, PLK station ids (`from_pos`/`to_pos`) and its base event. Trips that ended in the last 12 h are kept, since a ticket can move to history mid-trip. `delays.py` never calls the private Intercity API or lists the calendar. A ticket bought between syncs is only watched after the next sync (run `sync.py` by hand).
- Source: PLK Open Data (`https://pdp-api.plk-sa.pl/api/v1`, header `X-API-Key`, key in `data/plk.json`; spec at `/swagger/v1/swagger.json`). Client `pkp/plk.py`, behind `pkp/delays.py:fetch_status`, so another source only has to return the same `Status`.
  - Station ids: Intercity's `pobierzStacje` gives each ticket station code its `kodPOS`, which is the PLK station id. Cached for 7 days in `data/stations.json`.
  - `/schedules` (from → to, the trip's date and the day before) finds the train's `scheduleId`/`orderId`/operating date, planned times to the second and the planned platform/track. The number's parity can differ from the ticket's (ticket 71106, PLK 71107), so numbers match up to the last bit plus the departure minute. Re-read every 10 min until departure; that is how platform changes show up.
  - `/operations/train/{sid}/{oid}/{date}` every poll: `actualDeparture`/`actualArrival` are a forecast until `isConfirmed`; `trainStatus` X cancelled, Q partly. It 404s until PLK publishes the run on the operating day; before departure that counts as on time.
  - `/disruptions` for both stations every 10 min: messages naming our run; a bare `utr_NN` is mapped through `disruptionTypes`.
  - The cached plan and messages live in the trip's state under `src`. About 2 requests per poll; the Basic tier allows 100/h and 1000/day (HTTP 429 beyond, which counts as a failed poll). Raw responses are saved in `data/samples/` for 30 days.
- Pushes go to ntfy.sh, to the random topic in `data/ntfy.json` (`delays.py --setup-ntfy`, `--test-push`). Before departure the delay tracked is the boarding station's, afterwards the destination's.
  - Each trip has one live notification, updated in place: ntfy `sequence_id` = the event id (needs server 2.16+ and Android app 1.22.2+). It appears when the delay first reaches 5 min and updates with sound (priority 3) each time the delay moves by 5 min. Any other change, down to a single minute, updates it silently (priority 2). The delay leads the title ("+12 min · IC 1812", no destination: the body has it), so a cut-off title still shows it. It ends as "+N min · IC 1812: przyjechał" and is cleared (`PUT /<topic>/<seq>/clear`) 1 h after arrival. An on-time trip sends nothing.
  - Boarding notification, its own `sequence_id` (`<event id>-board`): 30 min before the expected departure it shows the platform, track, car and seats, and in the body the departure and destination stations with their times (title "IC 1812: peron I, tor 2"; no notification title names the destination, since the phone cuts titles off). It updates silently when the platform, track or departure time changes, and is cleared as soon as the expected departure passes (or the trip is cancelled or gone). Seats come from `seats` in `data/trips.json`.
  - Emojis (ntfy tags): on the live and boarding notifications a coloured dot before the title for the delay (🟡 5–14 min, 🟠 15–29, 🔴 30+, `delays.DOTS`), and ⚠️ on announcements (`komunikat`) and connections at risk. Everything else has none.
  - Separate alerts, each a new notification: cancellation, platform change, connection under 5 min (high priority, 5), new message, 15 min of failed polls.
- State is `data/delays.json`, keyed by event id. `events.annotate` renders it onto the event ("+12 min · " in the title, expected times and platform atop the description). Both `sync.py` and `delays.py` render through it, so neither overwrites the other's note. The note stays on past events.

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
- Delay alerts added 2026-11-28. The live notification (in-place update, silent update, remote clear) was verified on the phone the same day. Switched the source to PLK Open Data on 2026-11-30 (key granted, Basic tier); checked against a completed run that day. Not yet seen live on our own trip: forecast delays before departure and a disruption message. Check `data/samples/` after the next trip.

## Intercity API

This is the web app's internal API, which is undocumented. It was reverse-engineered from the SPA bundle: `https://ebilet.intercity.pl/static/js/main.*.js` and the runtime config `https://ebilet.intercity.pl/env.js`. When something breaks or you need a new call, download the current bundle and grep it for `metoda:"…"`. Each API call is a JSON POST whose `metoda` field names the operation.

**Read-only rule:** call only the `pobierz*` methods (allowlisted in `pkp/intercity.py`). The same token can also cancel and refund tickets (`anulujBilet`, `zwrocBilet`, …).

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

## Data

`data/` is gitignored and mode 700. It holds tokens and personal ticket data. Commit nothing from it, and print token metadata (expiry, keys), never token values.
