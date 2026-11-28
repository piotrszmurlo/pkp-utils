"""Push notifications through ntfy (https://ntfy.sh). The topic is a long random name kept in data/ntfy.json:
anyone who knows it can read and post, so it never goes into the repo."""
import secrets
from . import store
from .http import request

SERVER = "https://ntfy.sh"

def config(create=False):
    cfg = store.load_or("ntfy.json", None)
    if cfg is None and create:
        cfg = {"server": SERVER, "topic": "pkp-" + secrets.token_urlsafe(18).replace("_", "x").replace("-", "x")}
        store.save("ntfy.json", cfg)
    return cfg

def send(title, message, priority=3, tags=(), click=None, sequence=None):
    """`sequence`: messages with the same sequence id replace each other's notification on the phone."""
    cfg = config()
    if not cfg:
        raise RuntimeError("no data/ntfy.json; run delays.py --setup-ntfy")
    # JSON publishing to the server root keeps the UTF-8 title intact (HTTP headers would be latin-1).
    body = {"topic": cfg["topic"], "title": title, "message": message, "priority": priority, "tags": list(tags)}
    if click:
        body["click"] = click
    if sequence:
        body["sequence_id"] = sequence
    request("POST", cfg["server"], json_body=body, timeout=15)

def clear(sequence):
    """Dismiss the notification with this sequence id from the phone's drawer."""
    cfg = config()
    request("PUT", f"{cfg['server']}/{cfg['topic']}/{sequence}/clear", timeout=15)
