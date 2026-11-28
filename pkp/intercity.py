"""Read-only client for the ebilet.intercity.pl internal API. See AGENTS.md."""
import base64, json, time
from . import store
from .http import request

SSO = "https://sso.intercity.pl/oauth_server"
API = "https://api-gateway.intercity.pl/server/private/endpoint/Sprzedaz"
CLIENT_BASIC = "ZWljXzI6QGRtaW4hU3pjeg=="  # public eic_2 client credential from the web app bundle
DEVICE = "956"
# Akamai hangs requests that don't look like a browser.
HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/155.0.0.0 Safari/537.36",
    "Accept": "application/json",
    "Accept-Language": "pl-PL,pl;q=0.9",
    "Origin": "https://ebilet.intercity.pl",
    "Referer": "https://ebilet.intercity.pl/",
}
READ_ONLY = {"pobierzIdentyfikatoryBiletow", "pobierzBilet", "pobierzBiletPDF"}

class LoginRequired(Exception):
    pass

def _jwt_exp(token):
    p = token.split(".")[1]
    p += "=" * (-len(p) % 4)
    return json.loads(base64.urlsafe_b64decode(p))["exp"]

def access_token(min_valid=600, force_refresh=False):
    """Return a valid access token, refreshing (and rotating) the stored refresh token as needed."""
    if not store.exists("token.json"):
        raise LoginRequired("no data/token.json; run tools/login.py")
    tok = store.load("token.json")
    if not force_refresh and _jwt_exp(tok["access_token"]) - time.time() > min_valid:
        return tok["access_token"]
    if _jwt_exp(tok["refresh_token"]) < time.time():
        raise LoginRequired("refresh token expired; run tools/login.py")
    new = request("POST", f"{SSO}/oauth/token", form={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"]},
                  headers={**HEADERS, "Authorization": f"Basic {CLIENT_BASIC}"})
    new["saved_at"] = int(time.time())
    store.save("token.json", new)
    return new["access_token"]

def call(metoda, **params):
    assert metoda in READ_ONLY, f"{metoda} is not on the read-only allowlist"
    body = {**params, "urzadzenieNr": DEVICE, "metoda": metoda}
    res = request("POST", API, json_body=body, headers={**HEADERS, "Authorization": f"Bearer {access_token()}"})
    if res.get("bledy"):
        raise RuntimeError(f"{metoda}: {res['bledy']}")
    return res

def ticket_ids(history=False, kinds=(1, 2, 4)):
    out = []
    for kind in kinds:
        page = 1
        while True:
            res = call("pobierzIdentyfikatoryBiletow", biletTyp=kind, historia=int(history), wynikowNaStronie=50,
                       listaTyp=2, sortowanie=0, numerStrony=page)
            out += res.get("identyfikatory") or []
            if page >= (res.get("paginacja") or {}).get("wszystkichStron", 0):
                break
            page += 1
    return out

def ticket(ident):
    return call("pobierzBilet", transakcjaNr=ident["transakcjaNr"], biletSeria=ident["biletSeria"],
                biletNr=ident["biletNr"], biletKod=ident.get("biletPodstawowyKod"))
