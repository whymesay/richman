import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.research_cpi_sources import parse_release
from backend.research_macro_events import Release, Snapshot, Value
from backend.research_store import ResearchStore
from backend.tests.test_research_macro_sources import ARCHIVE, NOVEMBER, report

ROOT = "/api/v1/research"
NOW = datetime(2026, 12, 12, tzinfo=UTC)
T = datetime(2026, 12, 10, 13, 30, tzinfo=UTC)


def snapshot(event, value, known, *, captured=NOW, provider="manual_verified", kind="consensus"):
    return Snapshot(
        release_id=event.id, provider=provider, metric="headline_mom", kind=kind, value_pp=Decimal(value),
        source_url="https://example.org/survey", time_precision="instant", known_at=known, published_at=known,
        captured_at=captured, quality="verified_archive", raw_hash=sha256(f"{value}-{known}".encode()).hexdigest(),
        evidence_note="Synthetic survey fixture",
    )


class CpiReplayTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_POLYMARKET_MODE": "demo"}, clear=True))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "research.sqlite3"
        self.store = ResearchStore(self.path)
        self.app = create_app(research_store=self.store)
        self.engine = self.app.state.research
        self.engine.now = lambda: NOW
        self.client = self.enterContext(TestClient(self.app))
        self.release = parse_release(report(), NOVEMBER)

    def study(self, **options):
        return self.client.post(f"{ROOT}/lab/cpi-study", json=options or None).raise_for_status().json()

    def test_empty_demo_settings_post_no_body_and_stable_validation(self):
        with patch("backend.research_sources._client", side_effect=AssertionError("offline")), \
             patch("backend.research_cpi_prices.AsyncClient", side_effect=AssertionError("offline")):
            settings = self.client.get(f"{ROOT}/settings").raise_for_status().json()
            self.assertEqual(settings["cpiProviders"], [])
            self.assertEqual([e["status"] for e in settings["cpiStudySources"]], ["empty"] * 4)
            response = self.client.post(f"{ROOT}/lab/cpi-sync").raise_for_status().json()
            self.assertEqual(response["status"], "offline")
            result = self.study()
            self.assertEqual((result["mode"], result["expectedSamples"]), ("strict_archive", 0))
            self.assertEqual(result["summaries"][0]["nReady"], 0)
            self.assertIsNone(result["summaries"][0]["medianExcessReturnRatio"])
            self.assertIsNone(result["summaries"][0]["winRate"])
        for options in ({"asOf": "2026-12-10T13:29:59"}, {"asOf": "2027-01-01T00:00:00Z"},
                        {"asOf": 10}, {"startMonth": "2026-00"}, {"endMonth": "2023-10"},
                        {"startMonth": "2000-01"}, {"metric": "cpi"}, {"mode": "other"}, {"provider": ""},
                        {"file": "/path/to/local-data"}, {"endMonth": "2026-11-30"}):
            with self.subTest(options=options):
                response = self.client.post(f"{ROOT}/lab/cpi-study", json=options)
                self.assertEqual((response.status_code, response.json()), (422, {"detail": "invalid_cpi_study"}))
        self.assertEqual(self.study(rolling36=True, endMonth="2026-11")["startMonth"], "2023-12")

    def test_only_visible_announcements_latest_pre_release_and_no_backfilled_operated_features(self):
        event = self.release
        self.store.save_cpi_release(event, NOW)
        for minute, value in [(-30, "-0.3"), (-1, "-0.2"), (0, "-0.1"), (1, "0.5")]:
            self.store.save_cpi_snapshot(snapshot(event, value, T + timedelta(minutes=minute)))
        self.store.save_cpi_snapshot(snapshot(event, "1.2", T - timedelta(seconds=2), kind="nowcast"))
        self.assertEqual(self.study(asOf="2026-12-10T08:29:59-05:00")["samples"], [])
        data = self.study(asOf=T.isoformat())
        self.assertEqual((data["expectedSamples"], data["coverage"]["nEligible"]), (1, 1))
        one, = data["samples"]
        self.assertEqual((one["actual"]["valuePp"], one["expectation"]["valuePp"], one["surprisePp"],
                          one["surpriseClass"]), (-0.1, -0.2, 0.1, "hot"))
        self.assertEqual(one["expectation"]["capturedAt"], "2026-12-12T00:00:00Z")
        self.assertEqual([w["status"] for w in one["windows"]], ["pending"] * 3)
        self.assertFalse(one["returns"])
        self.assertEqual([s["nPending"] for s in data["groupSummaries"][0]["summaries"]], [1, 1, 1])
        self.assertEqual(self.study(mode="as_operated", asOf=T.isoformat())["samples"], [])
        local = self.study(mode="as_operated")["samples"][0]
        self.assertIsNone(local["actual"])
        self.assertIsNone(local["expectation"])
        self.assertIsNone(local["surprisePp"])
        self.assertEqual(self.study(expectationKind="nowcast")["samples"][0]["surpriseClass"], "cool")
        self.assertEqual(self.client.get(f"{ROOT}/settings").json()["cpiProviders"], ["manual_verified"])

    def test_confirmed_release_without_comparable_mom_remains_in_the_population(self):
        self.store.save_cpi_release(Release(
            reference_month="2025-10", status="not_published", source_url="https://www.bls.gov/bls/news-release/cpi.htm",
            content_hash="gap",
        ), NOW)
        self.store.save_cpi_release(parse_release(report(
            "November 2025", "8:30 a.m. (ET) Thursday, December 18, 2025", "USDL-25-1584", "- 2.7", "- 2.6",
            note="2 months from September 2025 to November 2025",
        ), ARCHIVE + "12182025.htm"), NOW)
        self.store.save_cpi_release(parse_release(report(embargo="Thursday, December 10, 2026"), NOVEMBER), NOW)
        self.store.save_cpi_release(Release(reference_month="2026-12", status="scheduled", source_url=NOVEMBER,
                                            scheduled_at=datetime(2027, 1, 13, 13, 30, tzinfo=UTC), content_hash="plan"), NOW)
        result = self.study()
        self.assertEqual(result["expectedSamples"], 1)
        self.assertEqual([s["reason"] for s in result["excludedReleases"]], ["not_published", "unknown_release_time"])
        self.assertEqual([s["referenceMonth"] for s in result["pendingReleases"]], ["2026-12"])
        self.assertEqual(result["coverage"]["nActual"], 0)
        self.assertEqual(result["samples"][0]["missingReason"], "non_comparable_two_month_change")
        self.assertEqual(self.study(metric="core_yoy")["samples"][0]["actual"]["valuePp"], 2.6)

    def test_august_first_print_is_immutable_across_revision_conflict_restart_and_reordered_backfill(self):
        original = parse_release(report(
            "August 2025", "8:30 a.m. (ET) Thursday, September 11, 2025", "USDL-25-1356", "0.4 2.9", "0.3 3.1",
        ), ARCHIVE + "09112025.htm")
        later = parse_release(report(
            "January 2026", "8:30 a.m. (ET) Friday, February 13, 2026", "USDL-26-0186",
            "0.2 0.3 0.3 - - 0.3 0.2 2.4", "0.3 0.3 0.2 - - 0.2 0.3 2.5",
            ("Jul. 2025", "Aug. 2025", "Sep. 2025", "Oct. 2025", "Nov. 2025", "Dec. 2025"),
        ), ARCHIVE + "02132026.htm")
        self.store.save_cpi_release(original, NOW)
        for minute, value in [(-30, "0.2"), (-1, "0.3"), (0, "0.4"), (1, "0.5")]:
            self.store.save_cpi_snapshot(snapshot(original, value, original.released_at + timedelta(minutes=minute)))
        baseline = self.study(asOf="2025-09-11T12:30:00Z")["samples"]
        self.assertEqual(baseline[0]["surprisePp"], 0.1)
        for _ in range(2):
            self.store.save_cpi_release(later, NOW)
            self.store.save_cpi_release(original, NOW)
        conflict = original.values[0].model_copy(update={"value_pp": Decimal("0.9"), "content_hash": "new"})
        self.store.save_cpi_release(original.model_copy(update={"values": [conflict], "content_hash": "new"}), NOW)
        self.assertEqual(self.study(asOf="2025-09-11T12:30:00Z")["samples"], baseline)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM macro_value_conflict").fetchone(), (1,))
            self.assertEqual(db.execute("SELECT count(*) FROM macro_release_version").fetchone(), (3,))
        with TestClient(create_app(research_store=ResearchStore(self.path))) as client:
            client.app.state.research.now = lambda: NOW
            sample = client.post(f"{ROOT}/lab/cpi-study", json={"endMonth": "2025-08"}).json()["samples"][0]
            self.assertEqual((sample["actual"]["valuePp"], sample["surprisePp"]), (0.4, 0.1))
            revision, = sample["revisions"]
            self.assertEqual((revision["valuePp"], revision["sourceUrl"], revision["publishedAt"]),
                             (0.3, later.source_url, "2026-02-13T13:30:00Z"))
        reverse = ResearchStore()
        self.addCleanup(reverse.close)
        reverse.save_cpi_release(later, NOW)
        reverse.save_cpi_release(original, NOW)
        values = [v for v in reverse.cpi_releases()[0].values if v.metric == "headline_mom"]
        self.assertEqual([v.value_pp for v in values], [Decimal("0.4"), Decimal("0.3")])

    def test_horizon_denominators_and_future_invariance_through_public_route(self):
        prices = {"SOXX": {}, "QQQ": {}}
        for i, (month, day, d0, d1) in enumerate((
            ("2026-09", 6, 101, 99), ("2026-10", 8, 99, 102), ("2026-11", 10, 103, None),
        )):
            at = T.replace(day=day if i else 4)
            event = self.release.model_copy(update={
                "reference_month": month, "released_at": at, "known_at": at,
                "values": [Value(metric="headline_mom", value_pp=Decimal("0.4"), known_at=at,
                                 content_hash=month, source_url=NOVEMBER)],
            })
            self.store.save_cpi_release(event, at)
            self.store.save_cpi_snapshot(snapshot(event, "0.3", at - timedelta(minutes=1), captured=at - timedelta(seconds=1)))
            base, target, following = [(3, 4, 7), (7, 8, 9), (9, 10, 11)][i]
            for n, move in [(base, 100), (target, d0), (following, d1)]:
                if move is not None:
                    key = f"2026-12-{n:02d}"
                    prices["SOXX"].setdefault(key, str(move))
                    prices["QQQ"][key] = "100"
        with self.store.connect() as db:
            for symbol, quotes in prices.items():
                db.execute("INSERT INTO cpi_quote_batch VALUES (?,?,?)", (symbol, NOW.isoformat(), json.dumps(quotes)))
        result = self.study(mode="as_operated")
        self.assertEqual(result["coverage"]["nEligible"], 3)
        self.assertEqual((result["priceBasis"], result["studyType"]), ("historical_adjusted_event_study", "event_reaction"))
        d0, d1, d5 = result["summaries"]
        self.assertEqual([(s["wins"], s["nReady"]) for s in (d0, d1, d5)], [(2, 3), (1, 2), (0, 0)])
        self.assertEqual([s["winRate"] for s in (d0, d1, d5)], [2 / 3, 0.5, None])
        self.assertEqual((d1["nMissingQuote"], d5["nPending"], d5["nMissingQuote"]), (1, 2, 1))
        self.assertAlmostEqual(d0["winRateLow"], 0.20766, places=4)
        self.assertEqual(result["missingQuoteMonths"], ["2026-09", "2026-11"])
        self.assertTrue(all(s["winRate"] is None for s in self.study(mode="exploratory")["summaries"]))
        self.store.save_cpi_snapshot(snapshot(event, "9.9", NOW + timedelta(days=1), captured=NOW + timedelta(days=1)))
        self.store.save_cpi_release(self.release.model_copy(update={
            "reference_month": "2026-12", "released_at": NOW + timedelta(days=20), "known_at": NOW + timedelta(days=20),
        }), NOW + timedelta(days=20))
        self.assertEqual(self.study(mode="as_operated"), result)

    def test_automatic_loop_only_for_live_and_enabled_and_no_network_on_settings(self):
        for enabled, offline in [(False, False), (True, True), (True, False)]:
            app = create_app(research_automatic=enabled)
            engine = app.state.research
            engine.cpi_sync.offline = offline
            signal = Event()
            with patch.object(engine, "_loop", AsyncMock()), patch.object(engine.cpi_sync, "run", side_effect=signal.set):
                with TestClient(app) as client:
                    self.assertEqual(client.get(f"{ROOT}/settings").status_code, 200)
                    self.assertEqual(signal.wait(1 if enabled and not offline else 0.05), enabled and not offline)

    def test_stability_comparison_only_uses_earlier_mature_labels(self):
        from backend.research_cpi import CpiSample, _summaries

        samples = []
        for i in range(12):
            at = T - timedelta(days=11-i)
            samples.append(CpiSample(
                referenceMonth=f"2025-{i + 1:02d}", releasedAt=at, url=NOVEMBER, calendarNotes=[],
                actual=None, expectation=None, revisions=[], vintage=None, surprisePp=None, surpriseClass=None,
                missingReason="missing_actual", sessionDates=[],
                windows=[dict(horizon=0, baseDate=at.date() - timedelta(days=1),
                              targetDate=(at + timedelta(days=1 if i == 9 else 0)).date(), status="ready",
                              reason=None, quoteEvidence=[])],
                returns=[dict(horizon=0, soxxReturnRatio=i / 100, qqqReturnRatio=0, excessReturnRatio=i / 100)],
            ))
        before = _summaries(samples[:11], "strict_archive")[0].walkForward
        self.assertEqual((before.nEvaluated, before.meanAbsoluteErrorRatio), (0, None))
        result = _summaries(samples, "strict_archive")[0].walkForward
        self.assertEqual(result.nEvaluated, 1)
        self.assertAlmostEqual(result.meanAbsoluteErrorRatio, 0.06)
        for mode in ("as_operated", "exploratory"):
            self.assertIsNone(_summaries(samples, mode)[0].walkForward)

    def test_calendar_note_requires_an_already_archived_report_and_excludes_cpi_itself(self):
        self.store.save_cpi_release(self.release, NOW)
        with self.store.connect() as db:
            for index, delta in enumerate((-10, -5, 1)):
                completed = T + timedelta(minutes=delta)
                created = (completed - timedelta(minutes=2)).isoformat(timespec="microseconds")
                entries = [dict(id=str(i), date="2026-12-10", title=name, source="calendar", url=NOVEMBER)
                           for i, name in enumerate(("Consumer Price Index", f"Other event {index}"))]
                db.execute("INSERT INTO research_run VALUES (?,null,?,'completed',?)",
                           (str(index), created, json.dumps({"completedAt": completed.isoformat()})))
                db.execute("INSERT INTO research_report VALUES (?,'intraday',?,'{}',?)",
                           (str(index), created, json.dumps({"calendar": entries})))
        note, = self.study()["samples"][0]["calendarNotes"]
        self.assertEqual((note["title"], note["reportId"], note["archivedAt"]),
                         ("Other event 1", "1", "2026-12-10T13:25:00Z"))
