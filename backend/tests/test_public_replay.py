"""Offline clock replay across UTC days, source revisions, CLI failures and database reopen."""

from collections import Counter
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from os import getenv
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import httpx

from backend.research_claude import ClaudeConfig, ClaudeError, analyze, budget
from backend.research_months import inflation_window, verified_months
from backend.research_public import cached_feed, public_usage, refresh_feed
from backend.research_public_packets import public_packet
from backend.research_store import ResearchStore
from backend.tests.test_research_claude import result


def _series():
    path = getenv("RICHMAN_TEST_FRED_CSV")
    if path:
        lines = Path(path).read_text(encoding="utf-8-sig").splitlines()
        if lines[0] != "observation_date,CPIAUCSL,UNRATE":
            raise ValueError("unexpected_columns")
        return lines[1:]
    return [f"{2023 + i // 12}-{i % 12 + 1:02d}-01,{100 + i / 10:.3f},{5 - (i % 8) / 10:.1f}"
            for i in range(44)]


class ArchiveReplayTest(TestCase):
    def test_clock_replay(self):
        rows = _series()
        self.assertGreaterEqual(len(rows), 40)
        directory = Path(self.enterContext(TemporaryDirectory()))
        path = directory / "isolated.sqlite3"
        requests, calls, charges = Counter(), Counter(), Counter()
        config = ClaudeConfig("/mock", True, 100000, 100000, monthly=200000)
        overrides = {"RICHMAN_PUBLIC_REQUESTS_PER_DAY": "1", "RICHMAN_PUBLIC_REQUESTS_PER_MONTH": "2"}
        self.enterContext(patch.dict("os.environ", overrides, clear=True))
        payload = None

        def upstream(request):
            self.assertEqual(request.url.host, "fred.stlouisfed.org")
            requests[now.date()] += 1
            return httpx.Response(200, stream=httpx.ByteStream(payload))

        def invoke(_, prompt):
            self.assertNotIn("https://", prompt)
            self.assertNotIn(str(path), prompt)
            calls[now.date()] += 1
            if index % 5 == 0 and not revised:
                raise ClaudeError("claude_timeout")
            charges[now.date()] += 24160
            return result()

        self.enterContext(patch("backend.research_public._client",
                                new=lambda: httpx.Client(transport=httpx.MockTransport(upstream))))
        self.enterContext(patch("backend.research_claude._invoke", new=invoke))
        self.enterContext(patch("subprocess.run", side_effect=AssertionError("unexpected CLI")))
        prior = None
        for index in range(36, len(rows)):
            reference, cpi, unemployment = rows[index].split(",")
            stamp = date.fromisoformat(reference)
            if cpi in ("", ".") or unemployment in ("", "."):
                continue
            first = (stamp + timedelta(days=32)).replace(day=2)
            # Limit file size while retaining the actual month-end values and any gaps.
            for phase in range(3):
                now = datetime.combine(first, datetime.min.time(), tzinfo=UTC) + timedelta(days=phase, hours=12)
                revised = phase != 0
                value = Decimal(cpi) + Decimal(phase) / 1000
                current = f"{reference},{value},{unemployment}"
                lines = ["observation_date,CPIAUCSL,UNRATE", *rows[index-36:index], current]
                payload = ("\n".join(lines) + "\n").encode()
                store = ResearchStore(path)
                try:
                    for _ in range(2):
                        if public_usage(store, "fred", now).remaining:
                            refresh_feed(store, "fred", now)
                    usage = public_usage(store, "fred", now)
                    self.assertEqual(usage.requestsToday, requests[now.date()])
                    self.assertEqual(usage.requestsThisMonth, min(phase + 1, 2))
                    self.assertEqual(usage.bodyBytesToday, len(payload) if phase < 2 else 0)
                    self.assertEqual(usage.remaining, 0)
                    state, packet = public_packet(store, "inflation", now)
                    self.assertEqual(state, "ok")
                    self.assertEqual(packet.facts[0].date, stamp)
                    self.assertEqual(packet.facts[0].value, float(Decimal(cpi) + Decimal(min(1, phase)) / 1000))
                    batch = cached_feed(store, "fred").batch
                    history = verified_months(batch.months, packet.facts, now.date())
                    self.assertIsNotNone(history)
                    if prior:
                        window = inflation_window(prior.facts, history)
                        self.assertEqual(window.baseline.month, prior.facts[0].date)
                        self.assertEqual(window.observations[0].month, window.baseline.month)
                        self.assertNotEqual(window.observations[0].cpi, window.baseline.cpi)
                    if phase == 0 and index % 5 == 0:
                        with self.assertRaisesRegex(ClaudeError, "claude_timeout"):
                            analyze(store, config, packet, now)
                        with self.assertRaisesRegex(ClaudeError, "daily_limit"):
                            analyze(store, config, packet, now)
                    else:
                        reading = analyze(store, config, packet, now)
                        self.assertEqual(reading.cached, phase == 2)
                        self.assertEqual(analyze(store, config, packet, now).id, reading.id)
                    with store.connect() as db:
                        limits = budget(db, config, now)
                    self.assertEqual(limits.callsToday, calls[now.date()])
                    self.assertEqual(round(limits.estimatedTodayUsd * 1e6), charges[now.date()])
                    self.assertEqual(limits.month.reservedUsd, min(phase + 1, 2) / 10)
                    if phase == 2:
                        prior = packet
                finally:
                    store.close()
            if len(rows) > 100 and index % 60 == 0:
                print("replay", reference, sum(requests.values()), "simulated requests", sum(calls.values()),
                      "simulated CLI calls", flush=True)
        self.assertGreater(sum(calls.values()), 0)
        self.assertEqual(sum(requests.values()), sum(calls.values()))
        self.assertLessEqual(max(calls.values()), 1)
        self.assertLessEqual(max(requests.values()), 1)
