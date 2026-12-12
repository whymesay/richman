from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase
from unittest.mock import patch

import httpx

from backend.research_cpi_prices import _kibot_closes, study_prices
from backend.research_macro_events import Release
from backend.research_store import ResearchStore


RELEASE = datetime.fromisoformat("2026-12-10T13:30:00Z")
CUTOFF = datetime.fromisoformat("2026-12-12T00:00:00Z")
BASE, D0, D1, D5 = "12/09/2026", "12/10/2026", "12/11/2026", "12/17/2026"


def event(at=RELEASE, month="2026-11"):
    return Release(reference_month=month, status="released", released_at=at, time_precision="instant",
                   source_url="https://www.bls.gov/news.release/cpi.htm", content_hash="fixture")


def rows(prices):
    return "\n".join(f"{day},{p},{p},{p},{p},100" for day, p in prices.items())


class CpiPricesTest(IsolatedAsyncioTestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "research.db"
        self.store = ResearchStore(self.path)
        self.addCleanup(self.store.close)
        self.clock = CUTOFF
        self.prices = {"SOXX": {BASE: 100, D0: 110, D1: 90}, "QQQ": {BASE: 200, D0: 210, D1: 190}}
        self.requests = []

        def upstream(request):
            self.requests.append(request)
            value = self.prices[request.url.params["symbol"]]
            return value if isinstance(value, httpx.Response) else httpx.Response(200, text=rows(value))

        self.enterContext(patch("backend.research_cpi_prices.AsyncClient", side_effect=lambda **kwargs:
                                httpx.AsyncClient(transport=httpx.MockTransport(upstream), **kwargs)))

    async def study(self, cutoff=CUTOFF, *, offline=False):
        result = await study_prices([event()], cutoff, self.store, lambda: self.clock, offline=offline)
        return result[event().id]

    async def test_independent_windows_request_only_mature_sessions_reopen_and_ignore_future_prices(self):
        result = await self.study()
        self.assertEqual([w.status for w in result.windows], ["ready", "ready", "pending"])
        self.assertEqual([w.targetDate.isoformat() for w in result.windows], ["2026-12-10", "2026-12-11", "2026-12-17"])
        self.assertEqual([(r.horizon, r.soxxReturnRatio, r.qqqReturnRatio, r.excessReturnRatio) for r in result.returns],
                         [(0, 0.1, 0.05, 0.05), (1, -0.1, -0.05, -0.05)])
        self.assertEqual(result.windows[2].quoteEvidence, [])
        self.assertRegex(result.windows[0].quoteEvidence[0], r"^kibot:SOXX:adjusted:[0-9a-f]{64}$")
        self.assertCountEqual([r.url.params["symbol"] for r in self.requests], ["SOXX", "QQQ"])
        for request in self.requests:
            self.assertEqual((request.url.host, request.url.path), ("api.kibot.com", "/"))
            self.assertEqual(request.headers["Accept-Encoding"], "identity")
            self.assertEqual({key: value for key, value in request.url.params.items() if key != "symbol"}, {
                "action": "history", "interval": "daily", "startdate": BASE, "enddate": D1,
                "user": "guest", "password": "guest",
            })
        self.store.close()
        self.store = ResearchStore(self.path)
        self.addCleanup(self.store.close)
        self.assertEqual(await self.study(), result)
        self.assertEqual(len(self.requests), 2)
        state = self.store.cpi_state("kibot:SOXX")
        self.assertEqual((state.status, state.missingSessions, state.fetchedAt), ("fresh", 0, CUTOFF))
        self.assertEqual(state.through, datetime.fromisoformat("2026-12-11T21:00:00Z"))
        for quotes in self.prices.values():
            quotes[D5] = 300
        self.clock += timedelta(days=6)
        later = await self.study(self.clock)
        self.assertEqual([w.status for w in later.windows], ["ready"] * 3)
        self.assertEqual(await self.study(offline=True), result)
        self.assertEqual(len(self.requests), 4)

    async def test_missing_target_does_not_invalidate_other_horizons_or_splice_batches(self):
        del self.prices["QQQ"][D0]
        first = await self.study()
        self.assertEqual([w.status for w in first.windows], ["missing_quote", "ready", "pending"])
        self.assertEqual([r.horizon for r in first.returns], [1])
        state = self.store.cpi_state("kibot:QQQ")
        self.assertEqual((state.status, state.missingSessions), ("stale", 1))
        self.prices["QQQ"] = {BASE: 200, D0: 211}
        second = await self.study()
        self.assertEqual([w.status for w in second.windows], ["ready", "missing_quote", "pending"])
        self.assertEqual(len(self.requests), 3)
        self.assertEqual(self.requests[-1].url.params["symbol"], "QQQ")

    async def test_empty_failure_cached_failure_and_recovery(self):
        self.prices["SOXX"] = httpx.Response(200, text="405 Data Not Found. No data found for the specified period.")
        self.prices["QQQ"] = httpx.Response(503)
        self.assertEqual((await self.study()).returns, [])
        empty = self.store.cpi_state("kibot:SOXX")
        failed = self.store.cpi_state("kibot:QQQ")
        self.assertEqual((empty.status, empty.missingSessions, empty.fetchedAt), ("empty", 3, CUTOFF))
        self.assertEqual((failed.status, failed.missingSessions, failed.fetchedAt), ("unavailable", None, None))
        self.prices = {symbol: {BASE: 100, D0: 101, D1: 102} for symbol in ("SOXX", "QQQ")}
        original = await self.study()
        self.clock += timedelta(days=2)
        self.prices["QQQ"] = httpx.Response(200, text="401 Not Logged In")
        self.assertEqual(await self.study(), original)
        stale = self.store.cpi_state("kibot:QQQ")
        self.assertEqual((stale.status, stale.fetchedAt, stale.lastAttemptAt), ("stale", CUTOFF, self.clock))
        self.assertEqual(stale.through, datetime.fromisoformat("2026-12-11T21:00:00Z"))
        self.assertNotIn("guest", stale.model_dump_json())
        self.prices["QQQ"] = {BASE: 100, D0: 101, D1: 102}
        self.assertEqual(await self.study(), original)
        fresh = self.store.cpi_state("kibot:QQQ")
        self.assertEqual((fresh.status, fresh.fetchedAt, fresh.errorCode), ("fresh", self.clock, None))

    async def test_never_request_future_or_unmatured_events_or_when_offline(self):
        for events in ([], [event()]):
            result = await study_prices(events, RELEASE - timedelta(seconds=1), self.store, lambda: self.clock, offline=False)
            self.assertEqual(result, {})
        for when in (RELEASE, datetime.fromisoformat("2026-12-10T20:59:59Z")):
            result = await self.study(when)
            self.assertEqual([w.status for w in result.windows], ["pending"] * 3)
        offline = await self.study(offline=True)
        self.assertEqual([w.status for w in offline.windows], ["missing_quote", "missing_quote", "pending"])
        self.assertEqual(self.requests, [])
        for prices in self.prices.values():
            del prices[D1]
        settled = await self.study(datetime.fromisoformat("2026-12-10T21:00:00Z"))
        self.assertEqual([w.status for w in settled.windows], ["ready", "pending", "pending"])
        self.assertEqual(self.requests[-1].url.params["enddate"], D0)

    async def test_xnas_early_close_weekend_holiday_and_intraday_publication(self):
        cases = [
            ("2026-11-27T17:59:59Z", "2026-11-25", "2026-11-27"),
            ("2026-11-27T18:00:00Z", "2026-11-27", "2026-11-30"),
            ("2026-11-28T13:30:00Z", "2026-11-27", "2026-11-30"),
            ("2026-11-26T13:30:00Z", "2026-11-25", "2026-11-27"),
            ("2026-11-25T21:30:00Z", "2026-11-25", "2026-11-27"),
        ]
        events = [event(datetime.fromisoformat(at), f"2026-0{i}") for i, (at, *_) in enumerate(cases, 1)]
        prices = await study_prices(events, CUTOFF, self.store, lambda: self.clock, offline=True)
        for release, (_, base, d0) in zip(events, cases, strict=True):
            win = prices[release.id].windows[0]
            self.assertEqual((win.baseDate.isoformat(), win.targetDate.isoformat()), (base, d0))
        self.assertEqual(self.requests, [])

    async def test_missing_intermediate_quotes_do_not_drop_cross_holiday_windows(self):
        first = event(datetime.fromisoformat("2024-01-11T13:30:00Z"), "2023-12")
        second = event(datetime.fromisoformat("2024-03-12T12:30:00Z"), "2024-02")
        endpoints = ("01/10/2024", "01/11/2024", "01/12/2024", "01/19/2024",
                     "03/11/2024", "03/12/2024", "03/13/2024", "03/19/2024")
        self.prices = {symbol: dict.fromkeys(endpoints, 100) for symbol in ("SOXX", "QQQ")}
        result = await study_prices([first, second], CUTOFF, self.store, lambda: self.clock, offline=False)
        self.assertEqual([d.isoformat() for d in result[first.id].sessionDates], [
            "2024-01-10", "2024-01-11", "2024-01-12", "2024-01-16", "2024-01-17", "2024-01-18", "2024-01-19",
        ])
        for item in result.values():
            self.assertEqual([w.status for w in item.windows], ["ready"] * 3)
            self.assertEqual([r.excessReturnRatio for r in item.returns], [0, 0, 0])
        self.assertEqual(self.store.cpi_state("kibot:SOXX").missingSessions, 0)
        self.assertEqual(self.store.cpi_state("kibot:QQQ").status, "fresh")

    async def test_reject_error_html_encoded_oversize_bad_duplicate_and_future_rows(self):
        encoded = httpx.Response(200, stream=httpx.ByteStream(b"unread"), headers={"Content-Encoding": "gzip"})
        good = rows({D0: 101})
        malformed = ["", "401 Not Logged In", "<html>failure</html>", "X" * (128 * 1024 + 1),
                     rows({D0: "NaN"}), rows({D0: 0}), good + "\n" + good, rows({D0: 100, D1: 200})]
        day = date(2026, 12, 10)
        for reply in [encoded, httpx.Response(503), httpx.Response(429), *(httpx.Response(200, text=t) for t in malformed)]:
            async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: reply)) as client:
                self.assertIsNone(await _kibot_closes(client, "QQQ", day, day, {day}))
        self.assertFalse(encoded.is_stream_consumed)

        def timeout(request):
            raise httpx.ReadTimeout("timeout", request=request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(timeout)) as client:
            self.assertIsNone(await _kibot_closes(client, "QQQ", day, day, {day}))

    async def test_isolate_in_range_sunday_bar_without_accepting_an_out_of_range_session(self):
        friday, monday = date(2026, 12, 4), date(2026, 12, 7)
        body = rows({"12/04/2026": 100, "12/06/2026": 135.76, "12/07/2026": 110})
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda r: httpx.Response(200, text=body))) as client:
            prices = await _kibot_closes(client, "SOXX", friday, monday, {friday, monday})
            self.assertEqual(prices, {friday: 100, monday: 110})
            self.assertIsNone(await _kibot_closes(client, "SOXX", friday, friday, {friday}))
