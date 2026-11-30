#!/usr/bin/env python3
"""Sync upcoming Intercity tickets into the 'Pociągi' Google Calendar.

  sync.py            sync
  sync.py --dry-run  print the events that would be written (no Google access needed)
  sync.py --dry-run --history   same, using past tickets (handy for testing)
"""
import argparse, base64, copy, sys, time
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from pkp import intercity, png, store, events as ev

STATIONS_MAX_AGE = 7 * 86400

def wanted_events(history):
    out = {}
    for ident in intercity.ticket_ids(history=history):
        if not ev.active(ident):
            continue
        for e, code, trip in ev.build(ident, intercity.ticket(ident)):
            out[e["id"]] = (e, code, trip)
    return out

def plk_ids():
    """Ticket station code -> PLK station id (Intercity's kodPOS, what PLK Open Data takes), cached in
    data/stations.json."""
    cached = store.load_or("stations.json", None)
    if not cached or "pos" not in cached or time.time() - cached["saved_at"] > STATIONS_MAX_AGE:
        try:
            cached = {"saved_at": time.time(),
                      "pos": {str(s["kod"]): s["kodPOS"] for s in intercity.stations() if s.get("kodPOS")}}
            store.save("stations.json", cached)
        except Exception as e:  # delays.py reports trips it can't watch; the sync itself doesn't need this
            print(f"warning: station list: {e}", file=sys.stderr)
            if not cached or "pos" not in cached:
                return {}
    return cached["pos"]

def write_trips(want):
    """data/trips.json: what delays.py watches. Each trip carries its base event (before the delay note), so
    delays.py can render the same event the sync would. Trips that ended in the last 12 h are kept, since
    Intercity may move a ticket to history while its train is still running."""
    pos = plk_ids()
    now = datetime.now(ZoneInfo(ev.TZ)).replace(tzinfo=None)
    keep_after = (now - timedelta(hours=12)).isoformat()
    trips = {t["id"]: t for t in store.load_or("trips.json", {"trips": []})["trips"]
             if t["arr"] >= keep_after and t["id"] not in want}
    for e, _, trip in want.values():
        trips[e["id"]] = {**trip, "from_pos": pos.get(str(trip["from_code"])), "to_pos": pos.get(str(trip["to_code"])),
                          "event": e}
    store.save("trips.json", {"trips": sorted(trips.values(), key=lambda t: t["dep"])})

def attach_codes(cal, cid, want):
    """Keep one Drive image of the ticket's 2D code per upcoming event, attached to it.
    Codes of finished trips and of tickets no longer wanted are deleted and detached."""
    folder = cal.folder_id()
    now = datetime.now(ZoneInfo(ev.TZ)).replace(tzinfo=None).isoformat()
    files = cal.code_files()
    keep = set()
    for e, code, _ in want.values():
        key = e["extendedProperties"]["private"]["pkpKey"]
        if not code or e["end"]["dateTime"] < now:
            continue
        keep.add(key)
        f = files.get(key)
        if not f:
            name = f"Bilet {e['start']['dateTime'][:10]} {e['summary']}.png"
            f = cal.upload_code(key, name, png.upscale(base64.b64decode(code)), folder)
        elif folder not in f.get("parents", []):
            f = cal.move_file(f, folder)
        e["attachments"] = [{"fileUrl": f["webViewLink"], "title": "Kod biletu", "mimeType": "image/png"}]
        ev.seal(e)
    removed = 0
    for key, f in files.items():
        if key not in keep:
            cal.delete_file(f["id"])
            if ev.event_id(key) not in want:  # wanted events get their attachment dropped by the upsert
                cal.clear_attachments(cid, ev.event_id(key))
            removed += 1
    return removed

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--history", action="store_true")
    a = ap.parse_args()
    try:
        want = wanted_events(a.history)
    except intercity.LoginRequired as e:
        print(f"LOGIN REQUIRED: {e}", file=sys.stderr)
        return 3
    if a.dry_run:
        for e, _, _ in want.values():
            print(f"{e['start']['dateTime']}  {e['summary']}\n    " + e["description"].replace("\n", "\n    ") + "\n")
        print(f"{len(want)} event(s)")
        return 0
    from pkp.gcal import Calendar, GoogleLoginRequired
    try:
        cal = Calendar()
        cid = cal.calendar_id()
    except GoogleLoginRequired as e:
        print(f"GOOGLE LOGIN REQUIRED: {e}", file=sys.stderr)
        return 4
    codes_removed = attach_codes(cal, cid, want) if cal.has_drive() else 0
    write_trips(want)
    delays = store.load_or("delays.json", {})
    existing = {e["id"]: e for e in cal.future_events(cid)}
    created = updated = deleted = 0
    now = datetime.now(ZoneInfo(ev.TZ)).replace(tzinfo=None).isoformat()
    for eid, (base, _, _) in want.items():
        e = ev.seal(ev.annotate(copy.deepcopy(base), delays.get(eid)))
        old = existing.get(eid)
        if old and old.get("extendedProperties", {}).get("private", {}).get("pkpHash") == e["extendedProperties"]["private"]["pkpHash"]:
            continue
        cal.upsert(cid, e)
        created += old is None
        updated += old is not None
    for eid in existing.keys() - want.keys():
        if existing[eid].get("start", {}).get("dateTime", "")[:19] < now:
            continue  # already departed: can't be refunded any more, the ticket just moved to history
        cal.delete(cid, eid)  # refunded, cancelled or otherwise gone
        deleted += 1
    print(f"sync ok: {len(want)} upcoming, {created} created, {updated} updated, {deleted} deleted, "
          f"{codes_removed} old code(s) removed from Drive")
    return 0

if __name__ == "__main__":
    sys.exit(main())
