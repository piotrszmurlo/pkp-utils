import unittest
from unittest import mock
from datetime import datetime, timedelta
from pkp import delays as d, events as ev

TRIP = {"id": "pkpx", "ticket": "1-2", "seg": 0, "train": "IC 142", "train_no": 142, "from": "Warszawa Centralna",
        "to": "Białystok", "from_pos": 33605, "to_pos": 24000, "dep": "2026-11-28T08:53:00", "arr": "2026-11-28T10:25:00",
        "seats": [{"car": "13", "seat": "60"}, {"car": "13", "seat": "64"}]}
DEP = datetime(2026, 11, 28, 8, 53)
PLAN = {"sid": 2026, "oid": 7, "od": "2026-11-28", "dep": "2026-11-28T08:53:00", "arr": "2026-11-28T10:25:00",
        "platform": "I", "track": "5"}

def route(dep_act="", arr_act="", peron="I", komunikaty=(), status="P"):
    """(plan, run, messages) as fetch_status has them."""
    run = {"trainStatus": status, "stations": [
        {"stationId": 33605, "actualArrival": "2026-11-28T08:36:00", "actualDeparture": dep_act or "2026-11-28T08:53:00",
         "isConfirmed": bool(dep_act)},
        {"stationId": 24000, "actualArrival": arr_act or "2026-11-28T10:25:00", "isConfirmed": bool(arr_act)}]}
    return {**PLAN, "platform": peron}, run, list(komunikaty)

def status(r, now=DEP):
    return d.status_from_run(TRIP, *r, now)

def poll(st, r, now):
    return d.update(TRIP, st, status(r, now), now)

def schedule_route(number="142", dep="08:53:30", day=0, od="2026-11-28"):
    return {"scheduleId": 2026, "orderId": 7, "nationalNumber": "9999", "operatingDates": [od], "stations": [
        {"stationId": 33605, "departureTrainNumber": number, "departureTime": dep, "departureDay": day,
         "departurePlatform": "II", "departureTrack": "4"},
        {"stationId": 24000, "arrivalTrainNumber": number, "arrivalTime": "10:25:00", "arrivalDay": day}]}

class Parse(unittest.TestCase):
    def test_delay_minutes(self):
        s = status(route("2026-11-28T09:05:00", "2026-11-28T10:40:30"))
        self.assertEqual((s.dep_delay, s.arr_delay, s.platform, s.track, s.live), (12, 15, "I", "5", True))

    def test_forecast_is_not_live(self):
        self.assertFalse(status(route()).live)

    def test_cancelled(self):
        self.assertTrue(status(route(status="X")).cancelled)
        plan, run, msgs = route(status="Q")
        self.assertEqual((status((plan, run, msgs)).cancelled, status((plan, run, msgs)).messages),
                         (False, ["Pociąg częściowo odwołany"]))
        run["stations"][1]["isCancelled"] = True
        self.assertTrue(status((plan, run, msgs)).cancelled)

    def test_no_run_yet(self):
        s = status((PLAN, None, []), DEP - timedelta(hours=1))
        self.assertEqual((s.dep_delay, s.platform, s.live), (0, "I", False))
        with self.assertRaises(d.SourceError):
            status((PLAN, None, []), DEP + timedelta(minutes=1))

    def test_station_missing_is_error(self):
        plan, run, _ = route()
        run["stations"].pop()
        with self.assertRaises(d.SourceError):
            status((plan, run, []))

    def test_plan_matches_number_on_the_stretch_and_seconds(self):
        self.assertEqual(d.plan_from_routes([schedule_route("143")], TRIP)["oid"], 7)  # parity flip
        with self.assertRaises(d.SourceError):
            d.plan_from_routes([schedule_route("144")], TRIP)
        p = d.plan_from_routes([schedule_route("142")], TRIP)
        self.assertEqual(p, {"sid": 2026, "oid": 7, "od": "2026-11-28", "dep": "2026-11-28T08:53:30",
                             "arr": "2026-11-28T10:25:00", "platform": "II", "track": "4"})
        with self.assertRaises(d.SourceError):
            d.plan_from_routes([schedule_route(dep="10:53:00")], TRIP)

    def test_plan_overnight_train_keeps_its_start_date(self):
        p = d.plan_from_routes([schedule_route(day=1, od="2026-11-27")], TRIP)
        self.assertEqual((p["od"], p["dep"]), ("2026-11-27", "2026-11-28T08:53:30"))

    def test_disruption_messages(self):
        res = {"disruptionTypes": {"utr_40": "Awaria taboru"}, "disruptions": [
            {"message": "utr_40", "affectedRoutes": [{"scheduleId": 2026, "orderId": 7, "operatingDate": "2026-11-28"}]},
            {"message": "Na odcinku … komunikacja zastępcza.",
             "affectedRoutes": [{"scheduleId": 2026, "orderId": 7, "operatingDate": "2026-11-28T00:00:00"}]},
            {"message": "utr_42", "affectedRoutes": [{"scheduleId": 2026, "orderId": 8, "operatingDate": "2026-11-28"}]}]}
        self.assertEqual(d.disruption_messages(res, PLAN), ["Awaria taboru", "Na odcinku … komunikacja zastępcza."])

