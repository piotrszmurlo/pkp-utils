import unittest
from datetime import datetime, timedelta
from pkp import delays as d, events as ev

TRIP = {"id": "pkpx", "ticket": "1-2", "seg": 0, "train": "IC 142", "train_no": 142, "from": "Warszawa Centralna",
        "to": "Białystok", "from_eva": 5100065, "to_eva": 5100583, "dep": "2026-11-28T08:53:00", "arr": "2026-11-28T10:25:00",
        "seats": [{"car": "13", "seat": "60"}, {"car": "13", "seat": "64"}]}
DEP = datetime(2026, 11, 28, 8, 53)

def route(dep_act="", arr_act="", peron="I", komunikaty=()):
    return {"trasaPrzejazdu": [
        {"stacja": 5100065, "peron": peron, "tor": "5", "dataPrzyjazdu": "Sat Nov 28 08:36:00 CET 2026",
         "dataWyjazdu": "Sat Nov 28 08:53:00 CET 2026", "dataPrzyjazduRzeczywista": "", "dataWyjazduRzeczywista": dep_act,
         "komunikaty": list(komunikaty)},
        {"stacja": 5100583, "peron": "II", "tor": "1", "dataPrzyjazdu": "Sat Nov 28 10:25:00 CET 2026",
         "dataWyjazdu": "Sat Nov 28 10:26:00 CET 2026", "dataPrzyjazduRzeczywista": arr_act, "dataWyjazduRzeczywista": "",
         "komunikaty": []}]}

def poll(st, r, now):
    return d.update(TRIP, st, d.status_from_route(r, TRIP), now)

