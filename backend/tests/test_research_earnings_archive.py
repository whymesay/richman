from datetime import date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

from backend.app import create_app
from backend.credentials import ApiCredential, CredentialStore
from backend.demo import DemoUsEquityProvider
from backend.research_earnings_source import MASSIVE_EARNINGS, MASSIVE_EARNINGS_DOCS, EarningsRecord
from backend.research_store import ResearchStore


ROOT = "/api/v1/research/earnings"
AAPL = "XNAS:AAPL"


def _report(name, day, **fields):
    return EarningsRecord.model_validate({
        "id": name, "instrumentId": AAPL, "symbol": "AAPL", "date": day, "scheduledTime": "16:15:00",
        "confirmed": True, "fiscalYear": 2026, "fiscalPeriod": "Q4", "currency": "USD", "epsMethod": "adj",
        "estimatedEps": 1.0, "source": MASSIVE_EARNINGS, "sourceUrl": MASSIVE_EARNINGS_DOCS, **fields,
    })


def _revision(record, at, **fields):
    return record.model_copy(update={"vendorUpdatedAt": datetime.fromisoformat(at), **fields})


class EarningsArchiveTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {
            "RICHMAN_DATA_MODE": "demo", "RICHMAN_POLYMARKET_MODE": "demo", "RICHMAN_RESEARCH_INSTRUMENTS": AAPL,
        }, clear=True))
        self.database = Path(self.enterContext(TemporaryDirectory())) / "research.sqlite3"
        CredentialStore(self.database).set("massive", ApiCredential("fixture-massive-key"))
        self.now = datetime.fromisoformat("2026-10-30T14:00:00Z")
        self.collect = self.enterContext(patch("backend.research_earnings_archive.collect_earnings"))

    def _client(self, *, demo=False):
        app = create_app(DemoUsEquityProvider(), research_store=ResearchStore(self.database))
        engine = app.state.research
        engine.now = lambda: self.now
        engine.earnings.demo = demo
        if not demo:
            demo_overview = engine.overview

            def fixture_prices(instrument):
                snapshot = demo_overview(instrument)
                return snapshot.model_copy(update={"marketMeta": snapshot.marketMeta.model_copy(update={"source": "fixture-prices"})})

            engine.overview = fixture_prices
        return TestClient(app)

    def _refresh(self, client, at, *rows, status="ok"):
        self.now = datetime.fromisoformat(at)
        self.collect.return_value = (list(rows), status)
        result = client.post(f"{ROOT}/refresh").raise_for_status().json()
        self.assertEqual(result["status"], status)
        return {row["id"]: row for row in result["rows"]}

    def _study(self, client, **extra):
        return client.get(f"{ROOT}/study", params={
            "instrument": AAPL, "splitDate": "2026-11-01", "horizon": 1, **extra,
        }).raise_for_status().json()

    def test_freezes_prior_new_york_day_estimates_and_first_matching_actual(self):
        report = _report("main", "2026-11-03")
        early_actual = report.model_copy(update={"id": "early", "actualEps": 9.9})
        basis_changed = _report("basis", "2026-11-05", fiscalYear=2027, fiscalPeriod="Q1")
        historical = _report("historical", "2026-10-22", fiscalPeriod="Q3", actualEps=0.7, vendorUpdatedAt="2026-10-22T21:10:00Z")
        projected = _report("projected", "2026-11-02", confirmed=False)
        with self._client() as client:
            initial = client.get(ROOT).raise_for_status().json()
            self.assertEqual((initial["status"], initial["checkedAt"], initial["rows"]), ("unavailable", None, []))
            rows = self._refresh(client, "2026-10-30T15:00:00Z", early_actual, basis_changed, historical, projected)
            self.assertNotIn("projected", rows)
            self.assertEqual((rows["early"]["actualEps"], rows["early"]["actualAvailableAt"], rows["early"]["estimateHistory"]),
                             (None, None, []))
            key, instruments, start, end = self.collect.call_args.args
            self.assertEqual((key, [row.id for row in instruments], start, end),
                             ("fixture-massive-key", [AAPL], date(2026, 10, 16), date(2026, 12, 14)))

            self._refresh(client, "2026-11-02T14:00:00Z", report, basis_changed)
            revised = report.model_copy(update={"estimatedEps": 1.2})
            self._refresh(client, "2026-11-03T02:30:00Z", revised, basis_changed)
            same_values = _revision(revised, "2026-11-03T03:00:00Z")
            rows = self._refresh(client, "2026-11-03T03:30:00Z", same_values, basis_changed)
            self.assertEqual([(item["capturedAt"], item["eps"]) for item in rows["main"]["estimateHistory"]],
                             [("2026-11-03T02:30:00Z", 1.2), ("2026-11-02T14:00:00Z", 1.0)])

            day_of = _revision(revised, "2026-11-03T13:50:00Z", estimatedEps=1.4)
            rows = self._refresh(client, "2026-11-03T14:00:00Z", day_of, basis_changed)
            self.assertEqual((rows["main"]["estimatedEps"], rows["main"]["estimate"]["eps"]), (1.4, 1.2))
            self.assertEqual(self._study(client)["candidateCount"], 1)

            actual = _revision(day_of, "2026-11-03T21:20:00Z", actualEps=1.6)
            self._refresh(client, "2026-11-03T21:25:00Z", actual, basis_changed)
            actual_revision = _revision(actual, "2026-11-04T19:00:00Z", actualEps=1.9)
            changed_actual = _revision(basis_changed, "2026-11-05T21:20:00Z", epsMethod="gaap", actualEps=0.8)
            rows = self._refresh(client, "2026-11-05T21:25:00Z", actual_revision, changed_actual)
            self.assertEqual((rows["main"]["actualEps"], rows["main"]["actualAvailableAt"]), (1.6, "2026-11-03T21:25:00Z"))
            self.assertAlmostEqual(rows["main"]["comparison"]["epsRevisionPct"], 20)
            self.assertAlmostEqual(rows["main"]["comparison"]["epsSurprisePct"], 100 / 3)
            self.assertIsNone(rows["main"]["comparison"]["revenueSurprisePct"])
            self.assertIsNone(rows["basis"]["comparison"]["epsSurprisePct"])
            self.assertEqual((rows["basis"]["epsMethod"], rows["basis"]["actualEps"], rows["basis"]["estimateHistory"]),
                             ("gaap", 0.8, []))

        self.now = datetime.fromisoformat("2026-11-09T22:00:00Z")
        with self._client() as restarted:
            study = self._study(restarted, start="2026-10-22", end="2026-11-05", feeBpsPerSide=25)
            self.assertEqual((study["source"], study["candidateCount"], study["feeBpsPerSide"]), ("fixture-prices", 3, 25))
            self.assertEqual((study["training"]["sampleCount"], study["holdout"]["sampleCount"]), (0, 1))
            self.assertEqual({item["eventId"]: item["reason"] for item in study["exclusions"]},
                             {"historical": "missing_estimate", "basis": "missing_estimate"})
            sample, = study["samples"]
            event = sample["event"]
            self.assertEqual((event["id"], event["actualEps"], event["estimateEps"], event["estimateCapturedAt"], sample["entryDate"]),
                             ("main", 1.6, 1.2, "2026-11-03T02:30:00Z", "2026-11-04"))

    def test_negative_estimates_and_zero_base_are_handled_per_metric(self):
        report = _report("loss", "2026-11-03", estimatedEps=-0.5, estimatedRevenue=0)
        with self._client() as client:
            self._refresh(client, "2026-11-02T13:00:00Z", report)
            revised = _revision(report, "2026-11-02T14:00:00Z", estimatedEps=-0.25, estimatedRevenue=100)
            self._refresh(client, "2026-11-02T15:00:00Z", revised)
            actual = _revision(revised, "2026-11-03T21:20:00Z", actualEps=-0.125, actualRevenue=80)
            row = self._refresh(client, "2026-11-03T21:25:00Z", actual)["loss"]
            self.assertEqual(row["comparison"], {
                "epsRevisionPct": 50, "epsSurprisePct": 50, "revenueRevisionPct": None, "revenueSurprisePct": -20,
            })

    def test_refresh_retains_confirmed_rows_on_failure_and_hides_removed_rows_on_success(self):
        upcoming = _report("confirmed", "2026-11-03")
        with self._client() as client:
            self.assertEqual(set(self._refresh(client, "2026-10-30T15:00:00Z", upcoming)), {"confirmed"})
            rows = self._refresh(client, "2026-10-30T16:00:00Z", status="rate_limited")
            self.assertEqual(set(rows), {"confirmed"})
            calendar = client.get(ROOT).raise_for_status().json()
            self.assertEqual((calendar["status"], calendar["checkedAt"]), ("rate_limited", "2026-10-30T16:00:00Z"))
            self.assertEqual(self._refresh(client, "2026-10-30T17:00:00Z"), {})
            reversed_dates = client.get(ROOT, params={"start": "2026-11-05", "end": "2026-11-03"})
            self.assertEqual((reversed_dates.status_code, reversed_dates.json()), (422, {"detail": "invalid_archive_date_range"}))

    def test_late_revenue_is_frozen_separately_from_the_original_eps_and_release(self):
        report = _report("late-revenue", "2026-11-03")
        actual = _revision(report, "2026-11-03T21:00:00Z", actualEps=1.6)
        received = _revision(actual, "2026-11-03T21:05:00Z", actualEps=None, actualRevenue=1_000_000_000)
        corrected = _revision(received, "2026-11-03T21:10:00Z", actualEps=1.9, actualRevenue=2_000_000_000)
        with self._client() as client:
            self._refresh(client, "2026-11-02T18:00:00Z", report)
            row = self._refresh(client, "2026-11-03T21:01:00Z", actual)[report.id]
            self.assertEqual((row["actualEps"], row["actualRevenue"]), (1.6, None))
            row = self._refresh(client, "2026-11-03T21:06:00Z", received)[report.id]
            self.assertEqual((row["actualEps"], row["actualRevenue"], row["actualAvailableAt"]),
                             (1.6, 1_000_000_000, "2026-11-03T21:01:00Z"))
            self._refresh(client, "2026-11-03T21:11:00Z", corrected)

        with self._client() as restarted:
            row, = restarted.get(ROOT).raise_for_status().json()["rows"]
            self.assertEqual((row["actualEps"], row["actualRevenue"]), (1.6, 1_000_000_000))
            moved = _revision(actual, "2026-11-04T19:30:00Z", date=date(2026, 11, 4))
            changed = _revision(actual, "2026-11-04T19:35:00Z", currency="EUR")
            for at, other in (("2026-11-04T19:31:00Z", moved), ("2026-11-04T19:36:00Z", changed)):
                row = self._refresh(restarted, at, other)[report.id]
                self.assertEqual((row["actualEps"], row["actualRevenue"], row["actualAvailableAt"]), (None, None, None))
            restored = _revision(report, "2026-11-04T21:05:00Z")
            row = self._refresh(restarted, "2026-11-04T21:06:00Z", restored)[report.id]
            self.assertEqual((row["actualEps"], row["actualRevenue"], row["actualAvailableAt"]),
                             (1.6, 1_000_000_000, "2026-11-03T21:01:00Z"))
            sample, = self._study(restarted)["samples"]
            self.assertEqual((sample["event"]["actualEps"], sample["entryDate"]), (1.6, "2026-11-04"))

    def test_revenue_can_arrive_first_without_backdating_eps_or_leaking_later_data(self):
        report = _report("revenue", "2026-11-03")
        revenue = _revision(report, "2026-11-03T21:00:00Z", actualRevenue=0)
        eps = _revision(report, "2026-11-03T21:05:00Z", actualEps=1.6, actualRevenue=10)
        with self._client() as client:
            row = self._refresh(client, "2026-11-03T21:01:00Z", revenue)[report.id]
            self.assertEqual((row["actualEps"], row["actualRevenue"], row["actualAvailableAt"]), (None, 0, None))
            row = self._refresh(client, "2026-11-03T21:06:00Z", eps)[report.id]
            self.assertEqual((row["actualEps"], row["actualRevenue"], row["actualAvailableAt"]),
                             (1.6, 0, "2026-11-03T21:06:00Z"))
            self.now = datetime.fromisoformat("2026-11-03T21:00:30Z")
            row, = client.get(ROOT).raise_for_status().json()["rows"]
            self.assertEqual((row["actualEps"], row["actualRevenue"]), (None, None))

    def test_existing_archive_keeps_original_actuals_after_adding_the_new_tables(self):
        report = _report("existing", "2026-11-03")
        original = _revision(report, "2026-11-03T21:00:00Z", actualEps=1.6, actualRevenue=1_000_000_000)
        revision = _revision(original, "2026-11-04T18:00:00Z", actualEps=1.9, actualRevenue=2_000_000_000)
        with self._client() as client:
            self._refresh(client, "2026-11-02T18:00:00Z", report)
            self._refresh(client, "2026-11-03T21:01:00Z", original)
        # Recreate the previous on-disk layout in this test's temporary database.
        with ResearchStore(self.database).connect() as db:
            db.execute("DROP TABLE earnings_early_eps")
            db.execute("DROP TABLE earnings_revenue")
        with self._client() as restarted:
            existing, = restarted.get(ROOT).raise_for_status().json()["rows"]
            updated = self._refresh(restarted, "2026-11-04T21:10:00Z", revision)[report.id]
            for row in (existing, updated):
                self.assertEqual((row["actualEps"], row["actualRevenue"], row["actualAvailableAt"], row["estimate"]["eps"]),
                                 (1.6, 1_000_000_000, "2026-11-03T21:01:00Z", 1.0))

    def test_stale_revisions_removals_and_undated_actuals_do_not_create_a_signal(self):
        first = _report("retraction", "2026-11-03", vendorUpdatedAt="2026-10-30T14:30:00Z")
        clears = _report("clears", "2026-11-04", vendorUpdatedAt="2026-10-30T14:30:00Z", fiscalPeriod="Q3")
        early = _report("early", "2026-11-04", vendorUpdatedAt="2026-10-30T14:30:00Z", fiscalPeriod="Q2", actualEps=1.3)
        with self._client() as client:
            self._refresh(client, "2026-10-30T15:00:00Z", first, clears, early)
            projected = _revision(first, "2026-11-02T18:00:00Z", confirmed=False)
            withdrawn = _revision(clears, "2026-11-02T18:00:00Z", estimatedEps=None)
            self.assertNotIn("retraction", self._refresh(client, "2026-11-02T18:30:00Z", projected, withdrawn, early))
            stale = self._refresh(client, "2026-11-03T18:30:00Z", first, clears, early)
            self.assertNotIn("retraction", stale)
            self.assertIsNone(stale["clears"]["estimate"]["eps"])
            early_changed = _revision(early, "2026-11-03T19:00:00Z", actualEps=None)
            rows = self._refresh(client, "2026-11-03T20:00:00Z", withdrawn, early_changed)
            self.assertEqual(rows["early"]["estimateHistory"], [])
            actual = _revision(clears, "2026-11-04T21:20:00Z", actualEps=1.5)
            rows = self._refresh(client, "2026-11-04T21:30:00Z", actual, early)
            self.assertIsNone(rows["early"]["actualAvailableAt"])
            self.assertEqual([(row["eventId"], row["reason"]) for row in self._study(client)["exclusions"]],
                             [("clears", "missing_estimate")])
            self.assertEqual(set(self._refresh(client, "2026-11-05T17:00:00Z")), {"clears"})

    def test_demo_provides_two_independent_partitions_without_contacting_vendor(self):
        self.now = datetime.fromisoformat("2026-12-02T22:00:00Z")
        with self._client(demo=True) as client:
            response = client.post(f"{ROOT}/refresh").raise_for_status().json()
            self.assertEqual(response["status"], "demo")
            result = self._study(client, splitDate="2026-06-30", horizon=5)
            self.assertEqual((result["source"], result["candidateCount"]), ("demo", 4))
            self.assertEqual((result["training"]["sampleCount"], result["holdout"]["sampleCount"]), (2, 2))
            self.assertTrue(all(sample["event"]["demo"] for sample in result["samples"]))
        self.collect.assert_not_called()

    def test_automatic_lifespan_captures_without_a_manual_refresh(self):
        app = create_app(DemoUsEquityProvider(), research_store=ResearchStore(self.database), research_automatic=True)
        engine = app.state.research
        engine.now = lambda: self.now
        engine.earnings.demo = False
        self.collect.return_value = ([_report("automatic", "2026-11-03")], "ok")
        finished = Event()
        refresh = engine.earnings.refresh

        def observe_refresh():
            refresh()
            finished.set()

        with (patch.object(engine, "_loop", new=AsyncMock()),
              patch.object(engine.earnings, "refresh", side_effect=observe_refresh), TestClient(app) as client):
            self.assertTrue(finished.wait(3))
            result, = client.get(ROOT).raise_for_status().json()["rows"]
            self.assertEqual((result["id"], result["estimate"]["eps"]), ("automatic", 1.0))

    def _confirmed_micron(self, report_date):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_RESEARCH_INSTRUMENTS": "XNAS:MU"}))
        credentials = CredentialStore(self.database)
        credentials.set("finnhub", ApiCredential("fixture-finnhub-key"))
        credentials.set("alpha_vantage", ApiCredential("fixture-alpha-key"))
        announcement = "https://investors.micron.com/news/press-release/2026/results-date/default.aspx"
        return _report("micron-issuer", report_date, instrumentId="XNAS:MU", symbol="MU", source="issuer",
                       sourceUrl=announcement, confirmationUrl=announcement, scheduledTime=None, estimatedEps=None, epsMethod=None)

    def test_issuer_reschedule_invalidates_free_quotes_and_alpha_waits_two_hours(self):
        issuer = self._confirmed_micron("2026-11-12")
        alpha_source, finn_source = "alpha_vantage:earnings", "finnhub:earnings"
        alpha = issuer.model_copy(update={"id": "alpha", "source": alpha_source, "estimatedEps": 1.1, "confirmed": False,
                                         "confirmationUrl": None, "fiscalYear": None, "fiscalPeriod": None,
                                         "fiscalDateEnding": date(2026, 9, 30)})
        finnhub = issuer.model_copy(update={"id": "finnhub", "source": finn_source, "estimatedEps": 1.25, "confirmed": False,
                                           "confirmationUrl": None, "epsMethod": "adj"})
        mismatch = finnhub.model_copy(update={"id": "wrong-day", "date": date(2026, 11, 13)})
        moved = issuer.model_copy(update={"date": date(2026, 11, 16)})
        with (
            patch("backend.research_earnings_archive.collect_issuer_earnings",
                  side_effect=[([issuer], {issuer.instrumentId}), ([moved], {issuer.instrumentId}), ([moved], {issuer.instrumentId})]),
            patch("backend.research_earnings_archive.collect_finnhub_earnings", return_value=([finnhub, mismatch], "ok")) as finn_feed,
            patch("backend.research_earnings_archive.collect_alpha_earnings",
                  side_effect=[([alpha], "ok"), ([alpha.model_copy(update={"date": moved.date})], "ok")]) as alpha_feed,
            self._client() as client,
        ):
            self.now = datetime.fromisoformat("2026-11-10T15:00:00Z")
            initial = client.post(f"{ROOT}/refresh").raise_for_status().json()
            quotes = {row["id"]: row for row in initial["rows"]}
            self.assertEqual(set(quotes), {"alpha", "finnhub"})
            self.assertEqual(quotes["finnhub"]["estimate"]["eps"], 1.25)
            self.assertTrue(all(row["confirmed"] and row["confirmationUrl"] == issuer.confirmationUrl for row in quotes.values()))

            self.now = datetime.fromisoformat("2026-11-10T16:59:00Z")
            rescheduled = client.post(f"{ROOT}/refresh").raise_for_status().json()
            row, = rescheduled["rows"]
            self.assertEqual((row["source"], row["date"]), ("issuer", "2026-11-16"))
            self.assertEqual((alpha_feed.call_count, finn_feed.call_count), (1, 2))
            self.assertEqual({check["source"]: check["checkedAt"] for check in rescheduled["sources"]}[alpha_source],
                             "2026-11-10T15:00:00Z")
            self.now = datetime.fromisoformat("2026-11-13T14:00:00Z")
            archived_calendar = client.get(ROOT).raise_for_status().json()
            self.assertEqual([row["date"] for row in archived_calendar["rows"]], ["2026-11-16"])

            self.now = datetime.fromisoformat("2026-11-10T17:00:00Z")
            checked = client.post(f"{ROOT}/refresh").raise_for_status().json()
            row, = checked["rows"]
            self.assertEqual((row["source"], row["date"], row["estimate"]["eps"]), (alpha_source, "2026-11-16", 1.1))
            self.assertEqual(alpha_feed.call_count, 2)
        self.collect.assert_not_called()

    def test_finnhub_freezes_first_actual_and_pairs_only_the_pre_release_estimate(self):
        issuer = self._confirmed_micron("2026-11-03")
        finnhub = issuer.model_copy(update={"id": "finnhub", "source": "finnhub:earnings", "estimatedEps": 1.25,
                                           "confirmed": False, "confirmationUrl": None, "epsMethod": "adj"})
        day_of = finnhub.model_copy(update={"estimatedEps": 1.75})
        actual = day_of.model_copy(update={"actualEps": 1.6})
        corrected = actual.model_copy(update={"actualEps": 1.9})
        alpha = issuer.model_copy(update={"id": "alpha", "source": "alpha_vantage:earnings", "estimatedEps": 1.1,
                                         "confirmed": False, "confirmationUrl": None, "fiscalYear": None, "fiscalPeriod": None,
                                         "fiscalDateEnding": date(2026, 9, 30)})
        with (
            patch("backend.research_earnings_archive.collect_issuer_earnings", return_value=([issuer], {issuer.instrumentId})),
            patch("backend.research_earnings_archive.collect_finnhub_earnings",
                  side_effect=[([finnhub], "ok"), ([day_of], "ok"), ([actual], "ok"), ([corrected], "ok")]),
            patch("backend.research_earnings_archive.collect_alpha_earnings", return_value=([alpha], "ok")),
            self._client() as client,
        ):
            for at in ("2026-11-02T18:00:00Z", "2026-11-03T14:00:00Z", "2026-11-03T21:25:00Z", "2026-11-04T22:00:00Z"):
                self.now = datetime.fromisoformat(at)
                rows = client.post(f"{ROOT}/refresh").raise_for_status().json()["rows"]
            by_id = {row["id"]: row for row in rows}
            self.assertEqual(set(by_id), {"alpha", "finnhub"})
            self.assertEqual((by_id["finnhub"]["actualEps"], by_id["finnhub"]["actualAvailableAt"], by_id["finnhub"]["vendorUpdatedAt"]),
                             (1.6, "2026-11-03T21:25:00Z", None))
            self.assertIsNone(by_id["alpha"]["actualAvailableAt"])

            result = self._study(client, instrument=issuer.instrumentId)
            self.assertEqual((result["candidateCount"], result["holdout"]["sampleCount"], result["exclusions"]), (1, 1, []))
            sample, = result["samples"]
            event = sample["event"]
            self.assertEqual((event["id"], event["actualEps"], event["estimateEps"], event["estimateCapturedAt"], sample["entryDate"]),
                             ("finnhub", 1.6, 1.25, "2026-11-02T18:00:00Z", "2026-11-04"))
        self.collect.assert_not_called()

    def test_finnhub_early_eps_cannot_reappear_as_a_new_result_after_gaps_or_rescheduling(self):
        issuer = self._confirmed_micron("2026-11-03")
        finnhub = issuer.model_copy(update={"id": "finnhub", "source": "finnhub:earnings", "estimatedEps": 1.25,
                                           "confirmed": False, "confirmationUrl": None, "epsMethod": "adj"})
        with (
            patch("backend.research_earnings_archive.collect_issuer_earnings") as announcement,
            patch("backend.research_earnings_archive.collect_finnhub_earnings") as feed,
            patch("backend.research_earnings_archive.collect_alpha_earnings", return_value=([], "ok")),
        ):
            def refresh(client, at, eps, day=issuer.date):
                self.now = datetime.fromisoformat(at)
                announcement.return_value = ([issuer.model_copy(update={"date": day})], {issuer.instrumentId})
                feed.return_value = ([finnhub.model_copy(update={"actualEps": eps, "date": day})], "ok")
                row, = client.post(f"{ROOT}/refresh").raise_for_status().json()["rows"]
                return row

            with self._client() as client:
                refresh(client, "2026-11-01T18:00:00Z", None)
                refresh(client, "2026-11-02T17:00:00Z", 1.88)
                refresh(client, "2026-11-02T18:00:00Z", 1.89)
                refresh(client, "2026-11-02T19:00:00Z", None)

            with self._client() as restarted:
                first = refresh(restarted, "2026-11-03T21:00:00Z", 1.88)
                self.assertEqual((first["actualEps"], first["actualAvailableAt"]), (None, None))
                self.assertEqual(self._study(restarted, instrument=issuer.instrumentId)["candidateCount"], 0)
                moved = date(2026, 11, 4)
                refresh(restarted, "2026-11-03T21:10:00Z", None, moved)
                second = refresh(restarted, "2026-11-04T21:20:00Z", 1.89, moved)
                self.assertEqual((second["actualEps"], second["actualAvailableAt"]), (None, None))
                refresh(restarted, "2026-11-04T21:25:00Z", 1.6, moved)
                final = refresh(restarted, "2026-11-05T22:00:00Z", 1.9, moved)
                self.assertEqual((final["actualEps"], final["actualAvailableAt"]), (1.6, "2026-11-04T21:25:00Z"))
                sample, = self._study(restarted, instrument=issuer.instrumentId)["samples"]
                self.assertEqual((sample["event"]["actualEps"], sample["event"]["estimateEps"], sample["entryDate"]),
                                 (1.6, 1.25, "2026-11-05"))
