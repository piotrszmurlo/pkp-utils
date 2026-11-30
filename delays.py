#!/usr/bin/env python3
"""Watch the trains of upcoming tickets for delays; push changes to ntfy and note them on the calendar event.

Run by systemd every 2 min. Exits at once when no train is in its window (3 h before departure until
the expected arrival). Trips come from data/trips.json (written by sync.py), state lives in data/delays.json.

  delays.py                 poll the trips that are due
  delays.py --dry-run       poll, print state and pushes; write nothing, send nothing
  delays.py --dry-run --all poll every trip in trips.json regardless of its window (one request each)
  delays.py --setup-ntfy    create the ntfy topic (once) and print how to subscribe
  delays.py --test-push     send a test notification
"""
import argparse, copy, sys, time, traceback
from pkp import store, ntfy, events as ev, delays as d

SAMPLES = "samples"  # raw responses, kept to check what the source returns while a train runs

def save_sample(trip, raw, now):
    path = store.DATA / SAMPLES
    path.mkdir(mode=0o700, exist_ok=True)
    store.save(f"{SAMPLES}/{now:%Y%m%d-%H%M}-{trip['train_no']}.json", raw)
    for f in path.iterdir():
        if f.stat().st_mtime < time.time() - 30 * 86400:
            f.unlink()

def render(trip, st):
    return ev.seal(ev.annotate(copy.deepcopy(trip["event"]), st))

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--setup-ntfy", action="store_true")
    ap.add_argument("--test-push", action="store_true")
    a = ap.parse_args()

    if a.setup_ntfy:
        cfg = ntfy.config(create=True)
        print(f"Subscribe in the ntfy app to server {cfg['server']}, topic: {cfg['topic']}")
        return 0
    if a.test_push:
        ntfy.send("pkp-utils: test", "Powiadomienia o opóźnieniach działają.")
        print("sent")
        return 0

    trips = store.load_or("trips.json", {"trips": []})["trips"]
    state = store.load_or("delays.json", {})
    now = d.now_local()
    live_ids = {t["id"] for t in trips}
    by_id = {t["id"]: t for t in trips}
    cleared = False
    for eid, st in state.items():
        if a.dry_run:
            break
        try:
            if d.to_clear(st, now):  # each finished trip's live notification, an hour after arrival
                ntfy.clear(eid)
                st["cleared"] = cleared = True
            if d.board_to_clear(by_id.get(eid), st, now):  # the boarding notification, once the train has left
                ntfy.clear(eid + "-board")
                st["board_cleared"] = cleared = True
        except Exception as e:
            print(f"clearing notification failed: {e}", file=sys.stderr)
    due = [t for t in trips if (a.all and not d.finished(t, state.get(t["id"], {}), now))
           or d.due(t, state.get(t["id"], {}), now)]
    if not due:
        if not a.dry_run and (cleared or state.keys() - live_ids):
            store.save("delays.json", {k: v for k, v in state.items() if k in live_ids})
        return 0

    cal = cid = None
    failed = False
    for n, trip in enumerate(due):
        if n:
            time.sleep(1)
        old = state.get(trip["id"], {})
        src = old.get("src")
        try:
            result, raw, src = d.fetch_status(trip, src, now)
            if not a.dry_run:
                save_sample(trip, raw, now)
        except d.SourceError as e:
            result = e
        nxt = d.next_segment(trip, trips)
        st, pushes = d.update(trip, old, result, now, nxt, state.get(nxt["id"]) if nxt else None)
        if src:
            st["src"] = src  # the PLK plan and disruption texts, reused by the next polls
        print(f"{trip['dep']} {trip['train']} {trip['from']} → {trip['to']}: "
              + (f"error: {result}" if isinstance(result, d.SourceError)
                 else f"dep +{st['dep_delay']} arr +{st['arr_delay']} peron {st.get('platform')}/{st.get('track')} "
                      f"live={st['live']}" + (" CANCELLED" if st.get("cancelled") else "")))
        for p in pushes:
            if p.clear:
                print(f"  clear {p.sequence}")
                continue
            print(f"  push [{p.priority}{' live' if p.sequence else ''}] {p.title}\n    " + p.message.replace("\n", "\n    "))
        if a.dry_run:
            print("  event: " + render(trip, st)["summary"])
            continue
        try:
            for p in pushes:
                if p.clear:
                    ntfy.clear(p.sequence)
                    continue
                ntfy.send(p.title, p.message, p.priority, p.tags, sequence=p.sequence)
        except Exception as e:  # keep the old state, so the next run (2 min) polls and pushes again
            failed = True
            print(f"  push failed: {e}", file=sys.stderr)
            continue
        before, after = render(trip, old), render(trip, st)
        if (before["summary"], before["description"]) != (after["summary"], after["description"]):
            try:
                if cal is None:
                    from pkp.gcal import Calendar
                    cal = Calendar()
                    cid = cal.calendar_id()
                cal.patch(cid, trip["id"], {k: after[k] for k in ("summary", "description", "extendedProperties")})
            except Exception as e:  # a push is what matters; the sync fixes the event up later
                failed = True
                print(f"  calendar update failed: {e}", file=sys.stderr)
        state[trip["id"]] = st
    if not a.dry_run:
        store.save("delays.json", {k: v for k, v in state.items() if k in live_ids})
    return 1 if failed else 0

if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
