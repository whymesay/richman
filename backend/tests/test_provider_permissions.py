from datetime import UTC, date, datetime
from unittest import TestCase
from unittest.mock import patch
from urllib3 import HTTPResponse
import json

import httpx

from backend.alpaca_stocks import AlpacaUsEquityProvider
from backend.models import Instrument
from backend.quote_vendors import AlphaVantage, Finnhub
from backend.provider_permissions import ProviderPermissionDenied


class ProviderPermissionTest(TestCase):
    instrument = Instrument(
        id="XNAS:AAPL", symbol="AAPL", name="Apple", mic="XNAS", currency="USD",
        timezone="America/New_York", assetClass="equity",
    )

    def test_alpha_vantage_denied_capability_is_not_retried(self):
        response = httpx.Response(403, request=httpx.Request("GET", "https://www.alphavantage.co/query"))
        with patch("backend.quote_vendors.httpx.get", return_value=response) as upstream:
            vendor = AlphaVantage("free-key")
            with self.assertRaises(ProviderPermissionDenied):
                list(vendor.equity_prices(self.instrument, date(2026, 1, 1), date(2026, 1, 2)))
            with self.assertRaises(ProviderPermissionDenied):
                list(vendor.equity_prices(self.instrument, date(2026, 1, 1), date(2026, 1, 2)))
        upstream.assert_called_once()

    def test_finnhub_permissions_are_independent_per_capability(self):
        def upstream(url, *, params, headers, **_):
            self.assertEqual(headers, {"X-Finnhub-Token": "free-key"})
            if url.endswith("/stock/candle"):
                return httpx.Response(403, request=httpx.Request("GET", url))
            return httpx.Response(200, json={"c": 100, "pc": 99, "t": 1}, request=httpx.Request("GET", url))

        with patch("backend.quote_vendors.httpx.get", side_effect=upstream) as requests:
            vendor = Finnhub("free-key")
            with self.assertRaises(ProviderPermissionDenied):
                list(vendor.equity_prices(self.instrument, date(2026, 1, 1), date(2026, 1, 2)))
            quote = vendor.latest_quote(self.instrument)
        self.assertEqual(quote.price, 100)
        self.assertEqual(requests.call_count, 2)

    def test_alpaca_downgrades_sip_to_iex_and_remembers_it(self):
        expected = date(2026, 12, 18)
        stamp = f"{expected.isoformat()}T21:00:00+00:00"
        iex = HTTPResponse(body=json.dumps({
            "bars": {"AAPL": [{"t": stamp, "o": 1, "h": 2, "l": 1, "c": 2, "v": 3}]},
            "next_page_token": None,
        }).encode(), status=200)
        calls = []

        def request(_method, _url, *, fields, **_):
            calls.append(fields["feed"])
            return HTTPResponse(status=403) if fields["feed"] == "sip" else iex

        provider = AlpacaUsEquityProvider("id", "secret", clock=lambda: datetime.now(UTC))
        with patch.object(provider, "_http") as client:
            client.request.side_effect = request
            provider._load_bars("AAPL", expected)
            provider._load_bars("AAPL", expected)
        self.assertEqual(calls, ["sip", "iex", "iex"])
