"""Live train delays: when to poll a trip, how to read the source, and which changes are worth a push.

The source is PLK Open Data (pkp.plk), behind fetch_status(), so a different source only has to return
the same Status. Everything else here is pure: it takes the
trip, its stored state and `now`, and returns the new state plus the pushes to send.
"""
import re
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
DOTS = ((30, "red_circle"), (15, "orange_circle"), (NOTIFY_MIN, "yellow_circle"))  # delay colour, from this many min
PRIO_LOW, PRIO_DEFAULT, PRIO_HIGH = 2, 3, 5  # ntfy: 2 = no sound or vibration
CLEAR_AFTER = timedelta(hours=1)        # dismiss the trip's live notification this long after arrival
BOARD_BEFORE = timedelta(minutes=30)    # boarding notification (platform, track, car, seat) this long before departure
REFRESH = timedelta(minutes=10)         # re-read the planned platform and the disruptions at most this often


def delay_tags(d):
    """The coloured dot ntfy puts before the title of the boarding and live notifications."""
    return next(((tag,) for least, tag in DOTS if d >= least), ())


class SourceError(Exception):
    pass

@dataclass
class Status:
    dep_delay: int = 0                  # minutes, at the boarding station
    arr_delay: int = 0                  # minutes, at the destination
    platform: str | None = None         # at the boarding station
    track: str | None = None
    live: bool = False                  # the source confirmed an actual time somewhere on the run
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

# --- source: PLK Open Data ---

def _at(operating_date, day_offset, hms):
    """A timetable time: the train's operating date + the stop's day offset + 'HH:MM:SS'."""
    h, m, sec = map(int, hms.split(":"))
    return datetime.fromisoformat(operating_date[:10]) + timedelta(days=day_offset or 0, hours=h, minutes=m, seconds=sec)

