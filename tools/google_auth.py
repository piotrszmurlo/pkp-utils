#!/usr/bin/env python3
"""One-time Google Calendar + Drive authorization (works from a phone).

  google_auth.py url CLIENT_ID_FILE CLIENT_SECRET_FILE   save the OAuth client, print the consent URL
  google_auth.py code REDIRECT_URL_FILE                  exchange the code from the redirect URL

After approving, the browser lands on http://localhost:8765/?code=... which fails to load on a phone;
copy that whole URL — it is what `code` needs.
"""
import sys, urllib.parse
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from pkp import gcal, store

def read(p):
    return Path(p).read_text().strip()

cmd = sys.argv[1]
if cmd == "url":
    cfg = store.load("google.json") if store.exists("google.json") else {}
    cfg.update(client_id=read(sys.argv[2]), client_secret=read(sys.argv[3]))
    store.save("google.json", cfg)
    print(gcal.auth_url(cfg))
elif cmd == "code":
    raw = read(sys.argv[2])
    q = urllib.parse.parse_qs(urllib.parse.urlparse(raw).query)
    code = q["code"][0] if "code" in q else raw
    cfg = store.load("google.json")
    cfg["token"] = gcal.exchange_code(cfg, code)
    store.save("google.json", cfg)
    granted = cfg["token"].get("scope", "")
    print("ok, scope:", granted)
else:
    sys.exit(__doc__)
