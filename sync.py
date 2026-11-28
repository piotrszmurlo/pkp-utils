#!/usr/bin/env python3
"""Sync upcoming Intercity tickets into the 'Pociągi' Google Calendar.

  sync.py            sync
  sync.py --dry-run  print the events that would be written (no Google access needed)
  sync.py --dry-run --history   same, using past tickets (handy for testing)
"""
import argparse, sys
from pkp import intercity, events as ev

def wanted_events(history):
    out = {}
    for ident in intercity.ticket_ids(history=history):
        if not ev.active(ident):
            continue
        for e in ev.build(ident, intercity.ticket(ident)):
            out[e["id"]] = e
    return out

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
        for e in want.values():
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
    existing = {e["id"]: e for e in cal.future_events(cid)}
    created = updated = deleted = 0
    for eid, e in want.items():
        old = existing.get(eid)
        if old and old.get("extendedProperties", {}).get("private", {}).get("pkpHash") == e["extendedProperties"]["private"]["pkpHash"]:
            continue
        cal.upsert(cid, e)
        created += old is None
        updated += old is not None
    for eid in existing.keys() - want.keys():
        cal.delete(cid, eid)  # refunded, cancelled or otherwise gone
        deleted += 1
    print(f"sync ok: {len(want)} upcoming, {created} created, {updated} updated, {deleted} deleted")
    return 0

if __name__ == "__main__":
    sys.exit(main())
