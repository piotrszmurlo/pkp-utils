"""Minimal Google Calendar + Drive client. Scopes: calendar.app.created (only calendars this app created)
and drive.file (only Drive files this app created; used for the ticket code images attached to events)."""
import json, time, urllib.parse, uuid
from . import store
from .http import request, HttpError

SCOPES = ["https://www.googleapis.com/auth/calendar.app.created", "https://www.googleapis.com/auth/drive.file"]
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://www.googleapis.com/calendar/v3"
DRIVE = "https://www.googleapis.com/drive/v3"
DRIVE_UPLOAD = "https://www.googleapis.com/upload/drive/v3"
DRIVE_FOLDER = ("automation", "pkp-utils")  # created under My Drive; drive.file can't see folders the user made
FOLDER_MIME = "application/vnd.google-apps.folder"
REDIRECT = "http://localhost:8765"
CAL_NAME = "Pociągi"
TZ = "Europe/Warsaw"

def auth_url(client):
    q = {"client_id": client["client_id"], "redirect_uri": REDIRECT, "response_type": "code", "scope": " ".join(SCOPES),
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

    def _req(self, method, path, base=API, **kw):
        return request(method, base + path, headers={"Authorization": f"Bearer {self._token()}", **kw.pop("headers", {})}, **kw)

    def has_drive(self):
        return SCOPES[1] in self.cfg["token"].get("scope", "").split()

    # --- Drive: ticket code images in /automation/pkp-utils, tagged with appProperties.pkpKey ---

    def folder_id(self):
        """The app's Drive folder. Found by its saved id, so the user may move or rename it."""
        fid = self.cfg.get("drive_folder_id")
        if fid:
            try:
                if not self._req("GET", f"/files/{fid}?fields=id,trashed", base=DRIVE).get("trashed"):
                    return fid
            except HttpError as e:
                if e.status != 404:
                    raise
        parent = "root"
        for name in DRIVE_FOLDER:
            q = f"name = '{name}' and mimeType = '{FOLDER_MIME}' and '{parent}' in parents and trashed = false"
            found = self._req("GET", "/files?" + urllib.parse.urlencode({"q": q, "fields": "files(id)"}), base=DRIVE)["files"]
            parent = found[0]["id"] if found else self._req(
                "POST", "/files?fields=id", base=DRIVE, json_body={"name": name, "mimeType": FOLDER_MIME, "parents": [parent]})["id"]
        self.cfg["drive_folder_id"] = parent
        store.save("google.json", self.cfg)
        return parent

    def code_files(self):
        """{pkpKey: file} for every code image this app uploaded."""
        out, page = {}, None
        while True:
            q = {"q": "appProperties has { key='pkpKind' and value='code' } and trashed = false",
                 "fields": "nextPageToken, files(id, webViewLink, parents, appProperties)", "pageSize": 1000,
                 **({"pageToken": page} if page else {})}
            res = self._req("GET", "/files?" + urllib.parse.urlencode(q), base=DRIVE)
            for f in res.get("files", []):
                out[f["appProperties"]["pkpKey"]] = f
            page = res.get("nextPageToken")
            if not page:
                return out

    def upload_code(self, key, name, png, folder):
        meta = {"name": name, "mimeType": "image/png", "parents": [folder], "appProperties": {"pkpKind": "code", "pkpKey": key}}
        b = uuid.uuid4().hex
        body = (f"--{b}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(meta)}\r\n"
                f"--{b}\r\nContent-Type: image/png\r\n\r\n").encode() + png + f"\r\n--{b}--".encode()
        return self._req("POST", "/files?uploadType=multipart&fields=id,webViewLink,appProperties", base=DRIVE_UPLOAD,
                         data=body, headers={"Content-Type": f"multipart/related; boundary={b}"})

    def move_file(self, f, folder):
        q = {"addParents": folder, "removeParents": ",".join(f.get("parents", [])), "fields": "id,webViewLink,parents,appProperties"}
        return self._req("PATCH", f"/files/{f['id']}?" + urllib.parse.urlencode(q), base=DRIVE, json_body={})

    def delete_file(self, file_id):
        try:
            self._req("DELETE", f"/files/{file_id}", base=DRIVE)
        except HttpError as e:
            if e.status not in (404, 410):
                raise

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
            return self._req("PUT", f"{base}/{event['id']}?supportsAttachments=true", json_body={**event, "status": "confirmed"})
        except HttpError as e:
            if e.status != 404:
                raise
        return self._req("POST", base + "?supportsAttachments=true", json_body=event)

    def patch(self, cid, event_id, fields):
        return self._req("PATCH", f"/calendars/{urllib.parse.quote(cid)}/events/{event_id}?supportsAttachments=true",
                         json_body=fields)

    def clear_attachments(self, cid, event_id):
        try:
            self._req("PATCH", f"/calendars/{urllib.parse.quote(cid)}/events/{event_id}?supportsAttachments=true",
                      json_body={"attachments": []})
        except HttpError as e:
            if e.status not in (404, 410):
                raise

    def delete(self, cid, event_id):
        try:
            self._req("DELETE", f"/calendars/{urllib.parse.quote(cid)}/events/{event_id}")
        except HttpError as e:
            if e.status not in (404, 410):
                raise
