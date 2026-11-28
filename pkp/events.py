"""Turn an Intercity ticket into Google Calendar events (one per train segment)."""
import hashlib, json
from .gcal import TZ

REMINDER_MIN = 60
MY_TICKETS = "https://ebilet.intercity.pl/profil/mojebilety"

def _iso(s):  # '2025-09-21 18:50:00' -> '2025-09-21T18:50:00'
    return s.strip().replace(" ", "T")[:19]

def _at(lst, i):
    return lst[i] if lst and i < len(lst) else None

# Common route: short station codes and a compact summary ("WWA -> BBA W13 60/64").
SHORT = {"Warszawa Centr": "WWA", "Białystok Ziel": "BBA"}

def _short(name):
    return next((v for k, v in SHORT.items() if name.startswith(k)), None)

def _num(n):
    return (0, int(n)) if n.isdigit() else (1, n)

def active(ident):
    return not ident.get("zwrocony") and not ident.get("anulowany") and ident.get("oplacony", 1)

def build(ident, detail):
    """Return [(event, code, trip)]: code is the ticket's base64 2D-code PNG (kod2D) or None,
    trip is what delays.py needs to watch the segment's train."""
    events = []
    for b in detail.get("bilety") or []:
        for i, seg in enumerate(b.get("odcinki") or []):
            frm = _at(ident.get("stacjaOd"), i) or str(seg.get("stacjaOdKod"))
            to = _at(ident.get("stacjaDo"), i) or str(seg.get("stacjaDoKod"))
            train = f"{seg.get('pociagKategoriaNazwa', '')} {seg.get('pociagNr', '')}".strip()
            seats = seg.get("miejsca") or []
            by_car = {}
            for m in seats:
                by_car.setdefault(m.get("wagonNr"), []).append(str(m.get("miejsceNr")))
            seat_short = "; ".join(f"wag. {c} m. {', '.join(n)}" for c, n in by_car.items())
            lines = [f"🚆 {train} {seg.get('pociagNazwa') or ''}".rstrip(),
                     f"{frm} {seg['wyjazdData'][11:16]} → {to} {seg['przyjazdData'][11:16]}",
                     f"Klasa {seg.get('klasa')}"]
            for m in seats:
                extra = ", ".join(x for x in (m.get("usytowanieNazwa"), m.get("miejsceTypNazwa")) if x)
                lines.append(f"Wagon {m.get('wagonNr')}, miejsce {m.get('miejsceNr')}" + (f" ({extra})" if extra else ""))
            if seg.get("nrReferencyjnyRezerwacji"):
                lines.append(f"Nr rezerwacji: {seg['nrReferencyjnyRezerwacji']}")
            lines.append("")
            if b.get("ofertaNazwa"):
                lines.append(f"Oferta: {b['ofertaNazwa'].strip()}")
            if b.get("cenaBilet") is not None:
                lines.append(f"Cena: {b['cenaBilet'] / 100:.2f} zł")
            if b.get("czyMozliwyZwrot") and b.get("mozliwyZwrotDoData"):
                lines.append(f"Zwrot możliwy do: {b['mozliwyZwrotDoData']}")
            if b.get("czyMozliwaWymiana") and b.get("mozliwaWymianaDoData"):
                lines.append(f"Wymiana możliwa do: {b['mozliwaWymianaDoData']}")
            lines.append(f"Bilet {b.get('biletSeria', '')} {b.get('biletNr', '')}".rstrip())
            lines.append(MY_TICKETS)
            key = f"{b.get('transakcjaNr')}-{b.get('biletNr')}-{i}"
            a, z = _short(frm), _short(to)
            if a and z and a != z:
                cars = " ".join(f"W{c} " + "/".join(sorted(n, key=_num)) for c, n in by_car.items())
                summary = f"{a} -> {z}" + (f" {cars}" if cars else "")
            else:
                summary = f"{train} {frm} → {to}" + (f" · {seat_short}" if seat_short else "")
            event = {
                # Google event ids allow only [a-v0-9]; hex is a subset.
                "id": event_id(key),
                "summary": summary,
                "location": f"{frm}, stacja kolejowa",
                "description": "\n".join(lines),
                "start": {"dateTime": _iso(seg["wyjazdData"]), "timeZone": TZ},
                "end": {"dateTime": _iso(seg["przyjazdData"]), "timeZone": TZ},
                "reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": REMINDER_MIN}]},
                "extendedProperties": {"private": {"pkpKey": key}},
            }
            trip = {"id": event["id"], "ticket": f"{b.get('transakcjaNr')}-{b.get('biletNr')}", "seg": i,
                    "train": train, "train_no": seg.get("pociagNr"), "from": frm, "to": to,
                    "from_code": seg.get("stacjaOdKod"), "to_code": seg.get("stacjaDoKod"),
                    "dep": event["start"]["dateTime"], "arr": event["end"]["dateTime"], "class": seg.get("klasa"),
                    "seats": [{"car": str(m.get("wagonNr")), "seat": str(m.get("miejsceNr"))} for m in seats]}
            events.append((seal(event), b.get("kod2D") or None, trip))
    return events

def event_id(key):
    return "pkp" + hashlib.sha1(key.encode()).hexdigest()[:24]

def seal(event):
    """Store a hash of the event's content, so a sync skips events that haven't changed."""
    p = event["extendedProperties"]["private"]
    p.pop("pkpHash", None)
    p["pkpHash"] = hashlib.sha1(json.dumps(event, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
    return event

# --- live delay note (state written by delays.py into data/delays.json) ---

DELAY_SHOWN_MIN = 5

def _hm(iso, plus=0):
    from datetime import datetime, timedelta
    return (datetime.fromisoformat(iso) + timedelta(minutes=plus)).strftime("%H:%M")

def annotate(event, st):
    """Add the train's live state to an event: '+12 min · ' in the title, expected times and platform
    on top of the description. Deterministic in (event, st), so sync and delays.py render the same text."""
    if not st or not st.get("seen"):
        return event
    dep, arr = st.get("dep_delay") or 0, st.get("arr_delay") or 0
    shown = arr if st.get("boarded") else dep
    if st.get("cancelled"):
        event["summary"] = "❌ ODWOŁANY · " + event["summary"]
    elif shown >= DELAY_SHOWN_MIN:
        event["summary"] = f"+{shown} min · " + event["summary"]
    s, e = event["start"]["dateTime"], event["end"]["dateTime"]
    where = ", ".join(x for x in (st.get("platform") and f"peron {st['platform']}", st.get("track") and f"tor {st['track']}") if x)
    lines = [f"⏱ Odjazd {_hm(s)}" + (f" → {_hm(s, dep)} (+{dep})" if dep else " planowo") + (f" · {where}" if where else ""),
             f"⏱ Przyjazd {_hm(e)}" + (f" → {_hm(e, arr)} (+{arr})" if arr else " planowo")]
    if st.get("arrived"):
        lines[1] += " · przyjechał"
    lines += [f"⚠️ {m}" for m in st.get("messages") or []]
    event["description"] = "\n".join(lines) + "\n\n" + event["description"]
    return event
