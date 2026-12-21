from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from backend.research_cpi_sources import CURRENT, ICS, Discovery, parse_release
from backend.research_macro_archive import timestamp
from backend.research_macro_events import METRICS, Release, Value
from backend.research_macro_sync import CpiSync, ExpectationObservation
from backend.research_sources import ResearchSources
from backend.research_store import ResearchStore
from backend.tests.test_research_macro_sources import ARCHIVE, NOVEMBER, report

RELEASE = datetime(2026, 12, 10, 13, 30, tzinfo=UTC)
NOW = datetime(2026, 12, 12, tzinfo=UTC)


def plan(at=RELEASE, month="2026-11", status="scheduled"):
    return Release(reference_month=month, status=status, scheduled_at=at, event_date=at.date(),
                   source_url=ICS, content_hash=str(at) + status, time_precision="instant")


def vintages(source, event):
    return [Value(metric=m, value_pp=Decimal("0.1"), value_kind="vintage_derived",
                  vintage_date=event.released_at.date(), source="fred:cpi",
                  source_url="https://alfred.stlouisfed.org", content_hash="hash") for m in METRICS]


class Provider:
    name = "authorized_test"
    authorized = True

    def observe(self, event):
        return [ExpectationObservation(
            reference_month=event.reference_month, kind="consensus", metric="headline_mom", value_pp="0.2",
            source_url="https://calendar.example/forecasts", raw_hash="a" * 64, evidence_note="survey median",
        )]


