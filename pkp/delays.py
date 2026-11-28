"""Live train delays: when to poll a trip, how to read the source, and which changes are worth a push.

The source is Intercity's public route call (intercity.train_route), behind fetch_status(), so a different
source (e.g. PLK Open Data) only has to return the same Status. Everything else here is pure: it takes the
trip, its stored state and `now`, and returns the new state plus the pushes to send.
"""
from dataclasses import dataclass, field
from datetime import datetime, timedelta

WATCH_BEFORE = timedelta(hours=3)       # start watching this long before departure
WATCH_AFTER = timedelta(minutes=10)     # ...and stop this long after the expected arrival
POLL = timedelta(minutes=5)
POLL_FAST = timedelta(minutes=2)        # in the last FAST_BEFORE before departure
FAST_BEFORE = timedelta(minutes=30)
SLACK = timedelta(seconds=40)           # the timer fires every 2 min; don't skip a poll by a few seconds
NOTIFY_MIN = 5                          # first push at +5 min, then whenever it moves by 5 min
CONNECTION_MIN = 5                      # warn when the change to the next train gets shorter than this
FAIL_ALERT_AFTER = timedelta(minutes=15)
SKULL_OVER = 15                         # 💀 on the boarding and live notifications when the delay is over this

PRIO_LOW, PRIO_DEFAULT, PRIO_HIGH = 2, 3, 5  # ntfy: 2 = no sound or vibration
CLEAR_AFTER = timedelta(hours=1)        # dismiss the trip's live notification this long after arrival
BOARD_BEFORE = timedelta(minutes=30)    # boarding notification (platform, track, car, seat) this long before departure

class SourceError(Exception):
    pass

@dataclass
class Status:
    dep_delay: int = 0                  # minutes, at the boarding station
    arr_delay: int = 0                  # minutes, at the destination
    platform: str | None = None         # at the boarding station
    track: str | None = None
    live: bool = False                  # the source gave any actual time on our stretch
    cancelled: bool = False
    messages: list[str] = field(default_factory=list)

@dataclass
class Push:
    title: str
    message: str
    priority: int = PRIO_DEFAULT
    tags: tuple = ()
    sequence: str | None = None         # ntfy sequence_id: replaces the earlier notification with the same id
    clear: bool = False                 # dismiss the notification `sequence` instead of sending one

def dt(iso):
    return datetime.fromisoformat(iso[:19])

def now_local():
    from zoneinfo import ZoneInfo
    return datetime.now(ZoneInfo("Europe/Warsaw")).replace(tzinfo=None, microsecond=0)

# --- source: Intercity pobierzTrasePrzejazdu ---