class Fetch(unittest.TestCase):
    def test_requests_per_poll(self):
        calls = []
        fake = dict(routes=lambda *a: calls.append("routes") or [schedule_route()],
                    disruptions=lambda *a: calls.append("disruptions") or {},
                    train_run=lambda *a: calls.append("run") or route()[1])
        with mock.patch.multiple("pkp.plk", **fake):
            t, src = DEP - timedelta(hours=1), None
            for i in range(4):  # every 5 min: the plan and disruptions only every REFRESH
                s, raw, src = d.fetch_status(TRIP, src, t + i * timedelta(minutes=5))
            self.assertEqual(calls, ["routes", "disruptions", "run", "run", "routes", "disruptions", "run", "run"])
            calls.clear()
            d.fetch_status(TRIP, src, DEP + timedelta(minutes=20))  # after departure the plan is not re-read
            self.assertEqual(calls, ["disruptions", "run"])
        self.assertEqual((s.platform, s.track), ("II", "4"))

class Scheduling(unittest.TestCase):
    def test_window_and_rate(self):
        self.assertFalse(d.due(TRIP, {}, DEP - timedelta(hours=3, minutes=1)))
        self.assertTrue(d.due(TRIP, {}, DEP - timedelta(hours=2)))
        last = {"last_poll": (DEP - timedelta(hours=2)).isoformat()}
        self.assertFalse(d.due(TRIP, last, DEP - timedelta(hours=1, minutes=58)))
        self.assertTrue(d.due(TRIP, last, DEP - timedelta(hours=1, minutes=55)))
        fast = {"last_poll": (DEP - timedelta(minutes=10)).isoformat()}
        self.assertTrue(d.due(TRIP, fast, DEP - timedelta(minutes=8)))

