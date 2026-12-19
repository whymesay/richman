"""Concurrency and retry behavior at the boundary of a shared public archive."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from email.utils import format_datetime
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch

import httpx

from backend.research_claude import ClaudeError, analyze, budget
from backend.research_public import (
    FeedReads, _Meter, _retry_at, cached_feed, public_usage, refresh_feed, refresh_version, source_overviews,
)
from backend.research_store import ResearchStore
from backend.tests.test_research_claude import CONFIG, NOW, PACKET, result
from backend.tests.test_research_public import CSV
from backend.tests.test_research_micron import PATH, URL, fixture


class QuotaTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict("os.environ", {"RICHMAN_PUBLIC_REQUESTS_PER_DAY": "10"}))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "shared.sqlite3"
        self.store = ResearchStore(self.path)
        self.addCleanup(self.store.close)
        with self.store.connect():
            pass
        self.requests = []
        self.responses = []

        def handle(request):
            self.requests.append(request.url)
            return self.responses.pop(0) if self.responses else httpx.Response(404)

        def client():
            return httpx.Client(transport=httpx.MockTransport(handle))

        self.enterContext(patch("backend.research_public._client", side_effect=client))

    def test_retry_after_bounds_and_time_zones(self):
        until = NOW + timedelta(hours=2)
        self.assertEqual(_retry_at("7200", NOW), until)
        self.assertEqual(_retry_at(format_datetime(until, usegmt=True), NOW), until)
        self.assertEqual(_retry_at("9999999999", NOW), NOW + timedelta(days=7))
        for value in ("0", "10", "", "-1", "nan", "1\r\nother:", format_datetime(NOW - timedelta(days=1))):
            self.assertEqual(_retry_at(value, NOW), NOW + timedelta(minutes=15))

    def test_board_rejects_concurrent_duplicate_submissions_and_returns_per_call_bytes(self):
        self.responses.append(httpx.Response(200, stream=httpx.ByteStream(CSV)))
        version = refresh_version("fred", NOW, None)
        barrier = Barrier(8)

        def run(_):
            barrier.wait(timeout=10)
            return refresh_feed(self.store, "fred", NOW, version=version)

        with ThreadPoolExecutor(8) as pool:
            receipts = [r for r in pool.map(run, range(8)) if r]
        self.assertEqual(len(receipts), 1)
        self.assertEqual(receipts[0].model_dump(), {"outcome": "verified", "requests": 1, "bodyBytes": len(CSV)})
        self.assertEqual(len(self.requests), 1)

    def test_latest_only_disallows_a_second_request_even_if_quota_is_freed_during_download(self):
        def handle(request):
            self.requests.append(request.url)
            os.environ["RICHMAN_PUBLIC_REQUESTS_PER_DAY"] = "20"
            return httpx.Response(404)

        with patch.dict("os.environ", {"RICHMAN_PUBLIC_REQUESTS_PER_DAY": "1"}), patch(
                "backend.research_public._client", side_effect=lambda: httpx.Client(transport=httpx.MockTransport(handle))):
            version = refresh_version("microsoft_ir", NOW, None, latest_only=True)
            receipt = refresh_feed(self.store, "microsoft_ir", NOW, version=version, latest_only=True)
            self.assertEqual((receipt.outcome, receipt.requests, len(self.requests)), ("failed", 1, 1))
            self.assertEqual(public_usage(self.store, "fred", NOW).remaining, 19)

    def test_fallback_is_reserved_and_unused_slot_released_on_throttle(self):
        def handle(request):
            self.requests.append(str(request.url))
            usage = public_usage(self.store, "microsoft_ir", NOW)
            self.assertEqual((usage.pendingRequests, usage.remaining), (1, 0))
            refresh_feed(self.store, "fred", NOW)
            return httpx.Response(429)

        with patch.dict("os.environ", {"RICHMAN_PUBLIC_REQUESTS_PER_DAY": "2"}), patch(
                "backend.research_public._client", side_effect=lambda: httpx.Client(transport=httpx.MockTransport(handle))):
            version = refresh_version("microsoft_ir", NOW, None)
            receipt = refresh_feed(self.store, "microsoft_ir", NOW, version=version)
            self.assertEqual((receipt.outcome, receipt.requests), ("failed", 1))
            self.assertEqual(len(self.requests), 1)
            self.assertEqual(public_usage(self.store, "fred", NOW).remaining, 1)

    def test_expired_refresh_bills_only_its_own_bytes_and_cannot_publish(self):
        def handle(request):
            with self.store.connect() as db:
                db.execute("UPDATE public_research_feed SET attempted=?,state='refreshing' WHERE source_key='fred'",
                           ((NOW + timedelta(minutes=3)).isoformat(),))
            return httpx.Response(200, stream=httpx.ByteStream(CSV))

        with patch("backend.research_public._client", side_effect=lambda: httpx.Client(transport=httpx.MockTransport(handle))):
            receipt = refresh_feed(self.store, "fred", NOW)
        self.assertEqual((receipt.outcome, receipt.requests, receipt.bodyBytes), ("superseded", 1, len(CSV)))
        self.assertEqual(public_usage(self.store, "fred", NOW).bodyBytesToday, len(CSV))
        self.assertIsNone(cached_feed(self.store, "fred").batch)

    def test_throttle_disables_issuer_fallback_and_persists_after_restart(self):
        self.responses.append(httpx.Response(429, headers={"Retry-After": "3600"}))
        refresh_feed(self.store, "microsoft_ir", NOW)
        self.assertEqual(len(self.requests), 1)
        reopened = ResearchStore(self.path)
        self.addCleanup(reopened.close)
        refresh_feed(reopened, "microsoft_ir", NOW + timedelta(minutes=50))
        self.assertEqual(len(self.requests), 1)
        refresh_feed(reopened, "microsoft_ir", NOW + timedelta(hours=1))
        self.assertEqual(len(self.requests), 3)  # a normal 404 permits fallback
        self.assertEqual(public_usage(reopened, "microsoft_ir", NOW).requestsToday, 3)

    def test_pause_crosses_topics_while_preserving_the_last_good_snapshot(self):
        self.responses.append(httpx.Response(200, stream=httpx.ByteStream(CSV)))
        refresh_feed(self.store, "fred", NOW - timedelta(days=2))
        before = cached_feed(self.store, "fred")
        self.assertTrue(before.batch)
        until = NOW + timedelta(hours=4)
        self.responses.append(httpx.Response(503, headers={"Retry-After": format_datetime(until)}))
        refresh_feed(self.store, "h41", NOW)
        refresh_feed(self.store, "fred", NOW + timedelta(hours=2))
        self.assertEqual(len(self.requests), 2)
        view = cached_feed(self.store, "fred", reads=FeedReads(NOW))
        self.assertTrue(view.providerPaused)
        self.assertEqual((view.batch, view.checkedAt, view.fetchedAt), (before.batch, before.checkedAt, before.fetchedAt))
        self.assertEqual(view.nextAttempt, until)
        cards = source_overviews(self.store, ["h41", "fred", "tips"], NOW)
        self.assertEqual(cards["fred"].nextAttempt, until)
        self.assertEqual(cards["h41"].nextAttempt, until)
        self.assertIsNone(cards["tips"].nextAttempt)
        self.assertEqual(public_usage(self.store, "fred", NOW).sourceRequestsToday, 0)
        refresh_feed(self.store, "fred", until)
        self.assertEqual(len(self.requests), 3)

    def test_concurrent_refreshes_respect_shared_limits_across_independent_connections(self):
        with patch.dict("os.environ", {"RICHMAN_PUBLIC_REQUESTS_PER_DAY": "2"}):
            sources = ["treasury", "tips", "fred", "h41", "tic", "cftc", "fomc", "fred"]
            barrier = Barrier(len(sources))

            def update(key):
                store = ResearchStore(self.path)
                try:
                    with store.connect():
                        pass
                    barrier.wait(timeout=10)
                    refresh_feed(store, key, NOW)
                finally:
                    store.close()

            with ThreadPoolExecutor(len(sources)) as pool:
                list(pool.map(update, sources))
            self.assertEqual(len(self.requests), 2)
            self.assertEqual(len(set(self.requests)), 2)
            self.assertEqual(public_usage(self.store, "fred", NOW).requestsToday, 2)

    def test_damaged_counters_do_not_fund_another_request_or_model_reservation(self):
        with self.store.connect() as db:
            db.execute("INSERT INTO public_request_usage VALUES (?, 'fred', 'invalid', 100)", (NOW.date().isoformat(),))
            db.execute("""
                INSERT INTO claude_research_call (id,started,state,reserved_micros,cache_key)
                VALUES ('test',?,'expired',-200000,'old')
            """, (NOW.isoformat(),))
        refresh_feed(self.store, "treasury", NOW)
        self.assertFalse(self.requests)
        with patch("backend.research_claude._invoke", side_effect=AssertionError):
            with self.assertRaisesRegex(ClaudeError, "claude_archive_invalid"):
                analyze(self.store, CONFIG, PACKET, NOW)

    def test_month_limit_spans_daily_reset_does_not_spend_last_slot_on_directory(self):
        next_day = NOW + timedelta(days=1)
        next_month = NOW.replace(year=2027, month=1, day=1)
        with patch.dict("os.environ", {"RICHMAN_PUBLIC_REQUESTS_PER_MONTH": "2"}):
            refresh_feed(self.store, "fred", NOW)
            self.assertEqual(len(self.requests), 1)
            read = ResearchStore(self.path, read_only=True)
            self.addCleanup(read.close)
            usage = public_usage(read, "fred", next_day)
            self.assertEqual((usage.requestsToday, usage.requestsThisMonth, usage.remaining), (0, 1, 1))
            refresh_feed(self.store, "micron_ir", next_day)
            self.assertEqual(len(self.requests), 1)
            refresh_feed(self.store, "cftc", next_day)
            refresh_feed(self.store, "tic", next_day)
            self.assertEqual(len(self.requests), 2)
            self.assertEqual(public_usage(read, "fred", next_day).remaining, 0)
            self.assertEqual(public_usage(read, "fred", next_month).remaining, 2)
            refresh_feed(self.store, "tic", next_month)
            self.assertEqual(len(self.requests), 3)
            self.assertEqual(public_usage(read, "tic", next_month).requestsThisMonth, 1)

    def test_month_limit_counts_midnight_pending_release_and_invalid_settings_block(self):
        before = NOW.replace(hour=23, minute=59, second=30)
        after = before + timedelta(minutes=1)
        with patch.dict("os.environ", {"RICHMAN_PUBLIC_REQUESTS_PER_MONTH": "2"}):
            _Meter(self.store, "micron_ir", before).before_request(httpx.Request("GET", URL))
            usage = public_usage(self.store, "fred", after)
            self.assertEqual((usage.requestsToday, usage.pendingRequests, usage.pendingThisMonth), (0, 0, 1))
            self.assertEqual(usage.remaining, 0)
            self.assertEqual(public_usage(self.store, "fred", after + timedelta(minutes=2)).remaining, 1)
        for value in ("", "x", "-1", "3.0", "0", "31001"):
            with patch.dict("os.environ", {"RICHMAN_PUBLIC_REQUESTS_PER_MONTH": value}):
                self.assertEqual(public_usage(self.store, "fred", after).remaining, 0)

    def test_month_quota_serializes_simultaneous_first_requests(self):
        barrier = Barrier(8)
        sources = ["treasury", "tips", "fred", "h41", "tic", "cftc", "fomc", "etf"]

        def update(key):
            barrier.wait(timeout=10)
            refresh_feed(self.store, key, NOW)

        with patch.dict("os.environ", {"RICHMAN_PUBLIC_REQUESTS_PER_MONTH": "2"}):
            with ThreadPoolExecutor(len(sources)) as pool:
                list(pool.map(update, sources))
            self.assertEqual(len(self.requests), 2)
            self.assertEqual(public_usage(self.store, "fred", NOW).remaining, 0)

    def test_release_slot_survives_competing_refresh_between_directory_and_body(self):
        other = ResearchStore(self.path)
        self.addCleanup(other.close)
        directory = f'<a href="{PATH}">release</a>'.encode()

        def handle(request):
            self.requests.append(str(request.url))
            usage = public_usage(other, "micron_ir", NOW)
            if len(self.requests) == 1:
                self.assertEqual((usage.requestsToday, usage.pendingRequests, usage.remaining), (1, 1, 0))
                refresh_feed(other, "fred", NOW)
                return httpx.Response(200, stream=httpx.ByteStream(directory))
            self.assertEqual(str(request.url), URL)
            self.assertEqual((usage.requestsToday, usage.pendingRequests, usage.remaining), (2, 0, 0))
            return httpx.Response(200, stream=httpx.ByteStream(fixture()))

        with patch.dict("os.environ", {"RICHMAN_PUBLIC_REQUESTS_PER_DAY": "2"}), patch(
                "backend.research_public._client", side_effect=lambda: httpx.Client(transport=httpx.MockTransport(handle))):
            refresh_feed(self.store, "micron_ir", NOW)
            self.assertEqual(cached_feed(other, "micron_ir").state, "ok")
            self.assertEqual(len(self.requests), 2)
            usage = public_usage(other, "micron_ir", NOW)
            self.assertEqual(usage.bodyBytesToday, len(directory) + len(fixture()))
            self.assertEqual(usage.sourceRequestsToday, 2)

    def test_bad_directory_releases_hold_and_interrupted_process_times_out(self):
        with patch.dict("os.environ", {"RICHMAN_PUBLIC_REQUESTS_PER_DAY": "3"}):
            refresh_feed(self.store, "micron_ir", NOW)  # directory 404
            usage = public_usage(self.store, "fred", NOW)
            self.assertEqual((usage.requestsToday, usage.pendingRequests, usage.remaining), (1, 0, 2))
            _Meter(self.store, "micron_ir", NOW).before_request(httpx.Request('GET', URL))
            read = ResearchStore(self.path, read_only=True)
            self.addCleanup(read.close)
            self.assertEqual(public_usage(read, "fred", NOW).pendingRequests, 1)
            later = NOW + timedelta(minutes=2)
            self.assertEqual(public_usage(read, "fred", later).remaining, 1)
            refresh_feed(self.store, "fred", later)
            self.assertEqual(public_usage(read, "fred", later).requestsToday, 3)

    def test_simultaneous_browser_confirmations_spend_only_one_reservation(self):
        barrier = Barrier(8)
        token = CONFIG.consent_id(CONFIG.cache_key(PACKET), NOW)

        def confirm(_):
            barrier.wait(timeout=10)
            try:
                return analyze(self.store, CONFIG, PACKET, NOW, consent_id=token).id
            except ClaudeError as exc:
                self.assertEqual(str(exc), "claude_busy")
                return None

        with patch("backend.research_claude._invoke", return_value=result()) as invoke, ThreadPoolExecutor(8) as pool:
            ids = set(pool.map(confirm, range(8))) - {None}
            self.assertEqual(len(ids), 1)
            invoke.assert_called_once()
        with self.store.connect() as db:
            limits = budget(db, CONFIG, NOW)
            self.assertEqual((limits.callsToday, limits.reservedUsd), (1, .1))
