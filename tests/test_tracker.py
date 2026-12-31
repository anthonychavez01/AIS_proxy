"""Run:  python -m unittest discover tests"""
import io
import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from tracker import accuracy, apptest, config, departures, estimate, extract, lines, live, ports, predict, routes, server, state, updates  # noqa: E402

UTC = timezone.utc
NOW = datetime(2026, 12, 29, 12, tzinfo=UTC)
NSA, RTM = ports.locate("INNSA"), ports.locate("NLRTM")


def ship(**kw):
    base = dict(vessel="TEST SHIP", pol_xy=NSA, pod_xy=RTM, etd=NOW - timedelta(days=5), atd=None,
                eta=NOW + timedelta(days=12))
    return {**base, **kw}


def sighting(**kw):
    base = dict(lat=16.0, lon=63.0, sog=16.0, nav_status=0, time=NOW - timedelta(days=1), eta=None, dest_xy=None)
    return {**base, **kw}


class Extract(unittest.TestCase):
    def test_check_digit(self):
        self.assertTrue(extract.valid_container("CSQU3054383"))   # the ISO 6346 worked example
        self.assertFalse(extract.valid_container("CSQU3054384"))

    def test_placeholders_and_lists(self):
        self.assertEqual(extract.find_containers("AIR / ABCD1234567"), [])
        self.assertEqual(extract.find_containers("CSQU 305438-3 CSQU3054383"), ["CSQU3054383"])

    def test_ship_names(self):
        self.assertEqual(extract.clean_ship(" MV  Ever  Learned"), "EVER LEARNED")
        for junk in ("DUMMY", "DUMMY FEEDER", "-", None, "TBA"):
            self.assertEqual(extract.clean_ship(junk), "")

    def test_shuttle(self):
        today = date(2026, 12, 29)
        rows = [dict(ship="SHUTTLE", voyage=str(i), region="ASIA", etd=today - timedelta(days=7 * i)) for i in range(6)]
        rows += [dict(ship="LINER", voyage="1", region="EUROPE", etd=today)] * 9
        found = extract.shuttle_ships(rows, today)
        self.assertTrue(found["SHUTTLE"]["shuttle"])
        self.assertFalse(found["LINER"]["shuttle"])


class Routes(unittest.TestCase):
    def test_suez_and_cape(self):
        both = routes.options(NSA, RTM)
        self.assertAlmostEqual(both["suez"].length, 6362, delta=60)
        self.assertAlmostEqual(both["cape"].length, 10830, delta=100)

    def test_pacific_stays_in_one_piece(self):
        path = next(iter(routes.options(ports.locate("CNSHA"), ports.locate("USLAX")).values()))
        jumps = [abs(b[1] - a[1]) for a, b in zip(path.points, path.points[1:])]
        self.assertLess(max(jumps), 180)

    def test_along(self):
        r = routes.Route([(0, 0), (0, 10)])
        self.assertAlmostEqual(r.at(r.length / 2)[1], 5, places=3)
        self.assertEqual(r.at(1e9), (0, 10))