class Pushes(unittest.TestCase):
    def test_thresholds(self):
        t = DEP - timedelta(hours=1)
        st, p = poll({}, route(), t)
        self.assertEqual(p, [])
        st, p = poll(st, route("2026-11-28T08:56:00"), t)
        self.assertEqual(p, [])  # +3: under the threshold
        st, p = poll(st, route("2026-11-28T09:00:00"), t)
        self.assertEqual([x.title for x in p], ["+7 min · IC 142 → Białystok"])
        st, p = poll(st, route("2026-11-28T09:03:00"), t)
        self.assertEqual([x.priority for x in p], [d.PRIO_LOW])  # +10: only a silent update of the live notification
        st, p = poll(st, route("2026-11-28T09:05:00"), t)
        self.assertEqual([x.title for x in p], ["+12 min · IC 142 → Białystok"])

    def test_platform_change_and_cancel(self):
        t = DEP - timedelta(hours=1)
        st, _ = poll({}, route(), t)
        st, p = poll(st, route(peron="III"), t)
        self.assertEqual([x.title for x in p], ["IC 142 → Białystok: zmiana peronu"])
        st, p = poll(st, route(peron="III", status="X"), t)
        self.assertEqual([(x.title, x.priority) for x in p], [("IC 142 → Białystok: ODWOŁANY", d.PRIO_HIGH)])
        self.assertTrue(st["cancelled"])

    def test_after_boarding_tracks_arrival(self):
        st, _ = poll({}, route(), DEP - timedelta(minutes=5))
        st, p = poll(st, route("2026-11-28T08:53:00", "2026-11-28T10:45:00"), DEP + timedelta(minutes=30))
        self.assertTrue(st["boarded"])
        self.assertEqual([x.title for x in p if not x.clear], ["+20 min · IC 142 → Białystok"])

    def test_failure_alert_once(self):
        t = DEP - timedelta(hours=1)
        st, p = d.update(TRIP, {}, d.SourceError("timeout"), t)
        self.assertEqual(p, [])
        st, p = d.update(TRIP, st, d.SourceError("timeout"), t + timedelta(minutes=15))
        self.assertEqual(len(p), 1)
        st, p = d.update(TRIP, st, d.SourceError("timeout"), t + timedelta(minutes=20))
        self.assertEqual(p, [])

    def test_connection_at_risk(self):
        nxt = {**TRIP, "id": "pkpy", "seg": 1, "train": "IC 5", "dep": "2026-11-28T10:35:00", "arr": "2026-11-28T11:00:00"}
        r = route("2026-11-28T08:53:00", "2026-11-28T10:32:00")
        st, p = d.update(TRIP, {}, status(r), DEP + timedelta(minutes=30), nxt, {})
        self.assertIn("IC 142 → Białystok: przesiadka zagrożona", [x.title for x in p])

    def test_disruption_pushed_once(self):
        t = DEP - timedelta(hours=1)
        st, p = poll({}, route(komunikaty=["Awaria taboru"]), t)
        self.assertEqual([x.title for x in p], ["IC 142 → Białystok: komunikat"])
        st, p = poll(st, route(komunikaty=["Awaria taboru"]), t + timedelta(minutes=5))
        self.assertEqual(p, [])
        self.assertEqual(st["messages"], ["Awaria taboru"])

    def test_finished_trip_never_watched_is_skipped(self):
        late = DEP + timedelta(hours=3)
        self.assertFalse(d.due(TRIP, {}, late))
        self.assertTrue(d.due(TRIP, {"last_poll": (DEP + timedelta(hours=1)).isoformat()}, late))

    def test_live_notification_updates_in_place(self):
        t = DEP - timedelta(hours=1)
        st, p = poll({}, route("2026-11-28T09:00:00"), t)
        self.assertEqual([(x.title, x.priority, x.sequence) for x in p], [("+7 min · IC 142 → Białystok", d.PRIO_DEFAULT, "pkpx")])
        st, p = poll(st, route("2026-11-28T09:02:00"), t)
        self.assertEqual([(x.title, x.priority, x.sequence) for x in p], [("+9 min · IC 142 → Białystok", d.PRIO_LOW, "pkpx")])
        st, p = poll(st, route("2026-11-28T09:02:00"), t)
        self.assertEqual(p, [])  # nothing changed
        end = DEP + timedelta(hours=2)
        st, p = poll(st, route("2026-11-28T09:02:00", "2026-11-28T10:35:00"), end)
        self.assertEqual([(x.title, x.priority) for x in p], [("+10 min · IC 142 → Białystok: przyjechał", d.PRIO_LOW)])
        self.assertTrue(st["done"])
        self.assertFalse(d.to_clear(st, end + timedelta(minutes=30)))
        self.assertTrue(d.to_clear(st, end + timedelta(hours=1)))

    def test_on_time_trip_sends_nothing(self):
        st, p = poll({}, route(), DEP - timedelta(hours=1))
        st, p = poll(st, route(), DEP + timedelta(hours=2))
        self.assertEqual(p, [])
        self.assertFalse(d.to_clear(st, DEP + timedelta(hours=4)))