_MONTHS = {m: i for i, m in enumerate("Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), 1)}

def parse_java_date(s):
    """'Sat Nov 28 08:59:00 CET 2026' (local Polish time) -> datetime; '' -> None."""
    if not s:
        return None
    _, mon, day, hms, _tz, year = s.split()
    h, m, sec = map(int, hms.split(":"))
    return datetime(int(year), _MONTHS[mon], int(day), h, m, sec)

def _minutes(planned, actual):
    return round((actual - planned).total_seconds() / 60) if planned and actual else 0

def _messages(stop):
    out = []
    for k in stop.get("komunikaty") or []:
        text = k.get("opis") or k.get("tresc") or k.get("komunikat") if isinstance(k, dict) else k
        text = str(text if text else k).strip()
        out.append(text.splitlines()[0] if text else text)  # Polish first, then EN/UA translations
    return out

def status_from_route(route, trip):
    stops = route.get("trasaPrzejazdu") or []
    if not stops:
        raise SourceError("empty route")
    by_eva = {int(s.get("stacja") or 0): s for s in stops}
    a, b = by_eva.get(int(trip["from_eva"])), by_eva.get(int(trip["to_eva"]))
    if not a or not b:
        raise SourceError(f"{trip['from'] if not a else trip['to']} is not on the returned route")
    dep_plan, dep_act = parse_java_date(a.get("dataWyjazdu")), parse_java_date(a.get("dataWyjazduRzeczywista"))
    arr_plan, arr_act = parse_java_date(b.get("dataPrzyjazdu")), parse_java_date(b.get("dataPrzyjazduRzeczywista"))
    msgs = list(dict.fromkeys(_messages(a) + _messages(b)))
    return Status(dep_delay=_minutes(dep_plan, dep_act), arr_delay=_minutes(arr_plan, arr_act),
                  platform=a.get("peron") or None, track=a.get("tor") or None,
                  live=any(s.get("dataWyjazduRzeczywista") or s.get("dataPrzyjazduRzeczywista") for s in stops),
                  cancelled=any("odwoł" in m.lower() for m in msgs), messages=msgs)

def fetch_status(trip, timeout=15):
    """Returns (Status, raw response). Raises SourceError for anything that isn't a usable answer."""
    from . import intercity
    if not trip.get("from_eva") or not trip.get("to_eva"):
        raise SourceError("no EVA station code for this trip (station list missing?)")
    try:
        route = intercity.train_route(trip["dep"], trip["train_no"], trip["from_eva"], trip["to_eva"], timeout=timeout)
    except SourceError:
        raise
    except Exception as e:  # timeouts (Akamai hangs), HTTP errors, API errors
        raise SourceError(f"{type(e).__name__}: {e}") from None
    return status_from_route(route, trip), route

# --- scheduling ---

def expected_arrival(trip, st):
    return dt(trip["arr"]) + timedelta(minutes=max(st.get("arr_delay") or 0, 0))

def expected_departure(trip, st):
    return dt(trip["dep"]) + timedelta(minutes=max(st.get("dep_delay") or 0, 0))

def watching(trip, st, now):
    return not st.get("done") and dt(trip["dep"]) - WATCH_BEFORE <= now

def finished(trip, st, now):
    return now > expected_arrival(trip, st) + WATCH_AFTER

def due(trip, st, now):
    if not watching(trip, st, now):
        return False
    if finished(trip, st, now) and not st.get("last_poll"):
        return False  # over before we started watching it (one last poll marks a watched trip done)
    last = st.get("last_poll")
    if not last:
        return True
    dep = expected_departure(trip, st)
    if not st.get("board_text") and not st.get("cancelled") and dep - BOARD_BEFORE <= now < dep:
        return True  # the boarding notification is due
    fast = dt(trip["dep"]) - FAST_BEFORE <= now <= expected_departure(trip, st)
    return now - dt(last) >= (POLL_FAST if fast else POLL) - SLACK

# --- deciding what to tell ---

def _hm(t):
    return t.strftime("%H:%M")

def _body(trip, st):
    dep, arr = dt(trip["dep"]), dt(trip["arr"])
    d, a = st.get("dep_delay") or 0, st.get("arr_delay") or 0
    where = ", ".join(x for x in (st.get("platform") and f"peron {st['platform']}",
                                  st.get("track") and f"tor {st['track']}") if x)
    lines = [f"Odjazd {trip['from']} {_hm(dep)}" + (f" → {_hm(dep + timedelta(minutes=d))}" if d else "")
             + (f", {where}" if where else ""),
             f"Przyjazd {trip['to']} {_hm(arr)}" + (f" → {_hm(arr + timedelta(minutes=a))}" if a else "")]
    return "\n".join(lines + st.get("messages", []))

def board_sequence(trip):
    return trip["id"] + "-board"

def _seats(trip):
    by_car = {}
    for s in trip.get("seats") or []:
        by_car.setdefault(s["car"], []).append(s["seat"])
    key = lambda n: (0, int(n)) if n.isdigit() else (1, n)
    return "\n".join(f"Wagon {c}, " + (f"miejsce {n[0]}" if len(n) == 1 else f"miejsca {', '.join(sorted(n, key=key))}")
                     for c, n in by_car.items())

def _boarding(trip, st, now):
    """The boarding notification: from BOARD_BEFORE before the expected departure until the train leaves,
    updated silently when the platform, track or departure time changes. Cleared on departure (see board_to_clear)."""
    dep = expected_departure(trip, st)
    if st.get("cancelled") or st.get("board_cleared") or not dep - BOARD_BEFORE <= now < dep:
        return []
    where = ", ".join(x for x in (st.get("platform") and f"peron {st['platform']}",
                                  st.get("track") and f"tor {st['track']}") if x) or "peron jeszcze nieznany"
    title = f"{trip['train']} → {trip['to']}: {where}"
    d = st.get("dep_delay") or 0
    body = "\n".join(x for x in (_seats(trip), f"Odjazd {trip['from']} {_hm(dt(trip['dep']))}"
                                 + (f" → {_hm(dep)} (+{d} min)" if d > 0 else "")) if x)
    text = title + "\n" + body
    if text == st.get("board_text"):
        return []
    first = not st.get("board_text")
    st["board_text"] = text
    return [Push(title, body, PRIO_DEFAULT if first else PRIO_LOW,
                 ("skull",) if d > SKULL_OVER else (), board_sequence(trip))]

def board_to_clear(trip, st, now):
    """The boarding notification is on the phone and the train has left (or is gone: cancelled, refunded)."""
    return bool(st.get("board_text") and not st.get("board_cleared")
                and (trip is None or st.get("cancelled") or now >= expected_departure(trip, st)))

def update(trip, st, result, now, next_trip=None, next_st=None):
    """Apply one poll result (a Status, or a SourceError) to the trip's state.
    Returns (new_state, [Push]). `next_trip`/`next_st`: the next segment of the same ticket, if any."""
    st = dict(st or {})
    pushes = []
    st["last_poll"] = now.isoformat()
    if isinstance(result, SourceError):
        st["error"] = str(result)
        st.setdefault("fail_since", now.isoformat())
        if not st.get("fail_notified") and now - dt(st["fail_since"]) >= FAIL_ALERT_AFTER:
            st["fail_notified"] = True
            pushes.append(Push(f"{trip['train']} → {trip['to']}: brak danych o opóźnieniu",
                               f"Nie udało się pobrać danych od {_hm(dt(st['fail_since']))}: {result}"))
        pushes += _boarding(trip, st, now)
        if finished(trip, st, now):
            st["done"] = True
        return st, pushes
    for k in ("error", "fail_since", "fail_notified"):
        st.pop(k, None)
    s = result
    first_seen = not st.get("seen")
    old_platform = (st.get("platform"), st.get("track"))
    old_messages = set(st.get("messages") or [])
    if first_seen:  # standing timetable notes ("Postój dla wysiadających…") are there from the start
        st["baseline_messages"] = s.messages
    msgs = [m for m in s.messages if m not in st.get("baseline_messages", [])]
    st.update(seen=True, live=st.get("live") or s.live, dep_delay=s.dep_delay, arr_delay=s.arr_delay,
              platform=s.platform, track=s.track, messages=msgs, cancelled=s.cancelled)
    boarded = now >= expected_departure(trip, st)
    st["boarded"] = boarded
    tracked = s.arr_delay if boarded else s.dep_delay
    head = f"{trip['train']} → {trip['to']}"

    if s.cancelled and not st.get("cancel_notified"):
        st["cancel_notified"] = True
        pushes.append(Push(f"{head}: ODWOŁANY", _body(trip, st), PRIO_HIGH))
    done = finished(trip, st, now)
    if not s.cancelled:
        # One live notification per trip (ntfy sequence_id = event id), updated in place. Crossing a threshold
        # updates it with sound; any other change to its text updates it silently.
        last = st.get("notified_delay")
        if done:
            title = f"{head}: przyjechał" + (f" +{s.arr_delay} min" if s.arr_delay > 0 else " planowo")
        else:
            title = f"{head}: +{tracked} min" if tracked > 0 else f"{head}: planowo"
        text = title + "\n" + _body(trip, st)
        tags = ("skull",) if tracked > SKULL_OVER else ()
        if not done and ((last is None and tracked >= NOTIFY_MIN) or (last is not None and abs(tracked - last) >= NOTIFY_MIN)):
            st.update(notified_delay=tracked, live_text=text)
            pushes.append(Push(title, _body(trip, st), PRIO_DEFAULT, tags, trip["id"]))
        elif st.get("live_text") and text != st["live_text"]:
            st["live_text"] = text
            pushes.append(Push(title, _body(trip, st), PRIO_LOW, tags, trip["id"]))
    if not s.cancelled and not first_seen and not boarded and (s.platform, s.track) != old_platform and (s.platform or s.track):
        pushes.append(Push(f"{head}: zmiana peronu", _body(trip, st), PRIO_HIGH))
    new_msgs = [m for m in msgs if m not in old_messages]
    if new_msgs and not s.cancelled:
        pushes.append(Push(f"{head}: komunikat", "\n".join(new_msgs) + "\n\n" + _body(trip, st), tags=("warning",)))

    if next_trip:
        slack = expected_departure(next_trip, next_st or {}) - expected_arrival(trip, st)
        at_risk = slack < timedelta(minutes=CONNECTION_MIN)
        if at_risk and not st.get("connection_notified"):
            st["connection_notified"] = True
            mins = int(slack.total_seconds() // 60)
            pushes.append(Push(f"{head}: przesiadka zagrożona",
                               f"Na przesiadkę do {next_trip['train']} ({_hm(dt(next_trip['dep']))}) zostaje {mins} min.\n\n"
                               + _body(trip, st), PRIO_HIGH, ("warning",)))
        elif not at_risk:
            st.pop("connection_notified", None)

    pushes += _boarding(trip, st, now)
    if board_to_clear(trip, st, now):
        st["board_cleared"] = True
        pushes.append(Push("", "", sequence=board_sequence(trip), clear=True))
    if done:
        st.update(done=True, arrived=True, finished_at=now.isoformat())
    return st, pushes

def to_clear(st, now):
    """The trip's live notification is due to be dismissed from the phone."""
    return bool(st.get("live_text") and st.get("finished_at") and not st.get("cleared")
                and now - dt(st["finished_at"]) >= CLEAR_AFTER)

def next_segment(trip, trips):
    return next((t for t in trips if t["ticket"] == trip["ticket"] and t["seg"] == trip["seg"] + 1), None)