class Estimates(unittest.TestCase):
    def test_eta_picks_the_route(self):
        self.assertEqual(estimate.shipment(ship(), None, False, NOW)["path"], "suez")
        late = estimate.shipment(ship(eta=NOW + timedelta(days=25)), None, False, NOW)
        self.assertEqual(late["path"], "cape")
        self.assertIn("route_unsure", late["notes"])

    def test_default_eta_is_ignored(self):
        s = ship(etd=datetime(2026, 12, 20, 12, tzinfo=UTC), eta=datetime(2027, 1, 20, 12, tzinfo=UTC))
        e = estimate.shipment(s, None, False, NOW)
        self.assertIn("eta_placeholder", e["notes"])
        self.assertEqual(e["knots"], config.DEFAULT_KNOTS)
        self.assertNotIn("eta_placeholder", estimate.shipment({**s, "confirmed": True}, None, False, NOW)["notes"])

    def test_impossible_eta_is_ignored(self):
        self.assertIn("eta_impossible", estimate.shipment(ship(eta=NOW + timedelta(days=1)), None, False, NOW)["notes"])

    def test_sighting_moves_the_ship(self):
        e = estimate.shipment(ship(), sighting(), False, NOW)
        self.assertEqual(e["basis"], "projected")
        moved = routes.distance_nm((16.0, 63.0), (e["lat"], e["lon"]))
        self.assertTrue(200 < moved < 552, moved)
        fresh = estimate.shipment(ship(), sighting(time=NOW - timedelta(hours=1)), False, NOW)
        self.assertEqual((fresh["basis"], fresh["lat"], fresh["lon"]), ("seen", 16.0, 63.0))

    def test_sightings_that_must_not_be_used(self):
        self.assertEqual(estimate.shipment(ship(), sighting(), True, NOW)["basis"], "schedule")
        far = estimate.shipment(ship(), sighting(lat=-30.0, lon=150.0), False, NOW)
        self.assertEqual(far["basis"], "schedule")
        self.assertIn("ship_elsewhere", far["notes"])
        old = estimate.shipment(ship(), sighting(time=NOW - timedelta(days=30)), False, NOW)
        self.assertIn("sighting_old", old["notes"])

    def test_ship_on_another_trip(self):
        s = ship(etd=NOW - timedelta(days=12), eta=NOW + timedelta(days=8))
        back = estimate.shipment(s, sighting(dest_xy=NSA, eta=NOW + timedelta(days=1)), False, NOW)
        self.assertEqual(back["basis"], "schedule")
        self.assertIn("ship_other_trip", back["notes"])
        onward = estimate.shipment(s, sighting(dest_xy=ports.locate("SAJED"), eta=NOW + timedelta(days=4)), False, NOW)
        self.assertEqual(onward["basis"], "projected")

    def test_dates_too_far_apart(self):
        self.assertIn("bad_dates", estimate.shipment(ship(eta=NOW + timedelta(days=400)), None, False, NOW)["notes"])

    def test_anchored_ship_stays(self):
        e = estimate.shipment(ship(), sighting(nav_status=1, sog=0.1), False, NOW)
        self.assertEqual((e["lat"], e["lon"]), (16.0, 63.0))
        self.assertIn("stopped", e["notes"])

    def test_error_shrinks_near_the_eta(self):
        def spread(days):
            seen = sighting(dest_xy=RTM, eta=NOW + timedelta(days=16))
            return estimate.project_ship(seen, RTM, seen["eta"], 12, seen["time"] + timedelta(days=days))["spread_nm"]
        self.assertLess(spread(1), spread(8))
        self.assertLess(spread(16.5), spread(8))


class Destinations(unittest.TestCase):
    def test_crew_text(self):
        for text, code in (("INNSA", "INNSA"), ("IN NSA", "INNSA"), ("LKCMB>INNSA", "INNSA"),
                           ("IN NSA >> AE JEA", "AEJEA"), ("ROTTERDAM", "NLRTM"), ("FOR ORDERS", None), (None, None)):
            self.assertEqual(ports.parse_destination(text), code, text)


def reply(payload):
    body = io.BytesIO(json.dumps(payload).encode())
    body.__enter__, body.__exit__ = lambda: body, lambda *a: None
    out = mock.MagicMock()
    out.__enter__.return_value = body
    return out


