from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
from unittest import TestCase, skipUnless
from unittest.mock import patch

import httpx

from backend.research_grid import HOUR, load_signal
from backend.research_radar import tick
from backend.research_radar_feeds import Digest, _store, read_document, sources
from backend.research_radar_followup import followups, weather_check
from backend.research_radar_signals import electricity
from backend.research_radar_store import policy, update_policy, count
from backend.research_radar_weather import STATIONS, URL, compare, context, parse_weather, retain
from backend.research_store import ResearchStore
from backend.tests.test_research_grid import series

END = datetime(2026, 12, 18, 22, tzinfo=UTC)


def reports(change=4, end=END):
    rows = []
    for site in STATIONS:
        for offset in range(30):
            through = end - offset * HOUR
            actual = through - timedelta(minutes=8)
            rows.append(dict(icaoId=site, temp=(4 + change if offset < 6 else 4),
                             metarType="METAR", obsTime=int(actual.timestamp()),
                             reportTime=through.isoformat(), receiptTime=through.isoformat()))
    return rows


def readings(rows, now=END):
    return parse_weather(json.dumps(rows).encode(), now)


class WeatherTest(TestCase):
    def test_uses_valid_full_windows_and_skips_special_and_late_observations(self):
        base = reports()
        result = compare(readings(base), END, 6, END)
        self.assertEqual((result.state, result.medianC, len(result.stations)), ("milder", -4, 4))
        self.assertEqual(compare(readings(reports(-3)), END, 3, END).state, "stronger")
        self.assertEqual(compare(readings(reports(1)), END, 3, END).state, "mixed")
        base[0]["metarType"] = "SPECI"
        self.assertEqual(len(compare(readings(base), END, 3, END).stations), 3)
        base[30]["receiptTime"] = (END + HOUR).isoformat()
        self.assertIsNone(compare(readings(base), END, 3, END))
        self.assertIsNone(compare(readings(reports()), END, 3, END + HOUR*19))

    def test_ignores_dst_conflicts_invalid_station_timestamp_and_duplicate_temperatures(self):
        for end in [datetime(2026, 11, 1, 8, tzinfo=UTC), datetime(2026, 3, 8, 9, tzinfo=UTC)]:
            self.assertIsNone(compare(readings(reports(end=end), end), end, 6, end))
        rows = reports()
        for changed in [dict(temp=7), dict(icaoId="XYZ"), dict(obsTime=1e20), dict(temp=True),
                        dict(reportTime="2026-12-18T21:00:00")]:
            with self.assertRaises(ValueError):
                readings([*rows, {**rows[0], **changed}])

    def test_same_weekdays_require_the_same_stations_and_complete_load(self):
        store = ResearchStore()
        self.addCleanup(store.close)
        with store.connect() as db:
            for days in (42, 28, 21, 14, 7, 0):
                end = END - timedelta(days=days)
                sample = readings(reports(3 if not days else -1, end), end)
                _store(db, "weather", end, "ok", HOUR, Digest(temperatures=sample))
                retain(db, sample, end)
                retain(db, sample, end)
                db.executemany("INSERT INTO radar_hours(hour,demand) VALUES(?,?)", [
                    ((end - i * HOUR).isoformat(), (90000 if days else 100000) + i)
                    for i in range(6)])
            db.executemany("INSERT INTO radar_hours(hour,demand) VALUES(?,?)", [
                ((END - (24+i) * HOUR).isoformat(), 110000+i) for i in range(6)])
            self.assertEqual(db.execute("SELECT COUNT(*) FROM radar_weather_hours").fetchone()[0], 600)
            check = compare(sample, END, 6, END)
            result = context(db, check, sample, END)
            self.assertEqual((check.medianC, result.weeklyDepartureC), (-3, -4))
            self.assertLess(result.dailyPct, 0)
            self.assertGreater(result.weeklyPct, 0)
            self.assertEqual(len(result.commonStations), 4)
            self.assertFalse(result.current.repeated)
            db.executemany("DELETE FROM radar_weather_hours WHERE hour=? AND station=?", [
                ((END - timedelta(days=days)).isoformat(), station)
                for days, station in [(7, "KIAD"), (14, "KPHL")]])
            result = context(db, check, sample, END)
            self.assertEqual((result.pairedWeeks, len(result.commonStations)), (4, 2))
            self.assertIsNone(result.weeklyDepartureC)
            db.execute("UPDATE radar_hours SET demand=100001 WHERE hour=?", (END.isoformat(),))
            db.execute("DELETE FROM radar_hours WHERE hour=?", ((END - timedelta(days=7)).isoformat(),))
            result = context(db, check, sample, END)
            self.assertTrue(result.current.repeated)
            self.assertEqual((result.pairedWeeks, result.weeklyDepartureC), (3, -4))
            db.execute("DELETE FROM radar_hours WHERE hour=?", ((END - timedelta(days=14)).isoformat(),))
            result = context(db, check, sample, END)
            self.assertIsNone(result.weeklyDepartureC)
            self.assertIsNone(result.weeklyPct)
            db.execute("UPDATE radar_source SET fetched='broken' WHERE source='weather'")
            retain(db, sample, END)
            retain(db, [], END + timedelta(days=36))
            self.assertEqual(db.execute("SELECT COUNT(*) FROM radar_weather_hours").fetchone()[0], 0)
            db.execute("DROP TABLE radar_weather_hours")
            self.assertIsNone(context(db, check, sample, END))

    def test_departure_does_not_classify_weather_as_proof(self):
        lead = electricity(load_signal(series(6, -9, END), END))
        for change, expected in [(4, "替代解释"), (-4, "不一致"), (0, "待核对")]:
            item, = weather_check(lead, Digest(temperatures=readings(reports(change))), END)
            self.assertIn(expected, item.text)
            self.assertEqual(item.outcome, "mixed")
            self.assertNotIn("METAR", lead.packet.prompt())

    def test_single_download_after_sustained_load_and_append_only_context(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        store = ResearchStore()
        self.addCleanup(store.close)
        with store.connect() as db:
            change = policy(db).model_copy(update={"dailyCalls": 0})
            initial = {s.key: s.state for s in sources(db, END)}
            self.assertEqual(initial["weather"], "conditional")
        update_policy(store, change)
        signal = load_signal(series(6, 9, END), END)
        with store.connect() as db:
            _store(db, "grid", END, "ok", 4*HOUR, Digest(grid=signal))
        from backend.research_radar_feeds import NAMES
        self.enterContext(patch("backend.research_radar_feeds.NAMES", {"weather": NAMES["weather"]}))
        calls = []

        def serve(request):
            calls.append(str(request.url))
            return httpx.Response(200, content=json.dumps(reports(-3)).encode())
        tick(store, lambda: END, transport=httpx.MockTransport(serve))
        self.assertEqual(calls, [URL])
        with store.connect() as db:
            self.assertEqual(count(db, END, "data"), 1)
            doc = read_document(db, "weather", END)
            self.assertEqual(len(doc.temperatures), 120)
            key = electricity(signal).key()
            check, = followups(db, key)
            self.assertEqual(check.kind, "gridWeather")
            self.assertEqual(count(db, END, "model"), 0)
            self.assertFalse(db.execute("SELECT * FROM claude_research_call").fetchone())
        update_policy(store, change.model_copy(update={"dailyRequests": 0, "revision": self.revision(store)}))
        tick(store, lambda: END + HOUR, transport=httpx.MockTransport(serve))
        with store.connect() as db:
            self.assertEqual(followups(db, key), [check])
        self.assertEqual(calls, [URL])

    def revision(self, store):
        with store.connect() as db:
            return policy(db).revision

    @skipUnless(os.getenv("RICHMAN_TEST_METAR"), "optional official NOAA station sample")
    def test_official_weather(self):
        p = Path(os.environ["RICHMAN_TEST_METAR"])
        now = datetime.fromtimestamp(p.stat().st_mtime, UTC)
        sample = parse_weather(p.read_bytes(), now)
        result = compare(sample, max(r.end for r in sample) - 2 * HOUR, 6, now)
        self.assertGreaterEqual(len(result.stations), 3)
        self.assertTrue(all(-60 <= r.currentC <= 60 for r in result.stations))
