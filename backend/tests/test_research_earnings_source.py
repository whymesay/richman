import json
from datetime import UTC, date, datetime
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import urlsplit

from urllib3 import HTTPResponse

from backend.models import Instrument
from backend.research_earnings_source import MASSIVE_EARNINGS_DOCS, collect_earnings


START, END = date(2026, 12, 5), date(2027, 1, 16)
AAPL = Instrument(id="XNAS:AAPL", symbol="AAPL", name="Apple", mic="XNAS", currency="USD", timezone="America/New_York")
MU = Instrument(id="XNAS:MU", symbol="MU", name="Micron", mic="XNAS", currency="USD", timezone="America/New_York")
BTC = Instrument(id="CRYPTO:BTC-USD", symbol="BTC/USD", name="Bitcoin", mic=None, currency="USD", timezone="UTC", assetClass="crypto")


def vendor_row(**changes):
    return {
        "benzinga_id": "vendor-key-1", "ticker": "MU", "date": "2026-12-17", "time": "16:05:00",
        "date_status": "confirmed", "fiscal_year": 2027, "fiscal_period": "q1", "currency": "usd",
        "eps_method": "ADJ", "estimated_eps": 0.0, "estimated_revenue": 1234,
        "last_updated": "2026-11-21T12:00:00-05:00", **changes,
    }


def reply(rows, next_url=None):
    payload = {"status": "OK", "results": rows, "next_url": next_url}
    return HTTPResponse(status=200, body=json.dumps(payload).encode())


class ResearchEarningsSourceTest(TestCase):
    def test_scoped_sdk_query_normalizes_and_deduplicates_rows_from_pages(self):
        newer = vendor_row(date="2026-12-18", date_status="projected", last_updated="2026-11-22T12:00:00-05:00",
                           time="invalid", eps_method="GAAP", actual_eps=0, actual_revenue=0)
        other = vendor_row(ticker="aapl", date="2027-01-08", date_status="unknown", currency="USD ",
                           estimated_eps=False, estimated_revenue=float("inf"), fiscal_year=True,
                           fiscal_period="<html>", eps_method="unknown", time="25:00:00", last_updated="2026-11-21")
        pages = [reply([vendor_row(), vendor_row(benzinga_id="/invalid")],
                       "https://api.massive.com/benzinga/v1/earnings?cursor=next-page"),
                 reply([newer, other, vendor_row(ticker="NOPE"), vendor_row(date="2024-12-17"),
                        vendor_row(date="2026-12-32"), vendor_row(benzinga_id="same-version"),
                        vendor_row(benzinga_id="same-version", date_status="projected")])]
        with patch("urllib3.PoolManager.request", side_effect=pages) as request:
            records, status = collect_earnings("synthetic-key", [MU, AAPL, BTC, MU], START, END)
        self.assertEqual(status, "ok")
        self.assertEqual(request.call_count, 2)
        initial, params = request.call_args_list[0]
        self.assertEqual(initial, ("GET", "https://api.massive.com/benzinga/v1/earnings"))
        self.assertEqual(params["headers"]["Authorization"], "Bearer synthetic-key")
        self.assertEqual(params["fields"], {"date.gte": "2026-12-05", "date.lte": "2027-01-16",
                                             "ticker.any_of": "AAPL,MU", "limit": 250, "sort": "date.asc"})
        self.assertFalse(params["redirect"])
        self.assertEqual(urlsplit(request.call_args_list[1].args[1]).query, "cursor=next-page")

        self.assertEqual([row.id for row in records], ["XNAS:MU/vendor-key-1", "XNAS:AAPL/vendor-key-1"])
        mu, aapl = records
        self.assertEqual((mu.date, mu.scheduledTime, mu.confirmed, mu.currency, mu.epsMethod),
                         (date(2026, 12, 18), None, False, "USD", "gaap"))
        self.assertEqual((mu.actualEps, mu.actualRevenue, mu.estimatedEps, mu.estimatedRevenue), (0, 0, 0, 1234))
        self.assertEqual((mu.fiscalYear, mu.fiscalPeriod, mu.vendorUpdatedAt),
                         (2027, "Q1", datetime(2026, 11, 22, 17, tzinfo=UTC)))
        self.assertEqual((mu.source, mu.sourceUrl), ("massive:benzinga", MASSIVE_EARNINGS_DOCS))
        self.assertFalse(aapl.confirmed)
        self.assertIsNone(aapl.estimatedEps)
        self.assertIsNone(aapl.estimatedRevenue)
        self.assertIsNone(aapl.vendorUpdatedAt)
        self.assertIsNone(aapl.fiscalYear)
        self.assertIsNone(aapl.fiscalPeriod)

    def test_access_rate_and_feed_failures_are_distinct_and_partial_pages_are_discarded(self):
        for code, expected in ((401, "access_denied"), (403, "access_denied"),
                               (429, "rate_limited"), (503, "unavailable")):
            with self.subTest(code=code), patch("urllib3.PoolManager.request", side_effect=[
                reply([vendor_row()], "https://api.massive.com/benzinga/v1/earnings?cursor=next"), HTTPResponse(status=code),
            ]):
                self.assertEqual(collect_earnings("synthetic-key", [MU], START, END), ([], expected))
        with patch("urllib3.PoolManager.request", return_value=reply(["invalid"])):
            self.assertEqual(collect_earnings("synthetic-key", [MU], START, END), ([], "unavailable"))

        with patch("urllib3.PoolManager.request", return_value=reply([vendor_row()], "unexpected-relative-cursor")) as request:
            self.assertEqual(collect_earnings("synthetic-key", [MU], START, END), ([], "unavailable"))
            self.assertEqual(request.call_count, 1)

    def test_confirmed_and_empty_responses_and_local_paging_bound(self):
        with patch("urllib3.PoolManager.request", return_value=reply([vendor_row()])):
            records, status = collect_earnings("synthetic-key", [MU], START, END)
        self.assertEqual(status, "ok")
        self.assertTrue(records[0].confirmed)
        self.assertEqual(records[0].scheduledTime, "16:05:00")

        with patch("urllib3.PoolManager.request", side_effect=lambda *_a, **_kw: reply(
            [], "https://api.massive.com/benzinga/v1/earnings?cursor=never-finishes",
        )) as request:
            self.assertEqual(collect_earnings("synthetic-key", [MU], START, END), ([], "rate_limited"))
            self.assertEqual(request.call_count, 4)

        duplicated_ticker = MU.model_copy(update={"id": "XNYS:MU", "mic": "XNYS"})
        with patch("urllib3.PoolManager.request") as request:
            self.assertEqual(collect_earnings("synthetic-key", [MU, duplicated_ticker, BTC], START, END), ([], "ok"))
            self.assertEqual(collect_earnings("", [MU], START, END), ([], "access_denied"))
            request.assert_not_called()