class Live(unittest.TestCase):
    def setUp(self):
        self.db = live.connect(":memory:")
        self.api = live.VesselApi("k", self.db, 140, NOW)
        patch = mock.patch.object(config, "OVERRIDES", Path("does-not-exist.csv"))
        patch.start()
        self.addCleanup(patch.stop)

    def tearDown(self):
        self.db.close()

    def poll(self, answers, now=NOW, names=("EVER LEARNED",)):
        with mock.patch("urllib.request.urlopen", side_effect=answers) as opened:
            saved = live.poll(list(names), self.db, self.api, now, say=lambda *_: None)
        return saved, opened

    found = {"vessels": [{"name": "EVER LEARNED", "mmsi": 111111111, "vessel_type": "Container Ship"},
                         {"name": "EVER LEARNED II", "mmsi": 222222222, "vessel_type": "Container Ship"}]}
    where = {"vesselPosition": {"mmsi": 111111111, "latitude": 16.0, "longitude": 63.0, "sog": 16.0, "nav_status": 0,
                                "timestamp": "2026-12-28T12:00:00.123456789Z"},
             "vesselEta": {"destination": "NL RTM", "eta": "2027-01-10T06:00:00Z"}}

    def test_match_and_save(self):
        saved, opened = self.poll([reply(self.found), reply(self.where)])
        self.assertEqual((saved, self.api.used()), (1, 2))
        self.assertEqual(opened.call_args[0][0].get_header("Authorization"), "Bearer k")
        seen = live.latest(self.db, 111111111)
        self.assertEqual((seen["dest_xy"], seen["time"]), (RTM, datetime(2026, 12, 28, 12, tzinfo=UTC)))
        self.assertEqual(self.poll([])[1].call_count, 0)   # not due again yet

    def test_two_ships_with_one_name(self):
        twins = {"vessels": [dict(self.found["vessels"][0], mmsi=m) for m in (111111111, 333333333)]}
        self.poll([reply(twins)])
        row = self.db.execute("SELECT * FROM ship").fetchone()
        self.assertEqual((row["state"], row["mmsi"]), ("ambiguous", None))

    def test_not_found_is_free(self):
        gone = urllib.error.HTTPError("u", 404, "no", {}, None)
        saved, _ = self.poll([reply(self.found), gone])
        self.assertEqual((saved, self.api.used()), (0, 1))

    def test_quota_is_never_passed(self):
        self.db.execute("INSERT INTO usage_day VALUES('2026-12-10',140)")
        with self.assertRaises(live.ApiProblem):
            self.poll([])

    def test_quota_window_ignores_the_calendar_month(self):
        self.db.execute("INSERT INTO usage_day VALUES('2026-12-29',100)")
        self.assertEqual(live.lookups_used(self.db, datetime(2027, 1, 5, tzinfo=UTC)), (100, 24))
        self.assertEqual(live.lookups_used(self.db, datetime(2027, 1, 30, tzinfo=UTC)), (0, 31))

    def test_known_plan_means_fewer_lookups(self):
        hours = lambda eta: (live.next_look({"eta": eta}, NOW) - NOW).total_seconds() / 3600
        self.assertEqual(hours(NOW + timedelta(days=10)), 94)
        self.assertEqual(hours(NOW + timedelta(days=2)), 60)
        self.assertEqual(hours(None), 70)

    def test_bad_key_is_explained(self):
        with self.assertRaisesRegex(live.ApiProblem, "key"):
            self.poll([urllib.error.HTTPError("u", 401, "no", {}, None)])

    def test_accuracy_is_recorded(self):
        self.poll([reply(self.found), reply(self.where)])
        later = json.loads(json.dumps(self.where))
        later["vesselPosition"].update(timestamp="2026-12-30T12:00:00Z", latitude=13.0, longitude=52.0)
        self.poll([reply(later)], NOW + timedelta(days=4))
        row = self.db.execute("SELECT * FROM accuracy").fetchone()
        self.assertEqual(row["gap_h"], 48)
        self.assertLess(row["error_nm"], 300)


class Fleet(unittest.TestCase):
    def item(self, **kw):
        base = dict(id="1", vessel="A", status="at_sea", line_id="msc", containers=["x"], start="2026-12-20", basis="schedule", doubt=None,
                    lat=10.0, lon=60.0, moving=True, course=90, spread_nm=500)
        return {**base, **kw}

    def test_line_names(self):
        for text, key in (("MEDITERRANEAN SHIPPING COMPANY", "msc"), ("CMA-CGM SHIPPING AGENCIES INDIA LTD", "cma"),
                          ("HAPAG-LLOYD AGENCY LLC", "hapag"), ("SAMSARA SHIPPING PVT LTD.", None), ("", None)):
            self.assertEqual(lines.line_of(text), key, text)

    def test_one_marker_with_every_container(self):
        items = [self.item(), self.item(id="2", line_id=None, containers=["y", "z"], start="2026-12-25", lat=12.0),
                 self.item(id="3", vessel="B", line_id="zim")]
        ships = state.fleet(items, {}, {"msc"}, NOW, lambda r: 0)
        self.assertEqual([(s["name"], s["line"], s["boxes"], s["lat"]) for s in ships], [("A", "msc", 3, 12.0)])

    def test_sighting_beats_the_schedule(self):
        seen = sighting(lat=-34.0, lon=18.0, time=NOW - timedelta(hours=2), mmsi=1, cog=300, destination="X", dest_code=None)
        s = state.fleet([self.item()], {"A": seen}, {"msc"}, NOW, lambda r: 0)[0]
        self.assertEqual((s["basis"], s["lat"], s["course"], s["on_trip"]), ("seen", -34.0, 300, []))


