"""Turn an Intercity ticket into Google Calendar events (one per train segment)."""
import hashlib, json
from .gcal import TZ

REMINDER_MIN = 60
MY_TICKETS = "https://ebilet.intercity.pl/profil/mojebilety"

def _iso(s):  # '2025-09-21 18:50:00' -> '2025-09-21T18:50:00'
    return s.strip().replace(" ", "T")[:19]

def _at(lst, i):
    return lst[i] if lst and i < len(lst) else None

def active(ident):
    return not ident.get("zwrocony") and not ident.get("anulowany") and ident.get("oplacony", 1)

def build(ident, detail):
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
            event = {
                # Google event ids allow only [a-v0-9]; hex is a subset.
                "id": "pkp" + hashlib.sha1(key.encode()).hexdigest()[:24],
                "summary": f"{train} {frm} → {to}" + (f" · {seat_short}" if seat_short else ""),
                "location": f"{frm}, stacja kolejowa",
                "description": "\n".join(lines),
                "start": {"dateTime": _iso(seg["wyjazdData"]), "timeZone": TZ},
                "end": {"dateTime": _iso(seg["przyjazdData"]), "timeZone": TZ},
                "reminders": {"useDefault": False, "overrides": [{"method": "popup", "minutes": REMINDER_MIN}]},
                "extendedProperties": {"private": {"pkpKey": key}},
            }
            event["extendedProperties"]["private"]["pkpHash"] = hashlib.sha1(
                json.dumps(event, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]
            events.append(event)
    return events
