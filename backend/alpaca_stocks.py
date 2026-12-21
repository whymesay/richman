from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, time, timedelta
from math import isfinite
from threading import Lock

from exchange_calendars import get_calendar
from urllib3 import HTTPResponse, PoolManager, Timeout
from urllib3.exceptions import HTTPError, InvalidHeader
from urllib3.util import Retry

from .market import (
    HISTORY_SESSIONS, NEW_YORK, EquityCatalog, IntradayPrice, MarketData,
    delayed_equity_window, last_completed_equity_session,
)
from .massive_stocks import MassiveUsEquityProvider
from .models import DailyBar, Instrument, SourceMeta
from .provider_permissions import PermissionGate, response_retry_after
from .stock_cache import CachedFeed


BARS_URL = "https://data.alpaca.markets/v2/stocks/bars"
RETRY_SECONDS = 60


def _coverage(bars: Sequence[DailyBar]) -> tuple[date, int]:
    return (bars[-1].sessionDate, len(bars)) if bars else (date.min, 0)


class AlpacaUsEquityProvider:
    def __init__(
        self, key: str, secret: str, fallback: MassiveUsEquityProvider | None = None, *,
        catalog: EquityCatalog | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._headers = {"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret}
        self._http = PoolManager(timeout=Timeout(connect=3, read=5))
        self._calendar = get_calendar("XNYS")
        self._clock = clock
        self._instruments = catalog or EquityCatalog()
        self._fallback = fallback
        self._permissions = PermissionGate()
        self._feed = "sip"
        self._history: dict[str, CachedFeed[DailyBar]] = {}
        self._retry_after: dict[str, float] = {}
        self._paused_until = float("-inf")
        self._lock = Lock()

    def instruments(self) -> tuple[Instrument, ...]:
        return self._instruments.instruments()

    def _pause_for_limit(self, response: HTTPResponse) -> None:
        try:
            reset_at = int(response.headers.get("X-RateLimit-Reset", "0"))
        except ValueError:
            reset_at = 0
        try:
            retry_after = Retry().get_retry_after(response) or 0
        except InvalidHeader:
            retry_after = 0
        self._paused_until = max(reset_at, self._clock().timestamp() + max(RETRY_SECONDS, retry_after))

    def _load_bars(self, symbol: str, expected: date) -> list[DailyBar] | None:
        dates = self._calendar.sessions_window(expected.isoformat(), -HISTORY_SESSIONS).date
        sessions = set(dates)
        fields = {
            "symbols": symbol, "timeframe": "1Day", "feed": self._feed, "adjustment": "split", "limit": "1000",
            "start": datetime.combine(dates[0], time.min, NEW_YORK).isoformat(),
            # 可读交易日的收盘时间已经越过免费 SIP 的 15 分钟延迟。
            "end": self._calendar.session_close(expected.isoformat()).isoformat(),
        }
        bars: dict[date, DailyBar] = {}
        seen: set[str] = set()
        feeds = (self._feed, "iex") if self._feed == "sip" else ("iex",)
        for feed in feeds:
            capability = f"bars:{feed}"
            if not self._permissions.allowed(capability):
                continue
            fields["feed"] = feed
            bars.clear()
            fields.pop("page_token", None)
            while True:
                response = self._http.request("GET", BARS_URL, fields=fields, headers=self._headers, retries=False, redirect=False)
                if response.status in (401, 403, 451):
                    self._permissions.block(capability, response.status, retry_after=response_retry_after(response))
                    if feed == "sip":
                        break
                    self._history.clear()
                    self._paused_until = self._clock().timestamp() + RETRY_SECONDS
                    return None
                if response.status == 429:
                    self._permissions.block(capability, response.status, retry_after=response_retry_after(response))
                    self._pause_for_limit(response)
                    return None
                if response.status != 200:
                    return None

                payload = response.json()
                by_symbol = payload["bars"]
                if by_symbol is not None and not isinstance(by_symbol, dict):
                    raise ValueError("Invalid Alpaca bars")
                page = by_symbol.get(symbol, []) if by_symbol else []
                if not isinstance(page, list):
                    raise ValueError("Invalid Alpaca bars")
                for item in page:
                    stamp = datetime.fromisoformat(item["t"])
                    if stamp.tzinfo is None:
                        raise ValueError("Alpaca bar timestamp needs a timezone")
                    session = stamp.astimezone(NEW_YORK).date()
                    if session in sessions and session not in bars:
                        bars[session] = DailyBar(
                            sessionDate=session, open=item["o"], high=item["h"], low=item["l"], close=item["c"], volume=item["v"],
                        )
                token = payload["next_page_token"]
                if token is None or len(bars) == HISTORY_SESSIONS:
                    self._permissions.success(capability)
                    self._feed = feed
                    return [bars[day] for day in dates if day in bars]
                if not isinstance(token, str) or not token or token in seen:
                    raise ValueError("Invalid Alpaca page token")
                seen.add(token)
                fields["page_token"] = token
        return [bars[day] for day in dates if day in bars]

    def _series(self, symbol: str, now: datetime, expected: date) -> CachedFeed[DailyBar] | None:
        cached = self._history.get(symbol)
        if cached is not None and _coverage(cached.rows) == (expected, HISTORY_SESSIONS):
            return cached
        tick = now.timestamp()
        if tick < self._paused_until or tick < self._retry_after.get(symbol, float("-inf")):
            return cached
        self._retry_after[symbol] = tick + RETRY_SECONDS
        try:
            rows = self._load_bars(symbol, expected)
        except (HTTPError, OSError, KeyError, TypeError, ValueError):
            rows = None
        if rows is not None and (cached is None or _coverage(rows) >= _coverage(cached.rows)):
            self._history[symbol] = CachedFeed(now, rows)
        return self._history.get(symbol)

    def intraday_price(self, instrument_id: str) -> IntradayPrice | None:
        """读取最近几根常规交易时段的 SIP 分钟线，预留一分钟的上游延迟余量。"""
        symbol = self._instruments[instrument_id].symbol
        now = self._clock().astimezone(UTC)
        window = delayed_equity_window(self._calendar, now)
        if window is None:
            return None
        start, end = window

        with self._lock:
            if now.timestamp() < self._paused_until:
                return None
            try:
                feed = self._feed if self._feed == "iex" else "sip"
                capability = f"intraday:{feed}"
                if not self._permissions.allowed(capability):
                    feed = "iex"
                    capability = "intraday:iex"
                fields = {
                    "symbols": symbol, "timeframe": "1Min", "feed": feed, "adjustment": "split", "limit": "10",
                    "start": start.isoformat(), "end": end.isoformat(),
                }
                response = self._http.request("GET", BARS_URL, fields=fields, headers=self._headers, retries=False, redirect=False)
                if response.status == 429:
                    self._permissions.block(capability, response.status, retry_after=response_retry_after(response))
                    self._pause_for_limit(response)
                if response.status in (401, 403, 451):
                    self._permissions.block(capability, response.status, retry_after=response_retry_after(response))
                    if feed == "sip":
                        feed, capability = "iex", "intraday:iex"
                        response = self._http.request("GET", BARS_URL, fields={**fields, "feed": feed},
                                                      headers=self._headers, retries=False, redirect=False)
                        if response.status == 200:
                            self._permissions.success(capability)
                        else:
                            self._permissions.block(capability, response.status, retry_after=response_retry_after(response))
                            return None
                    else:
                        return None
                if response.status != 200:
                    return None
                self._permissions.success(capability)
                quotes = []
                for row in (response.json()["bars"] or {}).get(symbol, []):
                    stamp = datetime.fromisoformat(row["t"])
                    close = float(row["c"])
                    through = stamp + timedelta(minutes=1)
                    if stamp.tzinfo and start <= stamp and through <= end and isfinite(close) and close > 0:
                        quotes.append(IntradayPrice(through.astimezone(UTC), close))
                return max(quotes, key=lambda quote: quote.through, default=None)
            except (HTTPError, OSError, AttributeError, KeyError, TypeError, ValueError, OverflowError):
                return None

    def snapshot(self, instrument_id: str, *, include_news: bool = True) -> MarketData:
        symbol = self._instruments[instrument_id].symbol
        with self._lock:
            now = self._clock().astimezone(UTC)
            expected = last_completed_equity_session(self._calendar, now)
            market = self._series(symbol, now, expected)

        bars = market.rows if market is not None else []
        if self._fallback is None:
            news = []
            news_meta = SourceMeta(source="none", fetchedAt=None, through=None, status="unavailable")
        else:
            coverage = _coverage(bars)
            fallback = self._fallback.snapshot(instrument_id, include_bars=coverage != (expected, HISTORY_SESSIONS),
                                               include_news=include_news)
            if _coverage(fallback.bars) > coverage:
                return fallback
            news, news_meta = fallback.news, fallback.news_meta

        through = None
        if bars:
            last = bars[-1].sessionDate
            through = self._calendar.session_close(last.isoformat()).to_pydatetime()
            status = "fresh" if last == expected else "stale"
        elif market is not None and last_completed_equity_session(self._calendar, market.fetched_at) == expected:
            status = "empty"
        else:
            status = "unavailable"
        return MarketData(
            bars=bars, news=news, news_meta=news_meta,
            market_meta=SourceMeta(source="alpaca", fetchedAt=market.fetched_at if market else None, through=through, status=status),
        )