def plan_from_routes(routes, trip):
    """Find the ticket's train among the planned routes: its PLK ids and planned times (to the second) and
    platform. The number's parity flips where the train changes direction (4123 leaves Warszawa as 4122) and the
    ticket may carry either, so numbers match up to the last bit; the departure time to the minute settles it."""
    dep, no = dt(trip["dep"]), int(trip["train_no"]) // 2
    for r in routes:
        stops = {s["stationId"]: s for s in r.get("stations") or []}
        a, b = stops.get(int(trip["from_pos"])), stops.get(int(trip["to_pos"]))
        if not a or not b or not a.get("departureTime") or not b.get("arrivalTime"):
            continue
        numbers = {r.get("nationalNumber"), a.get("departureTrainNumber"), b.get("arrivalTrainNumber")}
        if no not in {int(n) // 2 for n in numbers if n and n.isdigit()}:
            continue
        for od in r.get("operatingDates") or []:
            planned = _at(od, a.get("departureDay"), a["departureTime"])
            if abs(planned - dep) < timedelta(minutes=2):  # tickets show whole minutes, PLK has seconds
                return {"sid": r["scheduleId"], "oid": r["orderId"], "od": od[:10], "dep": planned.isoformat(),
                        "arr": _at(od, b.get("arrivalDay"), b["arrivalTime"]).isoformat(),
                        "platform": a.get("departurePlatform") or None, "track": a.get("departureTrack") or None}
    raise SourceError(f"{trip['train']} {dep:%Y-%m-%d %H:%M} {trip['from']} → {trip['to']} is not in the PLK timetable")

def disruption_messages(res, plan):
    """Texts of the disruptions that name this train's run. A bare type code ('utr_40') becomes its name."""
    types = res.get("disruptionTypes") or {}
    out = []
    for x in res.get("disruptions") or []:
        if any(r.get("scheduleId") == plan["sid"] and r.get("orderId") == plan["oid"]
               and str(r.get("operatingDate"))[:10] == plan["od"] for r in x.get("affectedRoutes") or []):
            m = (x.get("message") or "").strip()
            out.append(types.get(m, m) if re.fullmatch(r"utr_\d+", m) else m)
    return [m for m in dict.fromkeys(out) if m]

def _minutes(planned, actual):
    return int((dt(actual) - planned).total_seconds() / 60) if actual else 0

def status_from_run(trip, plan, run, messages, now):
    """run: PLK's train run (None: not published yet). Actual times are a forecast until confirmed."""
    s = Status(platform=plan.get("platform"), track=plan.get("track"), messages=list(messages))
    if run is None:
        if now < dt(plan["dep"]):
            return s  # PLK publishes the run on the operating day; until then it runs to plan
        raise SourceError("PLK has no run for this train")
    status = run.get("trainStatus")
    stops = {x.get("stationId"): x for x in run.get("stations") or []}
    a, b = stops.get(int(trip["from_pos"])), stops.get(int(trip["to_pos"]))
    if not a or not b:
        if status in ("X", "Q"):
            s.cancelled = True
            return s
        raise SourceError(f"{trip['from'] if not a else trip['to']} is not on the train's run")
    s.dep_delay = _minutes(dt(plan["dep"]), a.get("actualDeparture"))
    s.arr_delay = _minutes(dt(plan["arr"]), b.get("actualArrival"))
    s.live = any(x.get("isConfirmed") for x in stops.values())
    s.cancelled = status == "X" or bool(a.get("isCancelled") or b.get("isCancelled"))
    if status == "Q" and not s.cancelled:
        s.messages.append("Pociąg częściowo odwołany")
    return s

def fetch_status(trip, src, now, timeout=20):
    """One poll. src: what earlier polls cached (the plan, disruption texts), kept in the trip's state.
    Requests: the run every time; the plan once, then every REFRESH until departure (platform changes);
    disruptions every REFRESH. Returns (Status, raw responses, new src). Raises SourceError."""
    from . import plk
    if not trip.get("from_pos") or not trip.get("to_pos"):
        raise SourceError("no PLK station id for this trip (station list missing?)")
    src, raw = dict(src or {}), {}
    stale = lambda k: not src.get(k) or now - dt(src[k]) >= REFRESH
    day = dt(trip["dep"]).date()
    try:
        if not src.get("plan") or (stale("plan_at") and now < dt(src["plan"]["dep"])):
            raw["routes"] = plk.routes(day, trip["from_pos"], trip["to_pos"], timeout)
            src.update(plan=plan_from_routes(raw["routes"], trip), plan_at=now.isoformat())
        if stale("messages_at"):
            raw["disruptions"] = plk.disruptions(day, (trip["from_pos"], trip["to_pos"]), timeout)
            src.update(messages=disruption_messages(raw["disruptions"], src["plan"]), messages_at=now.isoformat())
        p = src["plan"]
        raw["run"] = run = plk.train_run(p["sid"], p["oid"], p["od"], timeout)
    except SourceError:
        raise
    except Exception as e:  # timeouts, HTTP errors (429 when over the rate limit), missing key
        raise SourceError(f"{type(e).__name__}: {e}") from None
    return status_from_run(trip, p, run, src.get("messages") or [], now), raw, src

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
    title = f"{trip['train']}: {where}"
    d = st.get("dep_delay") or 0
    a, arr = st.get("arr_delay") or 0, dt(trip["arr"])
    body = "\n".join(x for x in (_seats(trip), f"Odjazd {trip['from']} {_hm(dt(trip['dep']))}"
                                 + (f" → {_hm(dep)} (+{d} min)" if d > 0 else ""),
                                 f"Przyjazd {trip['to']} {_hm(arr)}"
                                 + (f" → {_hm(arr + timedelta(minutes=a))}" if a > 0 else "")) if x)
    text = title + "\n" + body
    if text == st.get("board_text"):
        return []
    first = not st.get("board_text")
    st["board_text"] = text
    return [Push(title, body, PRIO_DEFAULT if first else PRIO_LOW,
                 delay_tags(d), board_sequence(trip))]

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
            pushes.append(Push(f"{trip['train']}: brak danych o opóźnieniu",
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
    msgs = s.messages
    st.update(seen=True, live=st.get("live") or s.live, dep_delay=s.dep_delay, arr_delay=s.arr_delay,
              platform=s.platform, track=s.track, messages=msgs, cancelled=s.cancelled)
    boarded = now >= expected_departure(trip, st)
    st["boarded"] = boarded
    tracked = s.arr_delay if boarded else s.dep_delay
    head = trip["train"]  # titles get cut off on the phone; the body names the stations

    if s.cancelled and not st.get("cancel_notified"):
        st["cancel_notified"] = True
        pushes.append(Push(f"{head}: ODWOŁANY", _body(trip, st), PRIO_HIGH))
    done = finished(trip, st, now)
    if not s.cancelled:
        # One live notification per trip (ntfy sequence_id = event id), updated in place. Crossing a threshold
        # updates it with sound; any other change to its text updates it silently.
        last = st.get("notified_delay")
        # The delay leads the title, so it stays visible when the phone cuts the title off.
        if done:
            title = f"+{s.arr_delay} min · {head}: przyjechał" if s.arr_delay > 0 else f"{head}: przyjechał planowo"
        else:
            title = f"+{tracked} min · {head}" if tracked > 0 else f"{head}: planowo"
        tags = delay_tags(tracked)
        text = " ".join(tags + (title, _body(trip, st)))  # a new dot alone also updates it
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
