from datetime import date
from unittest import TestCase
from unittest.mock import patch

import httpx

from backend.models import Instrument
from backend.research_earnings_free import ALPHA_EARNINGS, FINNHUB_EARNINGS, collect_alpha_earnings, collect_finnhub_earnings


START, END = date(2026, 12, 5), date(2027, 2, 3)
MU = Instrument(id="XNAS:MU", symbol="MU", name="Micron", mic="XNAS", currency="USD", timezone="America/New_York")
IBM = Instrument(id="XNYS:IBM", symbol="IBM", name="IBM", mic="XNYS", currency="USD", timezone="America/New_York")
HEADER = "symbol,name,reportDate,fiscalDateEnding,estimate,currency,timeOfTheDay\r\n"


class FreeResearchEarningsSourceTest(TestCase):
    def test_alpha_uses_documented_parameter_order_and_fiscal_end_without_inferred_basis(self):
        body = HEADER + (
            'MU,"MICRON, INC.",2026-12-17,2026-11-30,37.95,usd,post-market\r\n'
            'IBM,IBM,2027-01-27,2026-12-31,,USD,\r\n'
            'IBM,IBM,2026-05-30,2026-03-31,2.0,USD,\r\n'
            'ZZZZ,Unknown,2026-12-10,2026-10-30,1.00,USD,\r\n'
            'MU,MICRON,2026-12-17,2026-11-30,37.95,usd,post-market\r\n'
        )

        def upstream(request):
            self.assertEqual(request.method, "GET")
            self.assertEqual(str(request.url), "https://www.alphavantage.co/query?function=EARNINGS_CALENDAR&horizon=3month&apikey=demo")
            return httpx.Response(200, text=body)

        with patch("backend.research_earnings_free._client", return_value=httpx.Client(transport=httpx.MockTransport(upstream))):
            rows, status = collect_alpha_earnings("demo", [MU, IBM], START, END)
        self.assertEqual(status, "ok")
        mu, ibm = rows
        self.assertEqual((mu.id, mu.source, mu.estimatedEps, mu.currency),
                         ("alpha_vantage:earnings/XNAS:MU/2026-11-30", ALPHA_EARNINGS, 37.95, "USD"))
        self.assertEqual(mu.fiscalDateEnding, date(2026, 11, 30))
        self.assertFalse(mu.confirmed)
        self.assertIsNone(mu.scheduledTime)
        self.assertIsNone(mu.epsMethod)
        self.assertIsNone(mu.fiscalPeriod)
        self.assertIsNone(mu.actualEps)
        self.assertIsNone(ibm.estimatedEps)

    def test_finnhub_scopes_symbol_and_dates_and_records_same_basis_without_inferred_time(self):
        def upstream(request):
            self.assertEqual(request.method, "GET")
            self.assertEqual(request.url.host, "finnhub.io")
            self.assertEqual(request.url.path, "/api/v1/calendar/earnings")
            self.assertEqual(request.headers["X-Finnhub-Token"], "sample-key")
            self.assertEqual(set(request.url.params), {"symbol", "from", "to"})
            symbol = request.url.params["symbol"]
            self.assertEqual(request.url.params["from"], START.isoformat())
            self.assertEqual(request.url.params["to"], END.isoformat())
            row = {"symbol": symbol, "date": "2026-12-17", "hour": "amc", "year": 2027, "quarter": 1,
                   "epsActual": 0, "epsEstimate": -0.75, "revenueActual": 1_000, "revenueEstimate": 990}
            return httpx.Response(200, json={"earningsCalendar": [row, row, {**row, "symbol": "UNSCOPED"}]})

        with patch("backend.research_earnings_free._client", return_value=httpx.Client(transport=httpx.MockTransport(upstream))):
            rows, status = collect_finnhub_earnings("sample-key", [MU, IBM], START, END)
        self.assertEqual(status, "ok")
        ibm, mu = rows
        self.assertEqual((mu.id, mu.source, mu.epsMethod, mu.fiscalYear, mu.fiscalPeriod),
                         ("finnhub:earnings/XNAS:MU/2027/Q1", FINNHUB_EARNINGS, "adj", 2027, "Q1"))
        self.assertEqual((mu.estimatedEps, mu.actualEps, mu.estimatedRevenue, mu.actualRevenue), (-0.75, 0, 990, 1000))
        self.assertFalse(mu.confirmed)
        self.assertIsNone(mu.scheduledTime)
        self.assertIsNone(mu.vendorUpdatedAt)
        self.assertEqual((mu.currency, ibm.currency), ("USD", None))

    def test_distinguishes_missing_data_quota_access_and_bad_responses(self):
        for provider, response, expected in (
            (collect_alpha_earnings, httpx.Response(200, text=HEADER), "ok"),
            (collect_alpha_earnings, httpx.Response(200, text=HEADER + "I,n,f,o,r,m,a\r\n"), "unavailable"),
            (collect_alpha_earnings, httpx.Response(200, json={"Information": "Our standard API rate limit is 25 requests per day"}), "rate_limited"),
            (collect_alpha_earnings, httpx.Response(200, json={"Information": "The demo API key is for demo purposes only"}), "access_denied"),
            (collect_alpha_earnings, httpx.Response(200, text=HEADER, headers={"Content-Length": "5000000"}), "unavailable"),
            (collect_finnhub_earnings, httpx.Response(200, json={"earningsCalendar": []}), "ok"),
            (collect_finnhub_earnings, httpx.Response(403, json={"error": "You don't have access to this resource"}), "access_denied"),
            (collect_finnhub_earnings, httpx.Response(429), "rate_limited"),
            (collect_finnhub_earnings, httpx.Response(503), "unavailable"),
        ):
            with self.subTest(provider=provider.__name__, http_status=response.status_code, expected=expected):
                client = httpx.Client(transport=httpx.MockTransport(lambda request: response))
                with patch("backend.research_earnings_free._client", return_value=client):
                    self.assertEqual(provider("sample-key", [MU], START, END), ([], expected))
