from datetime import UTC, datetime, timedelta
from unittest import TestCase
from unittest.mock import call, patch

from backend.crypto import CryptoMarketProvider, _exchange_source


class TrackingBtcTests(TestCase):
    def test_minute_closes_requests_exact_endpoints_and_rejects_open_candle(self):
        end = datetime(2026, 1, 2, 12, 34, tzinfo=UTC)
        start = end - timedelta(hours=8)
        first_ms = int(start.timestamp()) * 1000
        last_ms = int(end.timestamp()) * 1000
        first = [first_ms - 60_000, 100, 101, 99, 100, 1]
        last = [last_ms - 60_000, 109, 111, 108, 110, 1]
        open_candle = [last_ms, 120, 121, 119, 120, 1]
        with patch("backend.crypto.ccxt.coinbaseexchange") as connect:
            provider = CryptoMarketProvider([_exchange_source("coinbase")], clock=lambda: end + timedelta(seconds=15))
            fetch = connect.return_value.fetch_ohlcv
            fetch.side_effect = [[first], [open_candle, last], [first], [open_candle]]

            self.assertEqual(provider.minute_closes("CRYPTO:BTC-USD", start, end), ("coinbase", 100, 110))
            self.assertIsNone(provider.minute_closes("CRYPTO:BTC-USD", start, end))
            self.assertIsNone(provider.minute_closes("CRYPTO:BTC-USD", end, end))
            self.assertIsNone(provider.minute_closes("CRYPTO:BTC-USD", start, end + timedelta(minutes=1)))
            self.assertEqual(fetch.call_args_list, [
                call("BTC/USD", "1m", since=first_ms - 60_000, limit=1, params={"until": first_ms}),
                call("BTC/USD", "1m", since=last_ms - 60_000, limit=1, params={"until": last_ms}),
            ] * 2)
