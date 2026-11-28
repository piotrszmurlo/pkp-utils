"""Read-only client for the ebilet.intercity.pl internal API. See AGENTS.md."""
import base64, json, time
from . import store
from .http import request

SSO = "https://sso.intercity.pl/oauth_server"
API = "https://api-gateway.intercity.pl/server/private/endpoint/Sprzedaz"
PUBLIC = "https://api-gateway.intercity.pl/server/public/endpoint"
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
PUBLIC_READ_ONLY = {"pobierzStacje": "Aktualizacja", "pobierzTrasePrzejazdu": "Pociagi"}  # metoda -> endpoint; no login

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

def ticket_ids(history=False, kinds=(1, 4)):
    """listaTyp 0 = active tickets; 2 = refunded ones. biletTyp 1 = single tickets, 4 = other kinds."""
    out, seen = [], set()
    for kind in kinds:
        page = 1
        while True:
            res = call("pobierzIdentyfikatoryBiletow", biletTyp=kind, historia=int(history), wynikowNaStronie=50,
                       listaTyp=0, sortowanie=0, numerStrony=page)
            for i in res.get("identyfikatory") or []:
                key = (i["transakcjaNr"], i["biletNr"])
                if key not in seen:
                    seen.add(key)
                    out.append(i)
            if page >= (res.get("paginacja") or {}).get("wszystkichStron", 0):
                break
            page += 1
    return out

def ticket(ident):
    return call("pobierzBilet", transakcjaNr=ident["transakcjaNr"], biletSeria=ident["biletSeria"],
                biletNr=ident["biletNr"], biletKod=ident.get("biletPodstawowyKod"))

def public_call(metoda, timeout=30, **params):
    """Call a public (no login) read-only method."""
    endpoint = PUBLIC_READ_ONLY[metoda]
    body = {**params, "urzadzenieNr": DEVICE, "metoda": metoda}
    res = request("POST", f"{PUBLIC}/{endpoint}", json_body=body, headers=HEADERS, timeout=timeout)
    if res.get("bledy"):
        raise RuntimeError(f"{metoda}: {res['bledy']}")
    return res

def stations():
    """All stations: kod (the code tickets use), nazwa, kodEVA, kodPOS, coordinates."""
    return public_call("pobierzStacje", ostatniaAktualizacjaData="2000-01-01 00:00:00.000")["stacje"]

def train_route(departure, train_no, from_eva, to_eva, timeout=15):
    """The train's stops between two stations, with platforms and actual times once it runs
    (the web app's "your train on the map"). departure: '2026-11-28T08:53:00'."""
    res = public_call("pobierzTrasePrzejazdu", timeout=timeout, jezyk="PL", dataWyjazdu=departure,
                      numerPociagu=int(train_no), stacjaWyjazdu=int(from_eva), stacjaPrzyjazdu=int(to_eva))
    return res.get("trasePrzejezdu") or {}
