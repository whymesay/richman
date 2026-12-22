"""Short-lived, read-only session charts. Never write unfinished prices to daily history."""

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from math import isfinite
from time import monotonic
from urllib.parse import quote

from yfinance.data import YfData

from .market import LIVE_QUOTE_MAX_AGE, NEW_YORK, EquityWindow, equity_calendar, equity_window, extended_hours
from .models import ExtendedQuote, ExtendedQuoteKind, Instrument, IntradayPoint, IntradaySeries, LatestQuote
from .quote_vendors import FEED_ERRORS, TIMEOUT, FeedLocks, _yahoo_ticker


CLOCK_SKEW = timedelta(seconds=30)
MINUTE = timedelta(minutes=1)


@dataclass(frozen=True)
class SessionData:
    series: IntradaySeries | None = None
    quote: LatestQuote | None = None
    snapshot: LatestQuote | None = None


def _extended_price(
    data: SessionData, window: EquityWindow, price: IntradayPoint | LatestQuote, source: str, kind: ExtendedQuoteKind,
) -> ExtendedQuote:
    series = data.series
    # A streaming vendor may report an after-hours percentage *since today's close*.
    # Only the same feed's session reference can establish the full daily move.
    previous = (series.previousClose if series and series.source == source
                and series.sessionDate == window.opens.astimezone(NEW_YORK).date() else None)
    # During the wait for the completed daily bar, the provider can already publish a
    # closing auction. A 15:59 trade or the final minute candle is not that auction.
    regular = data.quote
    if not (window.extended == "afterhours" and regular and regular.source == source
            and window.closes <= regular.asOf <= window.closes + CLOCK_SKEW and regular.asOf < price.asOf):
        regular = None
    return ExtendedQuote(
        session=window.extended, source=source, asOf=price.asOf, price=price.price, kind=kind,
        dayChangePct=(price.price / previous - 1) * 100 if previous else None,
        regularClose=regular, previousClose=previous,
    )


def _current_extended(stamp: datetime, window: EquityWindow, now: datetime) -> bool:
    if not window.extended or not timedelta(0) <= now - stamp <= LIVE_QUOTE_MAX_AGE:
        return False
    if window.extended == "premarket":
        early, _ = extended_hours(window.opens.astimezone(NEW_YORK).date())
        return stamp >= early
    # The first seconds can contain a late closing auction. Only the provider's explicitly
    # identified regularMarketPrice can establish the regular close during that overlap.
    return stamp > window.closes + CLOCK_SKEW


def extended_quote(data: SessionData, now: datetime) -> ExtendedQuote | None:
    """Use the newest valid observation, keeping a provider snapshot separate from the chart."""
    series = data.series
    window = equity_window(now)
    snapshot = data.snapshot
    if snapshot and _current_extended(snapshot.asOf, window, now) and (
        not series or snapshot.asOf > series.points[-1].asOf
    ):
        return _extended_price(data, window, snapshot, snapshot.source, "snapshot")
    if not window.extended or not series or series.sessionDate != now.astimezone(NEW_YORK).date():
        return None
    last = series.points[-1]
    if last.phase != window.extended or not timedelta(0) <= now - last.asOf <= LIVE_QUOTE_MAX_AGE:
        return None
    return _extended_price(data, window, last, series.source, "minute")


def streamed_quote(
    trade: LatestQuote, now: datetime, cached_session: Callable[[], SessionData] | None = None,
) -> LatestQuote | None:
    """Classify the actual trade time before delivering a live or replayed print."""
    window = equity_window(now)
    if window.opens <= trade.asOf < window.closes and now >= window.opens:
        return trade
    if not _current_extended(trade.asOf, window, now):
        return None
    data = cached_session() if cached_session else SessionData()
    return _extended_price(data, window, trade, trade.source, "trade")


@dataclass
class _Slot:
    expires: float = 0
    result: SessionData = SessionData()


class SessionCache:
    """Coalesce the chart and polling requests for a symbol, without locking other symbols."""

    def __init__(
        self, read: Callable[[Instrument, datetime], SessionData], *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ):
        self._read = read
        self._clock = clock
        self._locks = FeedLocks()
        self._slot = lru_cache(maxsize=64)(lambda _: _Slot())

    def peek(self, instrument: Instrument) -> SessionData:
        # Readers only need the immutable session reference. Never wait on a chart download.
        return self._slot(instrument.id).result

    def get(self, instrument: Instrument) -> SessionData:
        with self._locks.for_key(instrument.id):
            slot = self._slot(instrument.id)
            if monotonic() >= slot.expires:
                try:
                    with self._locks.upstream:
                        slot.result = self._read(instrument, self._clock())
                except FEED_ERRORS:
                    slot.result = SessionData()
                slot.expires = monotonic() + 15
            return slot.result


def _valid(value: object) -> bool:
    return type(value) in (float, int) and isfinite(value) and value > 0


def _timestamp(value: object, now: datetime) -> datetime | None:
    if type(value) is not int or not 0 < value <= (now + CLOCK_SKEW).timestamp():
        return None
    return datetime.fromtimestamp(value, UTC)