class Updates(unittest.TestCase):
    def test_container_is_split_out(self):
        row = dict(id="1", containers=["CSQU3054383", "MSKU7799553"], vessel="OLD", voyage="1", pol="INNSA", pol_name="x",
                   pod="NLRTM", pod_name="y", etd=NOW, eta=NOW + timedelta(days=20), atd=None, confirmed=False)
        update = {"container": "CSQU3054383", "vessel": "New Ship", "from_port": "LKCMB", "departed": "2027-01-02",
                  "next_port": "", "eta": "20-01-2027"}
        with mock.patch.object(state, "read_csv", return_value=[update, {"container": "nonsense"}]):
            rows, problems = state.apply_updates([row])
        self.assertEqual([r["vessel"] for r in rows], ["OLD", "NEW SHIP"])
        self.assertEqual((rows[1]["pol"], rows[1]["eta"].day, rows[0]["containers"]), ("LKCMB", 20, ["MSKU7799553"]))
        self.assertEqual(len(problems), 1)


class Form(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        for name, path in (("DATA", root), ("UPDATES", root / "updates.csv"), ("SHIPMENTS", root / "s.csv"), ("VESSEL_INFO", root / "v.csv")):
            patch = mock.patch.object(config, name, path)
            patch.start()
            self.addCleanup(patch.stop)
        config.SHIPMENTS.write_text(",".join(extract.FIELDS) + "\n1,CSQU3054383 MSKU7799553,OLD SHIP,1,MSC,INNSA,Nhava Sheva,"
                                    "NLRTM,Rotterdam,2026-12-20,2027-01-20,,\n", encoding="utf-8")
        self.good = dict(containers=["CSQU3054383", "MSKU7799553"], vessel="new ship", next_port="NLRTM Rotterdam", eta="2027-01-24",
                         from_port="Colombo", departed="2026-12-27")

    def save(self, **kw):
        return updates.save({**self.good, **kw}, state.load_shipments()[0], date(2026, 12, 29))

    def test_save_replace_and_undo(self):
        self.save()
        rows, problems = state.load_shipments()
        self.assertEqual((len(rows), problems), (1, []))
        r = rows[0]
        self.assertEqual((r["vessel"], r["pol"], r["confirmed"], len(r["containers"])), ("NEW SHIP", "LKCMB", True, 2))
        self.save(vessel="THIRD", containers=["CSQU3054383"])
        self.assertEqual(sorted(r["vessel"] for r in state.load_shipments()[0]), ["NEW SHIP", "THIRD"])
        updates.remove({"containers": self.good["containers"]})
        self.assertEqual([r["vessel"] for r in state.load_shipments()[0]], ["OLD SHIP"])

    def test_mistakes_are_explained(self):
        for change, words in ((dict(vessel=""), "name of the ship"), (dict(next_port="Atlantis"), "Atlantis"), (dict(eta=""), "ETA"),
                              (dict(eta="2026-12-01"), "after the ship left"), (dict(eta="2026-12-29"), "No ship could"),
                              (dict(departed=""), "both"), (dict(eta="2028-01-24"), "year"), (dict(containers=[]), "at least one"),
                              (dict(containers=["TCLU4265447"]), "not among|at least one")):
            with self.assertRaisesRegex(updates.Rejected, words):
                self.save(**change)
        self.assertFalse(config.UPDATES.exists())

    def test_typed_ports(self):
        self.assertEqual([ports.find_port(t) for t in ("LKCMB", "lkcmb Colombo", "Colombo", "nowhere", "")],
                         ["LKCMB", "LKCMB", "LKCMB", None, None])


    def answer(self, *rows):
        return departures.save({"rows": list(rows)}, state.load_shipments()[0], date(2026, 12, 29))

    def test_departure_checks(self):
        both = self.good["containers"]
        with mock.patch.object(config, "DEPARTURES", config.DATA / "departures.csv"), mock.patch.object(config, "MODEL", config.DATA / "none.json"):
            self.assertTrue(departures.due(state.load_shipments()[0][0], NOW))
            self.answer({"containers": both, "left_on": "2026-12-24"}, {"containers": both[:1], "waiting": False})
            row = state.load_shipments()[0][0]
            self.assertEqual((row["atd"].day, row["left_checked"], departures.due(row, NOW)), (24, True, False))
            self.answer({"containers": both[:1], "waiting": True})
            rows = {r["containers"][0]: r for r in state.load_shipments()[0]}
            self.assertEqual(len({r["id"] for r in rows.values()}), 2)
            held = rows[both[0]]
            self.assertFalse(departures.due(held, NOW))
            self.assertTrue(departures.due(held, NOW + timedelta(days=2)))
            held.update(pol_xy=NSA, pod_xy=RTM)
            self.assertEqual(estimate.shipment(held, None, False, NOW)["status"], "waiting")
            for bad, words in (({"containers": both, "left_on": "2027-01-05"}, "future"), ({"containers": both, "left_on": "2026-01-05"}, "60 days"),
                               ({"containers": both}, "at least one"), ({"containers": both, "left_on": "2026-12-24", "waiting": True}, "not both"),
                               ({"containers": ["TCLU4265447"], "waiting": True}, "not among|at least one")):
                with self.assertRaisesRegex(updates.Rejected, words):
                    self.answer(bad)
            departures.remove({"containers": both})
            self.assertIsNone(state.load_shipments()[0][0]["atd"])

    def test_old_dates_are_kept(self):
        with mock.patch.object(config, "HISTORY", config.DATA / "history.csv"):
            new = dict(ship="OLD SHIP", pol="INNSA", pod="NLRTM", etd=date(2026, 12, 20), eta=date(2027, 1, 25), atd=None)
            extract.log_changes({"CSQU3054383": {"row": new}}, date(2026, 12, 30))
            self.assertEqual(config.HISTORY.read_text().split("\n")[1].strip(), "2026-12-30,CSQU3054383,eta,2027-01-20,2027-01-25")


class Learned(unittest.TestCase):
    def model(self, value=0.0):
        """Two known routes and one-leaf trees that add `value`."""
        trips = []
        for pod, days in (("AEJEA", 6), ("NLRTM", 30)):
            spot = predict.lane("INNSA", pod)
            for _ in range(20):
                trips.append({"lane": spot, "r": predict.math.log(days / spot[0]), "keys": predict.keys("INNSA", pod, "msc")})
        h = predict.History.learn(trips)
        info = dict(trained="2026-12-29", past=40, past_real=0, test={}, slack=0.0, codes=dict(line={}, pol={}, pod={}, country={}),
                    history=[h.xs, h.ys, h.pair, h.route, h.by_line],
                    trees=dict(mid=[[[value]]], low=[[[-0.2]]], high=[[[0, 1e9, 1, 2], [0.2], [9.0]]]))
        return predict.Model(json.loads(json.dumps(info)))

    def test_known_route(self):
        d = self.model().days("INNSA", "NLRTM", "MSC")
        self.assertAlmostEqual(d["mid"], 30, delta=0.5)
        self.assertEqual(d["trips"], 20)
        self.assertTrue(d["low"] < d["mid"] < d["high"] < 40)
        self.assertIsNone(self.model().days("INHYD", "NLRTM", "MSC"))      # inland: no sea route

    def test_never_faster_than_a_ship(self):
        d = self.model(-9.0).days("INNSA", "NLRTM", "MSC")
        self.assertGreaterEqual(d["mid"] * 24 * config.MAX_KNOTS, predict.lane("INNSA", "NLRTM")[0] - 1)
        self.assertLessEqual(d["low"], d["mid"])

    def test_used_only_when_the_eta_is_not(self):
        trip = dict(mid=30.0, low=24.0, high=38.0, trips=20)
        fine = estimate.shipment(ship(model=trip), None, False, NOW)
        self.assertNotIn("learned", fine)
        e = estimate.shipment(ship(model=trip, eta_default=True, atd=NOW - timedelta(days=15)), None, False, NOW)
        self.assertAlmostEqual(e["done_nm"] / e["route"].length, 0.5, places=2)
        self.assertTrue(e["reach"][0] < e["done_nm"] < e["reach"][1])
        quick = estimate.shipment(ship(model=dict(mid=20.0, low=5.0, high=45.0, trips=1), eta_default=True, atd=NOW - timedelta(days=5)), None, False, NOW)
        self.assertLess(quick["reach"][1], 5 * 24 * config.MAX_KNOTS + 1000)
        gone = estimate.shipment(ship(model=trip, eta_default=True, etd=NOW - timedelta(days=39)), None, False, NOW)
        self.assertEqual(gone["status"], "due")
        still = estimate.shipment(ship(model=trip, eta_default=True, etd=NOW - timedelta(days=30), eta=NOW - timedelta(days=5)), None, False, NOW)
        self.assertEqual(still["status"], "at_sea")      # a default ETA that has passed proves nothing

    def test_exports_only(self):
        self.assertTrue(extract.is_export("INMUN", "AEJEA"))
        self.assertFalse(extract.is_export("CNSHA", "INNSA") or extract.is_export("INMUN", "INNSA"))
        self.assertEqual([extract.clean_bl(v) for v in ("MEDU-X123456", "TELEX", None, "HLCU 1234567")], ["MEDUX123456", "", "", "HLCU1234567"])


class AppMilestones(unittest.TestCase):
    now = datetime(2026, 12, 31, 12)
    job = dict(containers=["CSQU3054383"], pol="INNSA", pol_name="NHAVA SHEVA (JNPT)", pod="NLRTM", pod_name="ROTTERDAM", vessel="MSC ONE",
               carrier="MEDITERRANEAN SHIPPING", etd=datetime(2026, 11, 20, 12, tzinfo=UTC), atd=None)
    trip = [("Empty to Shipper", "2026-11-15", "", "Nhava Sheva, IN", ""), ("Export received at CY", "2026-11-18", "", "Nhava Sheva, IN", ""),
            ("Export Loaded on Vessel", "2026-11-20", "", "Nhava Sheva, IN", "MSC ONE"), ("Vessel departure", "2026-11-20", "", "Nhava Sheva, IN", "MSC ONE"),
            ("Vessel arrival", "2026-11-23", "", "Colombo, LK", "MSC ONE"), ("Full Transshipment Discharged", "2026-11-23", "", "Colombo, LK", "MSC ONE"),
            ("Full Transshipment Loaded", "2026-12-01", "", "Colombo, LK", "MSC TWO"), ("Vessel departure", "2026-12-01", "", "Colombo, LK", "MSC TWO"),
            ("Estimated Time of Arrival", "2027-01-08", "yes", "Rotterdam, NL", "MSC TWO")]

    def found(self, change=None, drop=(), job="same", now=None):
        rows = [dict(zip(("event", "when", "planned", "place", "ship"), t)) for i, t in enumerate(self.trip) if i not in drop]
        if change:
            change(rows)
        return [p[1] for p in apptest.problems("CSQU3054383", rows, self.job if job == "same" else job, now or self.now)]

    def test_a_good_trip_is_clean(self):
        self.assertEqual(self.found(), [])
        self.assertEqual(self.found(lambda r: r.reverse()), [])      # apps often show the newest first

    def test_planted_mistakes(self):
        def put(i, **kw):
            return lambda rows: rows[i].update(kw)
        for words, change, drop in (
                ("future", put(7, when="2027-01-05"), ()), ("shown twice", lambda r: r.append(dict(r[2])), ()),
                ("Loaded again", None, (5,)), ("no loading before", None, (2, 3)), ("No ship name", put(6, ship=""), ()),
                ("Too fast", put(4, place="Rotterdam, NL", when="2026-11-24"), (4,)), ("Ship changes", put(5, ship="MSC NINE"), ()),
                ("without a readable date", put(4, when="soon"), ()), ("First ship differs", lambda r: [x.update(ship="MSC SIX") for x in r[2:6]], ()),
                ("Loading port differs", lambda r: [x.update(place="Mundra, IN") for x in r[:4]], ()),
                ("Left on a different date", lambda r: [x.update(when="2026-11-10") for x in r[:4]], ()), ("No milestones, though", None, range(9))):
            with self.subTest(words):
                self.assertTrue(any(words in p for p in self.found(change, drop)), self.found(change, drop))
        self.assertIn("Planned arrival has passed with no news", self.found(now=datetime(2027, 1, 15)))
        self.assertIn("No news for over 30 days, and no arrival planned", self.found(drop=(8,), now=datetime(2027, 1, 15)))
        self.assertIn("Container is not among the current export shipments", self.found(job=None))

    def test_line_wording(self):
        for text, kind in (("'ONE HARBOUR' Departure from Port of Loading", "departed"), ("Unloaded from 'X' at Transshipment Port", "unloaded"),
                           ("Loaded on 'X' at Port of Loading", "loaded"), ("Gate In to Outbound Terminal", "gate_in"), ("Empty Container Returned from Customer", "returned"),
                           ("Import to consignee", "gate_out"), ("Rail departure from ICD", "other"), ("Import Discharged from Vessel", "unloaded")):
            self.assertEqual(apptest.kind_of(text), kind, text)

    def test_screen_text_in_reading_order(self):
        leaf = lambda text, y: {"attributes": {"text": text, "accessibilityText": "", "bounds": f"[0,{y}][100,{y + 40}]"}, "children": []}
        tree = {"attributes": {}, "children": [leaf("Discharged", 300), leaf("CSQU3054383", 40), leaf("  ", 80), leaf("Loaded", 200)]}
        self.assertEqual(apptest.texts("Running on emulator\n" + json.dumps(tree)), ["CSQU3054383", "Loaded", "Discharged"])

    def test_read_and_report(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            screen = json.dumps({"attributes": {"text": "Loaded", "bounds": "[0,0][1,1]"}, "children": []})
            with mock.patch.multiple(apptest, SCREENS=root / "s", MILESTONES=root / "m.csv", REPORT=root / "r.xlsx"), mock.patch.object(config, "DATA", root), \
                    mock.patch.object(apptest.time, "sleep"), mock.patch.object(apptest, "_maestro", return_value=screen) as tool:
                self.assertEqual(apptest.read(["CSQU3054383", "BAD; rm"], "com.a.b", say=lambda *_: None), 1)
                self.assertTrue(all("BAD" not in " ".join(map(str, c.args)) for c in tool.call_args_list))
                with self.assertRaises(SystemExit):
                    apptest.read(["CSQU3054383"], "")
                (root / "m.csv").write_text("container,event,when,planned,place,ship\nCSQU3054383,Loaded,2027-03-01,,Nhava Sheva,\nMSKU7799553,,,,,\n")
                result = apptest.check([{**self.job, "atd": None}], self.now)
                self.assertEqual((result["checked"], result["clean"], result["levels"]["Wrong"]), (2, 0, 1))
                self.assertTrue((root / "r.xlsx").exists())

    def test_sample_covers_small_shipments(self):
        jobs = [{**self.job, "containers": [f"B{i:02}"] * n} for i, n in enumerate([9, 8, 7, 1, 1, 1, 1, 1])]
        self.assertEqual(apptest.sample(4, jobs, date(2026, 12, 31))[:2], ["B00", "B01"])
        self.assertEqual(len(set(apptest.sample(4, jobs, date(2026, 12, 31)))), 4)


class Accuracy(unittest.TestCase):
    def test_each_sighting_is_checked_once(self):
        db = live.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("INSERT INTO ship VALUES('TEST SHIP',1,0,'ok','',NULL)")
        db.execute("INSERT INTO sighting VALUES(1,?,16,63,15,250,0,NULL,NULL,NULL)", ((NOW - timedelta(days=1)).isoformat(),))
        trip = ship(pol="INNSA", pod="NLRTM", containers=["x"], confirmed=False)
        self.assertEqual([accuracy.record(db, [trip]), accuracy.record(db, [trip])], [1, 0])
        found = accuracy.report(db)
        self.assertEqual((found["file"]["ships"], found["file"]["same_trip"], found["widen"]), (1, 1, config.RANGE_FACTOR))


class Server(unittest.TestCase):
    def post(self, **headers):
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}/api/update", b"{}", headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=5) as reply:
                return reply.status
        except urllib.error.HTTPError as err:
            err.close()
            return err.code

    def test_other_sites_cannot_write(self):
        web = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        self.port = web.server_port
        threading.Thread(target=web.serve_forever, daemon=True).start()
        self.addCleanup(web.server_close)
        self.addCleanup(web.shutdown)
        patch = mock.patch.object(state, "load_shipments", return_value=([], []))      # not the real data
        patch.start()
        self.addCleanup(patch.stop)
        own, kind = f"http://127.0.0.1:{self.port}", "application/json"
        self.assertEqual(self.post(Origin="https://evil.example", **{"Content-Type": kind}), 403)
        self.assertEqual(self.post(**{"Content-Type": kind}), 403)
        self.assertEqual(self.post(Origin=own, **{"Content-Type": "text/plain"}), 403)
        self.assertEqual(self.post(Origin=own, **{"Content-Type": kind}), 400)      # let in, but the form is empty


if __name__ == "__main__":
    unittest.main()