class Boarding(unittest.TestCase):
    def test_sent_30_min_before_updated_and_cleared_on_departure(self):
        st, p = poll({}, route(), DEP - timedelta(minutes=31))
        self.assertEqual(p, [])
        self.assertTrue(d.due(TRIP, st, DEP - timedelta(minutes=30)))
        st, p = poll(st, route(), DEP - timedelta(minutes=30))
        self.assertEqual([(x.title, x.message, x.priority, x.sequence) for x in p],
                         [("IC 142 → Białystok: peron I, tor 5", "Wagon 13, miejsca 60, 64\nOdjazd Warszawa Centralna 08:53",
                           d.PRIO_DEFAULT, "pkpx-board")])
        st, p = poll(st, route(), DEP - timedelta(minutes=28))
        self.assertEqual(p, [])
        st, p = poll(st, route("2026-11-28T08:56:00"), DEP - timedelta(minutes=10))
        self.assertEqual([(x.message.splitlines()[-1], x.priority) for x in p],
                         [("Odjazd Warszawa Centralna 08:53 → 08:56 (+3 min)", d.PRIO_LOW)])
        self.assertFalse(d.board_to_clear(TRIP, st, DEP + timedelta(minutes=2)))  # still waiting: +3
        self.assertTrue(d.board_to_clear(TRIP, st, DEP + timedelta(minutes=3)))
        st, p = poll(st, route("2026-11-28T08:56:00"), DEP + timedelta(minutes=4))
        self.assertEqual([(x.clear, x.sequence) for x in p], [(True, "pkpx-board")])
        st, p = poll(st, route("2026-11-28T08:56:00"), DEP + timedelta(minutes=9))
        self.assertEqual(p, [])

    def test_delay_dot(self):
        self.assertEqual([d.delay_tags(n) for n in (0, 4, 5, 14, 15, 29, 30)],
                         [(), (), ("yellow_circle",), ("yellow_circle",), ("orange_circle",), ("orange_circle",), ("red_circle",)])
        st, p = poll({}, route("2026-11-28T09:08:00"), DEP - timedelta(minutes=5))
        self.assertEqual({x.sequence: x.tags for x in p}, {"pkpx-board": ("orange_circle",), "pkpx": ("orange_circle",)})

    def test_sent_without_data(self):
        st, p = d.update(TRIP, {}, d.SourceError("timeout"), DEP - timedelta(minutes=20))
        self.assertEqual([x.title for x in p], ["IC 142 → Białystok: peron jeszcze nieznany"])

    def test_cancelled_clears(self):
        st, _ = poll({}, route(), DEP - timedelta(minutes=20))
        st, p = poll(st, route(status="X"), DEP - timedelta(minutes=15))
        self.assertIn((True, "pkpx-board"), [(x.clear, x.sequence) for x in p])
        self.assertTrue(d.board_to_clear(None, {"board_text": "x"}, DEP))  # trip gone (refunded)

class Annotate(unittest.TestCase):
    EVENT = {"summary": "WWA -> BBA W13 60", "description": "🚆 IC 142",
             "start": {"dateTime": "2026-11-28T08:53:00"}, "end": {"dateTime": "2026-11-28T10:25:00"}}

    def test_note(self):
        e = ev.annotate(dict(self.EVENT), {"seen": True, "dep_delay": 12, "arr_delay": 10, "platform": "I", "track": "5"})
        self.assertEqual(e["summary"], "+12 min · WWA -> BBA W13 60")
        self.assertTrue(e["description"].startswith("⏱ Odjazd 08:53 → 09:05 (+12) · peron I, tor 5\n⏱ Przyjazd 10:25 → 10:35 (+10)"))

    def test_small_delay_not_in_title(self):
        e = ev.annotate(dict(self.EVENT), {"seen": True, "dep_delay": 3})
        self.assertEqual(e["summary"], self.EVENT["summary"])

    def test_no_state_no_change(self):
        self.assertEqual(ev.annotate(dict(self.EVENT), None), self.EVENT)

if __name__ == "__main__":
    unittest.main()