def _trailing_snapshot(row: dict, stamps: list, now: datetime) -> LatestQuote | None:
    # Yahoo may append one instantaneous price with its own timestamp after the minute bars.
    # A normal minute start (even if it only has one price) is never an instantaneous quote.
    if not stamps or not (stamp := _timestamp(stamps[-1], now)) or not stamp.second or stamp > now:
        return None
    fields = [row.get(key) for key in ("open", "high", "low", "close")]
    if not all(isinstance(values, list) and len(values) == len(stamps) and _valid(values[-1]) for values in fields):
        return None
    price = fields[0][-1]
    if not all(values[-1] == price for values in fields) or any(
        type(value) is not int or value >= stamps[-1] for value in stamps[:-1]
    ):
        return None
    return LatestQuote(source="yfinance", price=price, asOf=stamp, dayChangePct=None)


def yahoo_session(instrument: Instrument, now: datetime) -> SessionData:
    symbol = _yahoo_ticker(instrument)
    payload = YfData().get_raw_json(
        f"https://query2.finance.yahoo.com/v8/finance/chart/{quote(symbol, safe='')}",
        params={"range": "1d", "interval": "1m", "includePrePost": "true"}, timeout=TIMEOUT,
    )
    results = payload["chart"]["result"]
    if not isinstance(results, list) or len(results) != 1:
        return SessionData()
    row = results[0]
    meta = row["meta"]
    if (meta.get("symbol") != symbol or meta.get("currency") != instrument.currency
            or meta.get("dataGranularity") != "1m" or meta.get("exchangeTimezoneName") != "America/New_York"):
        return SessionData()
    previous = meta.get("previousClose") or meta.get("chartPreviousClose")
    previous = previous if _valid(previous) else None
    price = meta.get("regularMarketPrice")
    traded = _timestamp(meta.get("regularMarketTime"), now)
    latest = None
    if _valid(price) and traded:
        change = (price / previous - 1) * 100 if previous else None
        latest = LatestQuote(source="yfinance", price=price, asOf=traded, dayChangePct=change)

    # Yahoo labels a bar with its start. The final tick in the array is often a still-open minute.
    indicators = row.get("indicators", {}).get("quote")
    stamps = row.get("timestamp")
    if not isinstance(indicators, list) or not indicators or not isinstance(stamps, list):
        return SessionData(quote=latest)
    closes = indicators[0].get("close")
    if not isinstance(closes, list) or len(closes) != len(stamps) or len(stamps) > 1500:
        return SessionData(quote=latest)
    snapshot = _trailing_snapshot(indicators[0], stamps, now)
    samples = {}
    for stamp, close in zip(stamps, closes, strict=True):
        start = _timestamp(stamp, now)
        if start and not start.second and start + MINUTE <= now and _valid(close):
            samples[start] = close
    if not samples:
        return SessionData(quote=latest, snapshot=snapshot)
    day = max(samples).astimezone(NEW_YORK).date()
    calendar = equity_calendar(now.astimezone(NEW_YORK).year)
    if (now.date() - day).days > 10 or not calendar.is_session(day.isoformat()):
        return SessionData(quote=latest)
    opens = calendar.session_open(day.isoformat()).to_pydatetime()
    closes_at = calendar.session_close(day.isoformat()).to_pydatetime()
    # Before the open, the last regular trade can belong to the previous session. When verified,
    # that close is the comparison for today's premarket prices, not the provider's older baseline.
    if latest and now < opens:
        prior = calendar.previous_session(day.isoformat())
        close = calendar.session_close(prior).to_pydatetime()
        if close - LIVE_QUOTE_MAX_AGE <= latest.asOf <= close + CLOCK_SKEW:
            previous = latest.price
    earliest, latest_end = extended_hours(day)
    points = [
        IntradayPoint(asOf=start + MINUTE, price=close,
                      phase="premarket" if start < opens else "regular" if start < closes_at else "afterhours")
        for start, close in sorted(samples.items()) if earliest <= start < latest_end
    ]
    if not points:
        return SessionData(quote=latest)
    return SessionData(quote=latest, snapshot=snapshot, series=IntradaySeries(
        instrumentId=instrument.id, source="yfinance", sessionDate=day, intervalMinutes=1,
        previousClose=previous, points=points,
    ))


def crypto_session(
    instrument: Instrument, source: str, now: datetime, candles: Iterable[Sequence[int | float | None]],
) -> IntradaySeries | None:
    start = now.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    boundary = int(start.timestamp()) * 1000
    step = 300_000
    through = int(now.timestamp()) * 1000
    points = {}
    previous = None
    for candle in candles:
        if not isinstance(candle, (list, tuple)) or len(candle) < 5 or not _valid(candle[4]):
            continue
        stamp = candle[0]
        if type(stamp) is not int or stamp % step or stamp + step > through:
            continue
        if stamp + step == boundary:
            previous = candle[4]
        elif stamp >= boundary:
            points[stamp] = IntradayPoint(
                asOf=datetime.fromtimestamp((stamp + step) / 1000, UTC), price=candle[4], phase="utc",
            )
    if not points:
        return None
    return IntradaySeries(
        instrumentId=instrument.id, source=source, sessionDate=start.date(), intervalMinutes=5,
        previousClose=previous, points=[points[key] for key in sorted(points)],
    )
