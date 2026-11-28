"""Minimal Google Calendar client. Uses the calendar.app.created scope: it can only see and edit
calendars this app created, so the script never touches the rest of the user's calendar."""
import time, urllib.parse
from . import store
from .http import request, HttpError

SCOPE = "https://www.googleapis.com/auth/calendar.app.created"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/calendar/v3"
REDIRECT = "http://localhost:8765"
CAL_NAME = "Pociągi"
TZ = "Europe/Warsaw"

def auth_url(client):
    q = {"client_id": client["client_id"], "redirect_uri": REDIRECT, "response_type": "code", "scope": SCOPE,
         "access_type": "offline", "prompt": "consent"}
    return "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode(q)

def exchange_code(client, code):
    tok = request("POST", TOKEN_URL, form={"code": code, "client_id": client["client_id"],
                  "client_secret": client["client_secret"], "redirect_uri": REDIRECT, "grant_type": "authorization_code"})
    if "refresh_token" not in tok:
        raise RuntimeError("Google returned no refresh_token")
    tok["expires_at"] = time.time() + tok["expires_in"]
    return tok

class GoogleLoginRequired(Exception):
    pass

class Calendar:
    def __init__(self):
        self.cfg = store.load("google.json")  # {client_id, client_secret, token:{...}, calendar_id?}

    def _token(self):
        t = self.cfg["token"]
        if t.get("expires_at", 0) - time.time() < 120:
            try:
                new = request("POST", TOKEN_URL, form={"grant_type": "refresh_token", "refresh_token": t["refresh_token"],
                              "client_id": self.cfg["client_id"], "client_secret": self.cfg["client_secret"]})
            except HttpError as e:
                # In "Testing" publishing status Google revokes refresh tokens after 7 days.
                if e.status in (400, 401) and "invalid_grant" in e.body:
                    raise GoogleLoginRequired("Google refresh token expired or revoked; re-run tools/google_auth.py") from None
                raise
            t.update(access_token=new["access_token"], expires_at=time.time() + new["expires_in"])
            store.save("google.json", self.cfg)
        return t["access_token"]

    def _req(self, method, path, **kw):
        return request(method, API + path, headers={"Authorization": f"Bearer {self._token()}"}, **kw)

    def calendar_id(self):
        cid = self.cfg.get("calendar_id")
        if cid:
            try:
                self._req("GET", f"/calendars/{urllib.parse.quote(cid)}")
                return cid
            except HttpError as e:
                if e.status != 404:
                    raise
        cal = self._req("POST", "/calendars", json_body={"summary": CAL_NAME, "timeZone": TZ})
        self.cfg["calendar_id"] = cal["id"]
        store.save("google.json", self.cfg)
        return cal["id"]

    def future_events(self, cid):
        out, page = [], None
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 6 * 3600))
        while True:
            q = {"timeMin": now, "singleEvents": "true", "maxResults": 250, **({"pageToken": page} if page else {})}
            res = self._req("GET", f"/calendars/{urllib.parse.quote(cid)}/events?" + urllib.parse.urlencode(q))
            out += res.get("items", [])
            page = res.get("nextPageToken")
            if not page:
                return out

    def upsert(self, cid, event):
        base = f"/calendars/{urllib.parse.quote(cid)}/events"
        try:
            # PUT also revives a previously deleted (status=cancelled) event with the same id.
            return self._req("PUT", f"{base}/{event['id']}", json_body={**event, "status": "confirmed"})
        except HttpError as e:
            if e.status != 404:
                raise
        return self._req("POST", base, json_body=event)

    def delete(self, cid, event_id):
        try:
            self._req("DELETE", f"/calendars/{urllib.parse.quote(cid)}/events/{event_id}")
        except HttpError as e:
            if e.status not in (404, 410):
                raise