class Parse(unittest.TestCase):
    def test_delay_minutes(self):
        s = d.status_from_route(route("Sat Nov 28 09:05:00 CET 2026", "Sat Nov 28 10:40:00 CET 2026"), TRIP)
        self.assertEqual((s.dep_delay, s.arr_delay, s.platform, s.track, s.live), (12, 15, "I", "5", True))

    def test_empty_route_is_error(self):
        with self.assertRaises(d.SourceError):
            d.status_from_route({"trasaPrzejazdu": []}, TRIP)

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
        st, p = poll(st, route("Sat Nov 28 08:56:00 CET 2026"), t)
        self.assertEqual(p, [])  # +3: under the threshold
        st, p = poll(st, route("Sat Nov 28 09:00:00 CET 2026"), t)
        self.assertEqual([x.title for x in p], ["IC 142 → Białystok: +7 min"])
        st, p = poll(st, route("Sat Nov 28 09:03:00 CET 2026"), t)
        self.assertEqual([x.priority for x in p], [d.PRIO_LOW])  # +10: only a silent update of the live notification
        st, p = poll(st, route("Sat Nov 28 09:05:00 CET 2026"), t)
        self.assertEqual([x.title for x in p], ["IC 142 → Białystok: +12 min"])

    def test_platform_change_and_cancel(self):
        t = DEP - timedelta(hours=1)
        st, _ = poll({}, route(), t)
        st, p = poll(st, route(peron="III"), t)
        self.assertEqual([x.title for x in p], ["IC 142 → Białystok: zmiana peronu"])
        st, p = poll(st, route(peron="III", komunikaty=["Pociąg odwołany"]), t)
        self.assertEqual([(x.title, x.priority) for x in p], [("IC 142 → Białystok: ODWOŁANY", d.PRIO_HIGH)])
        self.assertTrue(st["cancelled"])

    def test_after_boarding_tracks_arrival(self):
        st, _ = poll({}, route(), DEP - timedelta(minutes=5))
        st, p = poll(st, route("Sat Nov 28 08:53:00 CET 2026", "Sat Nov 28 10:45:00 CET 2026"), DEP + timedelta(minutes=30))
        self.assertTrue(st["boarded"])
        self.assertEqual([x.title for x in p if not x.clear], ["IC 142 → Białystok: +20 min"])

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
        r = route("Sat Nov 28 08:53:00 CET 2026", "Sat Nov 28 10:32:00 CET 2026")
        st, p = d.update(TRIP, {}, d.status_from_route(r, TRIP), DEP + timedelta(minutes=30), nxt, {})
        self.assertIn("IC 142 → Białystok: przesiadka zagrożona", [x.title for x in p])

    def test_standing_notes_are_not_pushed(self):
        t = DEP - timedelta(hours=1)
        note = "Postój dla wysiadających.\nStop for passengers disembarking."
        st, p = poll({}, route(komunikaty=[{"opis": note}]), t)
        self.assertEqual((p, st["messages"]), ([], []))
        st, p = poll(st, route(komunikaty=[{"opis": note}, "Opóźnienie z powodu awarii"]), t)
        self.assertEqual([x.title for x in p], ["IC 142 → Białystok: komunikat"])
        self.assertEqual(st["messages"], ["Opóźnienie z powodu awarii"])

    def test_finished_trip_never_watched_is_skipped(self):
        late = DEP + timedelta(hours=3)
        self.assertFalse(d.due(TRIP, {}, late))
        self.assertTrue(d.due(TRIP, {"last_poll": (DEP + timedelta(hours=1)).isoformat()}, late))

    def test_live_notification_updates_in_place(self):
        t = DEP - timedelta(hours=1)
        st, p = poll({}, route("Sat Nov 28 09:00:00 CET 2026"), t)
        self.assertEqual([(x.title, x.priority, x.sequence) for x in p], [("IC 142 → Białystok: +7 min", d.PRIO_DEFAULT, "pkpx")])
        st, p = poll(st, route("Sat Nov 28 09:02:00 CET 2026"), t)
        self.assertEqual([(x.title, x.priority, x.sequence) for x in p], [("IC 142 → Białystok: +9 min", d.PRIO_LOW, "pkpx")])
        st, p = poll(st, route("Sat Nov 28 09:02:00 CET 2026"), t)
        self.assertEqual(p, [])  # nothing changed
        end = DEP + timedelta(hours=2)
        st, p = poll(st, route("Sat Nov 28 09:02:00 CET 2026", "Sat Nov 28 10:35:00 CET 2026"), end)
        self.assertEqual([(x.title, x.priority) for x in p], [("IC 142 → Białystok: przyjechał +10 min", d.PRIO_LOW)])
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
        st, p = poll(st, route("Sat Nov 28 08:56:00 CET 2026"), DEP - timedelta(minutes=10))
        self.assertEqual([(x.message.splitlines()[-1], x.priority) for x in p],
                         [("Odjazd Warszawa Centralna 08:53 → 08:56 (+3 min)", d.PRIO_LOW)])
        self.assertFalse(d.board_to_clear(TRIP, st, DEP + timedelta(minutes=2)))  # still waiting: +3
        self.assertTrue(d.board_to_clear(TRIP, st, DEP + timedelta(minutes=3)))
        st, p = poll(st, route("Sat Nov 28 08:56:00 CET 2026"), DEP + timedelta(minutes=4))
        self.assertEqual([(x.clear, x.sequence) for x in p], [(True, "pkpx-board")])
        st, p = poll(st, route("Sat Nov 28 08:56:00 CET 2026"), DEP + timedelta(minutes=9))
        self.assertEqual(p, [])

    def test_skull_over_15(self):
        st, p = poll({}, route("Sat Nov 28 09:08:00 CET 2026"), DEP - timedelta(minutes=5))
        self.assertEqual([x.tags for x in p if x.sequence == "pkpx-board"], [()])  # +15: not over
        st, p = poll(st, route("Sat Nov 28 09:09:00 CET 2026"), DEP - timedelta(minutes=5))
        self.assertEqual({x.sequence: x.tags for x in p}, {"pkpx-board": ("skull",), "pkpx": ("skull",)})

    def test_sent_without_data(self):
        st, p = d.update(TRIP, {}, d.SourceError("timeout"), DEP - timedelta(minutes=20))
        self.assertEqual([x.title for x in p], ["IC 142 → Białystok: peron jeszcze nieznany"])

    def test_cancelled_clears(self):
        st, _ = poll({}, route(), DEP - timedelta(minutes=20))
        st, p = poll(st, route(komunikaty=["Pociąg odwołany"]), DEP - timedelta(minutes=15))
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
