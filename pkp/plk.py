"""PLK Open Data API (pdp-api.plk-sa.pl): planned timetable, live train runs and disruptions. See AGENTS.md.

The key is in data/plk.json ({"api_key": …}), sent as X-API-Key. Basic tier: 100 requests/hour, 1000/day.
Station ids are PLK's; Intercity's station list gives them as kodPOS.
"""
import urllib.parse
from datetime import date, timedelta
from . import store
from .http import request, HttpError

API = "https://pdp-api.plk-sa.pl/api/v1"

def _get(path, timeout=20, **params):
    key = store.load("plk.json")["api_key"]
    url = f"{API}/{path}" + ("?" + urllib.parse.urlencode(params) if params else "")
    return request("GET", url, headers={"X-API-Key": key, "Accept": "application/json", "User-Agent": "pkp-utils"},
                   timeout=timeout)

def routes(day: date, from_station, to_station, timeout=20):
    """Planned routes from one station to the other running on `day` or the day before (overnight trains carry
    the operating date they started on), each cut to the from → to stretch, platforms as valid on that date."""
    return _get("schedules", timeout, dateFrom=(day - timedelta(days=1)).isoformat(), dateTo=day.isoformat(),
                fromStations=from_station, toStations=to_station, dictionaries="false")["routes"]

def train_run(schedule_id, order_id, operating_date, timeout=20):
    """The train's run: per stop the actual times (a forecast until isConfirmed) and isCancelled, plus
    trainStatus (S not started, P running, C completed, X cancelled, Q partly cancelled).
    None while PLK has no run for it yet (404; it appears on the operating day)."""
    try:
        return _get(f"operations/train/{schedule_id}/{order_id}/{operating_date}", timeout)
    except HttpError as e:
        if e.status == 404:
            return None
        raise

def disruptions(day: date, stations, timeout=20):
    """Disruptions touching these stations on `day`: {"disruptions": [{message, affectedRoutes[]…}],
    "disruptionTypes": {"utr_40": "Awaria taboru", …}}. A message is either text or a type code."""
    return _get("disruptions", timeout, dateFrom=day.isoformat(), dateTo=day.isoformat(),
                stations=",".join(map(str, stations)))
