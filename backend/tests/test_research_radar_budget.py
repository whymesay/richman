from datetime import datetime, UTC, timedelta
import os
from unittest import TestCase
from unittest.mock import Mock, patch

import httpx

from backend.research_claude import ClaudeConfig, ClaudeError
from backend.research_grid import HOUR, load_signal
from backend.research_public import _Meter, _QuotaReached, public_usage
from backend.research_radar import _iteration, tick
from backend.research_radar_feeds import Digest, _store
from backend.research_radar_store import acquire, count, model_guard, policy, request_guard, update_policy
from backend.research_store import ResearchStore
from backend.tests.test_research_claude import CONFIG
from backend.tests.test_research_grid import series
from backend.tests.test_research_radar import answer

LAST = datetime(2026, 12, 31, 23, tzinfo=UTC)
NEW = LAST + HOUR


class BudgetTest(TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {}, clear=True))
        self.store = ResearchStore()
        self.addCleanup(self.store.close)
        self.invoke = self.enterContext(patch("backend.research_claude._invoke", return_value=answer()))

    def install(self, now, delta=-9):
        signal = load_signal(series(6, delta, now), now)
        with self.store.connect() as db:
            _store(db, "grid", now, "ok", HOUR * 4, Digest(grid=signal))

    def test_first_boot_with_zero_shared_limits_is_offline_even_with_gateway(self):
        self.install(LAST)
        with patch.dict(os.environ, {"RICHMAN_CLAUDE_DAY_USD": "0", "RICHMAN_PUBLIC_REQUESTS_PER_DAY": "0"}), \
             patch("backend.research_claude._gateway_env", return_value={"ANTHROPIC_AUTH_TOKEN": "synthetic"}), \
             patch("backend.research_claude.shutil.which",return_value="/mock/claude"):
            config = ClaudeConfig.from_settings({
                "RICHMAN_CLAUDE_ENABLED": "1", "RICHMAN_CLAUDE_PROFILE": "local_gateway",
            })
            self.assertEqual(config.daily, 0)
            self.assertTrue(config.configured)
            transport = Mock(side_effect=AssertionError("unexpected network request"))
            self.assertEqual(tick(self.store, lambda: LAST, config=config, transport=httpx.MockTransport(transport)), "disabled")
            transport.assert_not_called()
            self.invoke.assert_not_called()
            with self.store.connect() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM radar_debit").fetchone()[0], 0)

    def test_midnight_cannot_release_an_automatic_attempt_under_the_old_budget(self):
        before = NEW - timedelta(seconds=3)
        token = acquire(self.store, before)
        meter = _Meter(self.store, "micron_ir", before, None,
                       on_request=request_guard(token, before, "micron_ir", lambda: NEW))
        with self.assertRaises(_QuotaReached):
            meter.before_request(httpx.Request("GET", "https://example.org/"))
        with self.store.connect() as db:
            with self.assertRaisesRegex(ClaudeError, "claude_packet_changed"):
                model_guard(token, before, "abc", lambda: NEW)(db, "x", "y")
            for now in (before, NEW):
                self.assertEqual(count(db, now, "data") + count(db, now, "model"), 0)
                self.assertEqual(public_usage(self.store, "micron_ir", now).requestsToday, 0)

    def test_family_wait_opt_in_allows_reversal_by_default_without_repeating(self):
        with self.store.connect() as db:
            change = policy(db).model_copy(update={"dailyRequests": 0})
        self.assertEqual(change.reviewHours, 0)
        update_policy(self.store, change)
        for now, delta in [(LAST, -9), (NEW, 11), (NEW + HOUR, 12)]:
            self.install(now, delta)
            tick(self.store, lambda: now, config=CONFIG)
        self.assertEqual(self.invoke.call_count, 2)
        with self.store.connect() as db:
            self.assertEqual(count(db, LAST, "model"), 1)
            self.assertEqual(count(db, NEW, "model"), 1)

    def test_buffered_rolling_signal_keeps_first_observation(self):
        with self.store.connect() as db:
            change = policy(db).model_copy(update={"dailyRequests": 0, "reviewHours": 4})
        update_policy(self.store, change)
        for now, delta in [(LAST, -9), (NEW, 11), (LAST + 4 * HOUR, 12)]:
            self.install(now, delta)
            tick(self.store, lambda: now, config=CONFIG)
        self.assertEqual(self.invoke.call_count, 2)
        with self.store.connect() as db:
            row = db.execute("SELECT observed,model_state FROM radar_event WHERE closed IS NULL").fetchone()
            self.assertEqual(tuple(row), (NEW.isoformat(), "ready"))

    def test_daily_reset_not_a_cooldown_override(self):
        with self.store.connect() as db:
            change = policy(db).model_copy(update={"dailyRequests": 0, "reviewHours": 24})
        update_policy(self.store, change)
        for now, delta in [(LAST,-9), (NEW,11), (LAST+24*HOUR,12)]:
            self.install(now, delta)
            tick(self.store, lambda: now, config=CONFIG)
            if now == NEW:
                with self.store.connect() as db:
                    self.assertEqual(db.execute("SELECT model_state FROM radar_event WHERE closed IS NULL").fetchone()[0], "cooldown")
                    self.assertEqual(count(db, now, "model"), 0)
        self.assertEqual(self.invoke.call_count, 2)
        with self.store.connect() as db:
            self.assertEqual(count(db, LAST, "model"), 1)
            self.assertEqual(count(db, NEW, "model"), 1)

    def test_early_wakeup_or_service_restart_waits_only_until_next_due(self):
        with self.store.connect() as db:
            change = policy(db).model_copy(update={"dailyRequests": 0, "dailyCalls": 0})
        update_policy(self.store, change)
        settings = {"RICHMAN_RADAR_ENABLED": "1"}
        self.assertEqual(_iteration(self.store, lambda: LAST, settings), 60.25)
        early = LAST + timedelta(seconds=59.99)
        self.assertEqual(_iteration(self.store, lambda: early, settings), 1)
        self.assertEqual(_iteration(self.store, lambda: LAST + timedelta(seconds=45), settings), 15.25)
        self.assertEqual(_iteration(self.store, lambda: LAST + timedelta(seconds=60), settings), 60.25)
        self.invoke.assert_not_called()

    def test_lease_expiration_revokes_prepared_attempt(self):
        token = acquire(self.store, LAST)
        later = LAST + timedelta(minutes=6)
        with self.store.connect() as db:
            with self.assertRaises(_QuotaReached):
                request_guard(token, LAST, "grid", lambda: later)(db)
            with self.assertRaisesRegex(ClaudeError, "claude_packet_changed"):
                model_guard(token, LAST, "x", lambda: later)(db, "y", "z")
            self.assertEqual(count(db, LAST, "data"), 0)