class CpiSyncTest(TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.path = Path(temp) / "research.sqlite"
        self.store = ResearchStore(self.path)
        self.addCleanup(self.store.close)
        self.now = NOW
        self.source = ResearchSources.from_settings(config={}, fred_key="original")
        self.sync = self.service()
        self.discover = self.enterContext(patch("backend.research_macro_sync.discover",
                                               return_value=Discovery([], [NOVEMBER, CURRENT], [])))
        self.fetch = self.enterContext(patch("backend.research_macro_sync.fetch_release",
                                            side_effect=lambda source, url: parse_release(report(), url)))
        self.verify = self.enterContext(patch("backend.research_macro_sync.verify_vintage", side_effect=vintages))

    def service(self, store=None, offline=False, provider=None):
        return CpiSync(store or self.store, lambda: self.source, lambda: self.now, offline=offline, provider=provider)

    def run_sync(self, **kwargs):
        return self.sync.run(start_month="2026-11", **kwargs)

    def test_cold_start_idempotent_restart_and_new_credentials(self):
        self.assertEqual([state.status for state in self.sync.statuses()], ["empty"] * 4)
        self.discover.assert_not_called()
        self.assertEqual(self.run_sync(), "synced")
        first = self.store.cpi_releases()[0]
        self.assertEqual((first.reference_month, first.released_at), ("2026-11", RELEASE))
        self.assertEqual([v.value_pp for v in first.values if v.value_kind == "initial"],
                         [Decimal("-0.1"), Decimal("3.7"), Decimal("0.2"), Decimal("2.9")])
        bls, alfred, *_ = self.sync.statuses()
        self.assertEqual((bls.through, bls.fetchedAt, bls.pendingDue), (RELEASE, NOW, 0))
        self.assertEqual((bls.status, alfred.status), ("fresh", "fresh"))
        self.assertEqual((bls.coverageStart, bls.coverageEnd), ("2026-11", "2026-11"))
        self.assertEqual(self.run_sync(manual=True), "throttled")
        second_store = ResearchStore(self.path)
        self.addCleanup(second_store.close)
        self.sync = self.service(second_store)
        self.assertEqual(self.run_sync(), "throttled")
        self.assertEqual(self.discover.call_count, 1)
        self.source = ResearchSources.from_settings(config={}, fred_key="replaced")
        self.now += timedelta(days=1)
        self.assertEqual(self.sync.statuses()[0].status, "stale")
        self.assertEqual(self.run_sync(), "synced")
        self.assertIs(self.discover.call_args.args[0], self.source)
        self.assertIs(self.verify.call_args.args[0], self.source)
        self.assertNotIn("replaced", repr(self.sync.statuses()))
        self.assertEqual(second_store.cpi_releases()[0], first)
        with second_store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM macro_release_version").fetchone()[0], 2)

    def test_no_early_release_even_if_upstream_returns_it_and_dynamic_next_month(self):
        self.now = RELEASE - timedelta(seconds=1)
        self.discover.return_value = Discovery([plan()], [NOVEMBER, CURRENT], [])
        self.run_sync()
        self.assertEqual(self.store.cpi_releases()[0].status, "scheduled")
        self.assertFalse(self.store.cpi_releases()[0].values)
        self.assertEqual([call.args[1] for call in self.fetch.call_args_list], [CURRENT])
        self.verify.assert_not_called()
        self.assertEqual(self.sync.statuses()[0].nextAttemptAt, RELEASE + timedelta(minutes=5))
        self.now = RELEASE + timedelta(minutes=5)
        self.assertEqual(self.run_sync(), "synced")
        self.assertEqual(self.store.cpi_releases()[0].status, "released")
        future = datetime(2027, 1, 13, 13, 30, tzinfo=UTC)
        self.discover.return_value = Discovery([plan(future, "2026-12")], [CURRENT], [])
        self.fetch.side_effect = lambda source, url: parse_release(
            report("December 2026", "8:30 a.m. (ET) Wednesday, January 13, 2027", "USDL-27-0001"), url,
        )
        self.now = future - timedelta(minutes=10)
        self.run_sync()
        self.assertEqual(self.store.cpi_releases()[-1].status, "scheduled")
        self.now = future + timedelta(minutes=6)
        self.run_sync()
        self.assertEqual(self.store.cpi_releases()[-1].released_at, future)

    def test_failure_retains_cache_through_and_retries_without_network_in_settings(self):
        self.fetch.side_effect = ValueError("upstream should never be echoed")
        self.run_sync()
        status = self.sync.statuses()[0]
        self.assertEqual((status.status, status.fetchedAt, status.through), ("unavailable", None, None))
        self.assertEqual(status.nextAttemptAt, NOW + timedelta(minutes=15))
        self.assertEqual(self.run_sync(), "throttled")
        self.now = status.nextAttemptAt
        self.run_sync()
        self.assertEqual(self.sync.statuses()[0].nextAttemptAt, self.now + timedelta(minutes=30))
        self.now += timedelta(minutes=30)
        self.fetch.side_effect = lambda source, url: parse_release(report(), url)
        self.run_sync()
        last_success = self.now
        self.now += timedelta(days=1)
        self.fetch.side_effect = ValueError("upstream should never be echoed")
        self.verify.side_effect = lambda *args: []
        self.run_sync()
        bls, alfred, *_ = self.sync.statuses()
        for status in (bls, alfred):
            self.assertEqual((status.status, status.through, status.fetchedAt), ("stale", RELEASE, last_success))
            self.assertEqual(status.lastAttemptAt, self.now)
            self.assertNotIn("upstream", str(status))
        self.assertEqual(self.discover.call_count, 4)

    def test_empty_missing_history_and_recent_refresh_range(self):
        self.discover.return_value = Discovery([], [], [])
        self.sync.run()
        self.assertEqual(self.sync.statuses()[0].status, "empty")
        self.now += timedelta(days=1)
        self.discover.return_value = Discovery([], [CURRENT], ["fred_calendar_unavailable"])
        self.sync.run()
        self.assertEqual(self.sync.statuses()[0].status, "stale")
        self.assertGreater(self.sync.statuses()[0].pendingDue, 0)
        self.now += timedelta(minutes=2)
        self.run_sync(manual=True)
        self.assertEqual(self.sync.statuses()[0].status, "fresh")
        self.assertEqual(self.discover.call_args.args[1], date(2026, 11, 1))
        # A pre-existing archive with no holes needs only its recent history rechecked.
        self.now += timedelta(days=1)
        self.store.save_cpi_release(plan(month="2026-08", status="cancelled"), self.now)
        self.store.save_cpi_release(plan(month="2026-09", status="cancelled"), self.now)
        self.store.save_cpi_release(plan(month="2026-10", status="cancelled"), self.now)
        self.sync.run(start_month="2026-08")
        self.assertEqual(self.discover.call_args.args[1], date(2026, 9, 14))

    def test_reschedule_cancel_restore_and_grace_are_not_publications(self):
        self.now = RELEASE - timedelta(days=3)
        delayed = RELEASE + timedelta(days=1)
        for event in (plan(), plan(delayed), plan(delayed, status="cancelled"), plan(delayed)):
            self.discover.return_value = Discovery([event], [], [])
            self.run_sync(manual=True)
            self.now += timedelta(minutes=2)
        self.assertEqual(len(self.store.cpi_releases()), 1)
        self.assertEqual(self.store.cpi_releases()[0].scheduled_at, delayed)
        with self.store.connect() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM macro_release_version").fetchone()[0], 4)
        self.now = delayed + timedelta(minutes=5)
        self.run_sync()
        self.assertEqual(self.sync.statuses()[0].pendingDue, 0)
        self.now = delayed + timedelta(minutes=31)
        self.assertEqual(self.sync.statuses()[0].pendingDue, 1)
        self.assertNotEqual(self.sync.statuses()[0].status, "fresh")
        self.assertIsNone(self.sync.statuses()[0].through)

    def test_offline_read_only_single_flight_and_lease_recovery(self):
        self.assertEqual(self.service(offline=True).run(manual=True), "offline")
        with self.store.connect() as db:
            db.execute("INSERT INTO cpi_lease VALUES('cpi', 'other', ?)", (timestamp(self.now + timedelta(minutes=1)),))
        self.assertEqual(self.run_sync(), "busy")
        read_only = ResearchStore(self.path, read_only=True)
        self.assertEqual(self.service(read_only).run(), "offline")
        self.discover.assert_not_called()
        self.now += timedelta(minutes=1)
        def check_lock(*_):
            self.assertEqual(self.run_sync(), "busy")
            self.assertEqual(self.service().run(), "busy")
            # No writer transaction held across the HTTP callback.
            with self.store.connect() as db:
                db.execute("BEGIN IMMEDIATE")
            return Discovery([], [CURRENT], [])
        self.discover.side_effect = check_lock
        self.assertEqual(self.run_sync(), "synced")

    def test_expectation_provider_only_when_authorized_and_before_receipt_cutoff(self):
        self.now = RELEASE - timedelta(minutes=29)
        provider = Provider()
        provider.authorized = False
        self.sync = self.service(provider=provider)
        self.discover.return_value = Discovery([plan()], [], [])
        self.run_sync()
        self.assertEqual(self.store.cpi_snapshots(plan().id), [])
        provider.authorized = True
        self.run_sync()
        row, = self.store.cpi_snapshots(plan().id)
        self.assertEqual((row.quality, row.captured_at, row.known_at), ("live_pre_release", self.now, self.now))
        self.assertEqual(self.run_sync(), "throttled")
        self.now = RELEASE - timedelta(minutes=1)
        def late(event):
            self.now = RELEASE
            return [Provider().observe(event)[0].model_copy(update={"raw_hash": "b" * 64})]
        provider.observe = late
        self.run_sync()
        self.assertEqual(self.store.cpi_snapshots(plan().id), [row])
        self.assertEqual(self.sync.statuses()[-1].errorCode, "expectation_unavailable")
        self.assertEqual(self.discover.call_count, 1)

    def test_budget_exhaustion_reschedules_without_duplicate_full_scan(self):
        self.discover.return_value = Discovery([], [ARCHIVE + "12102026.htm", CURRENT], [])
        with patch("backend.research_macro_sync.monotonic", return_value=float("inf")):
            self.run_sync()
        self.fetch.assert_not_called()
        self.assertEqual(self.sync.statuses()[0].errorCode, "bls_backfill_pending")
        self.now += timedelta(minutes=1)
        self.assertEqual(self.run_sync(), "synced")
        self.assertEqual(self.sync.statuses()[0].status, "fresh")

    def test_repeated_ics_history_and_older_sequence_do_not_undo_cancellation(self):
        self.now = RELEASE - timedelta(days=1)
        original = plan().model_copy(update={"evidence": '{"UID":"a","SEQUENCE":"1"}'})
        delayed = plan(RELEASE + timedelta(days=1)).model_copy(update={"evidence": '{"UID":"a","SEQUENCE":"2"}'})
        cancelled = plan(delayed.scheduled_at, status="cancelled").model_copy(
            update={"evidence": '{"UID":"a","SEQUENCE":"3"}'})
        restored = plan(delayed.scheduled_at).model_copy(
            update={"evidence": '{"UID":"a","SEQUENCE":"4"}', "content_hash": "restored"})
        for events, count, expected in (
            ([original, delayed, cancelled], 3, "cancelled"),
            ([original, delayed, cancelled], 3, "cancelled"),
            ([original, delayed], 3, "cancelled"),
            ([original, delayed, cancelled, restored], 4, "scheduled"),
        ):
            self.discover.return_value = Discovery(events, [], [])
            self.run_sync(manual=True)
            with self.store.connect() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM macro_release_version").fetchone()[0], count)
            self.assertEqual(self.store.cpi_releases()[0].status, expected)
            self.now += timedelta(minutes=2)

    def test_old_archive_success_cannot_mask_missing_current_edition_and_calendars(self):
        url = ARCHIVE + "11102026.htm"
        older = parse_release(report(
            "October 2026", "8:30 a.m. (ET) Tuesday, November 10, 2026", "USDL-26-1685", "0.4 -", "0.3 -",
        ), url)
        self.discover.return_value = Discovery([], [url, CURRENT], [
            "bls_schedule_unavailable", "bls_ics_unavailable", "fred_calendar_unavailable",
        ])
        def old_only(_source, link):
            if link == CURRENT:
                raise ValueError("bls_release_unavailable")
            return older
        self.fetch.side_effect = old_only
        self.sync.run(start_month="2026-10")
        status = self.sync.statuses()[0]
        self.assertEqual((status.status, status.through), ("stale", older.released_at))
        self.assertIsNotNone(status.errorCode)

    def test_missing_vintage_does_not_starve_older_dates_across_restart(self):
        for index in range(4):
            day = RELEASE - timedelta(days=index * 31)
            self.store.save_cpi_release(Release(
                reference_month=f"2026-{11-index:02d}", released_at=day, event_date=day.date(),
                source_url=NOVEMBER, status="released", content_hash=str(index), time_precision="instant",
            ), NOW)
        self.discover.return_value = Discovery([], [], [])
        def history(source, event):
            return [] if event.reference_month in {"2026-11", "2026-10"} else vintages(source, event)
        self.verify.side_effect = history
        self.run_sync()
        self.assertEqual(self.sync.statuses()[1].pendingDue, 4)
        self.sync = self.service()
        self.now += timedelta(minutes=15)
        self.run_sync()
        self.assertEqual([call.args[1].reference_month for call in self.verify.call_args_list],
                         ["2026-11", "2026-10", "2026-09", "2026-08"])
        status = self.sync.statuses()[1]
        self.assertEqual((status.status, status.pendingDue), ("stale", 2))

    def test_expired_budget_resumes_after_failed_archive(self):
        broken = ARCHIVE + "12112026.htm"
        self.discover.return_value = Discovery([], [broken, NOVEMBER], [])
        def read(source, url):
            if url == broken:
                raise ValueError("bls_release_unavailable")
            return parse_release(report(), url)
        self.fetch.side_effect = read
        with patch("backend.research_macro_sync.monotonic", side_effect=[0, float("inf")]):
            self.run_sync()
        self.now += timedelta(minutes=1)
        self.run_sync()
        self.assertEqual([call.args[1] for call in self.fetch.call_args_list][:2], [broken, NOVEMBER])
        self.assertEqual(self.store.cpi_releases()[0].reference_month, "2026-11")
