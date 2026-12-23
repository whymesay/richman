from collections import deque
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from hashlib import sha256
from statistics import fmean
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

from exchange_calendars import ExchangeCalendar, get_calendar

from .models import (
    BarEvidence,
    DailyBar,
    DailyIndicators,
    Evidence,
    ExtendedSession,
    IndicatorEvidence,
    IndicatorName,
    Instrument,
    News,
    NewsEvidence,
    Overview,
    OverviewData,
    SourceMeta,
)


DISPLAY_SESSIONS = 252
HISTORY_SESSIONS = DISPLAY_SESSIONS + 49
NEW_YORK = ZoneInfo("America/New_York")
NEWS_WINDOW = timedelta(days=7)
NEWS_LIMIT = 20
EQUITY_BAR_DELAY = timedelta(minutes=20)
LIVE_QUOTE_MAX_AGE = timedelta(seconds=90)
INDICATORS: tuple[IndicatorName, ...] = ("dayChangePct", "sma20", "sma50", "volumeAvg20", "relativeVolume20", "rsi14", "atr14")
VOLUME_PERIOD = 20
WILDER_PERIOD = 14
type ProviderIndicator = Literal["sma20", "sma50", "rsi14"]
type ProviderIndicators = Mapping[ProviderIndicator, Mapping[date, float]]

US_EQUITY_INSTRUMENTS = tuple(
    Instrument(id=f"{mic}:{symbol}", symbol=symbol, name=name, mic=mic, currency="USD", timezone="America/New_York")
    for mic, symbol, name in (
        ("XNAS", "AAPL", "Apple"),
        ("XNAS", "MSFT", "Microsoft"),
        ("XNAS", "NVDA", "NVIDIA"),
        ("XNAS", "AMZN", "Amazon"),
        ("XNAS", "GOOGL", "Alphabet"),
        ("XNAS", "META", "Meta Platforms"),
        ("XNAS", "TSLA", "Tesla"),
        ("XNYS", "IBM", "IBM"),
        ("XNYS", "JPM", "JPMorgan Chase"),
        ("XNYS", "KO", "Coca-Cola"),
        ("XNAS", "QQQ", "Invesco QQQ Trust"),
        ("XNAS", "SOXX", "iShares Semiconductor ETF"),
        ("ARCX", "SPY", "SPDR S&P 500 ETF Trust"),
        ("XNAS", "MU", "Micron Technology"),
        ("XNAS", "WDC", "Western Digital"),
        ("XNAS", "TLT", "iShares 20+ Year Treasury Bond ETF"),
        ("XNAS", "AMD", "Advanced Micro Devices"),
        ("XNAS", "MRVL", "Marvell Technology"),
        ("XNAS", "ARM", "Arm Holdings"),
        ("XNAS", "ALAB", "Astera Labs"),
    )
)


class EquityCatalog:
    """One installation's confirmed symbols, shared by all its quote providers."""

    def __init__(self, added: Iterable[Instrument] = ()):
        self._items = {item.id: item for item in (*US_EQUITY_INSTRUMENTS, *added)}

    def instruments(self) -> tuple[Instrument, ...]:
        return tuple(self._items.values())

    def __getitem__(self, instrument_id: str) -> Instrument:
        return self._items[instrument_id]

    def include(self, item: Instrument) -> None:
        # Each ongoing scan keeps its previous view of the catalog.
        self._items = self._items | {item.id: item}


@lru_cache(maxsize=16)
def equity_calendar(year: int) -> ExchangeCalendar:
    return get_calendar("XNYS", start=f"{year - 1:04}-12-01", end=f"{year + 1:04}-02-01")


@lru_cache(maxsize=8)
def equity_hours(day: date) -> tuple[datetime, datetime, datetime]:
    calendar = equity_calendar(day.year)
    session = calendar.date_to_session(day, direction="next")
    return (calendar.session_open(session).to_pydatetime(), calendar.session_close(session).to_pydatetime(),
            calendar.session_open(calendar.next_session(session)).to_pydatetime())


MarketPhase = Literal["premarket", "intraday", "close"]


def extended_hours(day: date) -> tuple[datetime, datetime]:
    return datetime.combine(day, time(4), NEW_YORK), datetime.combine(day, time(20), NEW_YORK)


@dataclass(frozen=True)
class EquityWindow:
    opens: datetime
    closes: datetime
    next_open: datetime
    next_change: datetime
    phase: MarketPhase
    extended: ExtendedSession | None = None


def equity_window(now: datetime) -> EquityWindow:
    """One calendar for quotes, the dashboard's default period and the next client refresh."""
    opens, closes, following = equity_hours(now.astimezone(NEW_YORK).date())
    early, late = extended_hours(opens.astimezone(NEW_YORK).date())
    if now < early:
        return EquityWindow(opens, closes, opens, early, "close")
    if now < opens:
        return EquityWindow(opens, closes, opens, opens, "premarket", "premarket")
    if now < closes:
        return EquityWindow(opens, closes, following, closes, "intraday")
    if now < late:
        return EquityWindow(opens, closes, following, late, "close", "afterhours")
    tomorrow, _ = extended_hours(following.astimezone(NEW_YORK).date())
    return EquityWindow(opens, closes, following, tomorrow, "close")


def last_completed_equity_session(calendar: ExchangeCalendar, now: datetime) -> date:
    today = now.astimezone(NEW_YORK).date()
    label = today.isoformat()
    if calendar.is_session(label) and now >= calendar.session_close(label) + EQUITY_BAR_DELAY:
        return today
    return calendar.date_to_session((today - timedelta(days=1)).isoformat(), direction="previous").date()


def current_price_session(
    asset_class: Literal["equity", "crypto"], now: datetime, *, completed_equity: bool = False,
) -> date:
    """Use today's open for current pricing, or the last published close for daily studies."""
    if asset_class == "crypto":
        return now.astimezone(UTC).date() - timedelta(days=1)
    today = now.astimezone(NEW_YORK).date()
    calendar = equity_calendar(today.year)
    label = today.isoformat()
    if not completed_equity and calendar.is_session(label) and now >= calendar.session_open(label):
        return today
    return last_completed_equity_session(calendar, now)


def delayed_equity_window(calendar: ExchangeCalendar, now: datetime) -> tuple[datetime, datetime] | None:
    day = now.astimezone(NEW_YORK).date().isoformat()
    if not calendar.is_session(day):
        return None
    closes = calendar.session_close(day).to_pydatetime()
    end = min(closes, (now - timedelta(minutes=16)).replace(second=0, microsecond=0))
    start = max(calendar.session_open(day).to_pydatetime(), end - timedelta(minutes=5))
    return (start, end) if start < end and now < closes + EQUITY_BAR_DELAY else None


@dataclass(frozen=True)
class IntradayPrice:
    through: datetime
    price: float


@dataclass(frozen=True)
class MarketData:
    bars: Sequence[DailyBar]
    news: Sequence[News]
    market_meta: SourceMeta
    news_meta: SourceMeta
    provider_indicators: ProviderIndicators | None = None


class MarketDataProvider(Protocol):
    def instruments(self) -> Sequence[Instrument]: ...

    def snapshot(self, instrument_id: str) -> MarketData:
        """Load normalized split-adjusted bars, news and source status for an instrument."""
        ...


def _us_session_positions(history: list[DailyBar]) -> dict[date, int]:
    first, last = history[0].sessionDate, history[-1].sessionDate
    calendar = get_calendar("XNYS")
    if first < calendar.first_session.date() or last > calendar.last_session.date():
        calendar = get_calendar("XNYS", start=min(first, calendar.first_session.date()),
                                end=max(last, calendar.last_session.date()))
    return {session.date(): index for index, session in enumerate(calendar.sessions_in_range(first, last))}


def daily_indicators(
    history: list[DailyBar], *, equity: bool, provider_indicators: ProviderIndicators | None,
) -> list[DailyIndicators]:
    if not history:
        return []
    positions = _us_session_positions(history) if equity else {}
    provider_sma20 = provider_indicators.get("sma20", {}) if provider_indicators is not None else None
    provider_sma50 = provider_indicators.get("sma50", {}) if provider_indicators is not None else None
    provider_rsi = provider_indicators.get("rsi14", {}) if provider_indicators is not None else None
    closes = [bar.close for bar in history]
    volumes: deque[float] = deque(maxlen=VOLUME_PERIOD)
    display_start = max(0, len(history) - DISPLAY_SESSIONS)
    segment_start = 0
    previous_position = None
    gain = loss = true_range = 0.0
    rows = []
    for index, bar in enumerate(history):
        visible = index >= display_start
        average_volume = relative_volume = rsi = atr = None
        position = positions.get(bar.sessionDate) if equity else bar.sessionDate.toordinal()
        if previous_position is None or position != previous_position + 1:
            segment_start = index
            volumes.clear()
            gain = loss = true_range = 0.0
        previous_position = position

        changes = index - segment_start
        if changes:
            previous_close = closes[index - 1]
            # Seed with an arithmetic mean, then apply Wilder's smoothing.
            divisor = min(changes, WILDER_PERIOD)
            if provider_rsi is None:
                change = bar.close - previous_close
                gain += (max(change, 0.0) - gain) / divisor
                loss += (max(-change, 0.0) - loss) / divisor
            distance = max(bar.high - bar.low, abs(bar.high - previous_close), abs(bar.low - previous_close))
            true_range += (distance - true_range) / divisor
            if visible and changes >= WILDER_PERIOD:
                atr = round(true_range, 6)
                if provider_rsi is not None:
                    rsi = provider_rsi.get(bar.sessionDate)
                else:
                    rsi = round(100 * gain / (gain + loss), 6) if gain or loss else 50.0

        if visible and len(volumes) == VOLUME_PERIOD:
            average_volume = fmean(volumes)
            if bar.volume is not None and average_volume > 0:
                relative_volume = round(bar.volume / average_volume, 6)
        if bar.volume is None:
            volumes.clear()
        else:
            volumes.append(bar.volume)

        if not visible:
            continue
        samples = index - segment_start + 1
        sma20 = sma50 = None
        if samples >= 20:
            sma20 = provider_sma20.get(bar.sessionDate) if provider_sma20 is not None else round(fmean(closes[index - 19:index + 1]), 6)
        if samples >= 50:
            sma50 = provider_sma50.get(bar.sessionDate) if provider_sma50 is not None else round(fmean(closes[index - 49:index + 1]), 6)
        rows.append(DailyIndicators(
            sessionDate=bar.sessionDate,
            dayChangePct=round((closes[index] / closes[index - 1] - 1) * 100, 6) if samples >= 2 else None,
            sma20=sma20,
            sma50=sma50,
            volumeAvg20=round(average_volume, 6) if average_volume is not None else None,
            relativeVolume20=relative_volume,
            rsi14=rsi,
            atr14=atr,
        ))
    return rows


def recent_news(data: MarketData) -> list[News]:
    end = data.news_meta.fetchedAt
    if end is None or data.news_meta.status in ("empty", "unavailable"):
        return []

    return latest_news(sorted(data.news, key=lambda article: (article.publishedAt, article.id), reverse=True), end)


def latest_news(newest_first: Iterable[News], end: datetime) -> list[News]:
    start = end - NEWS_WINDOW
    found = []
    ids, urls = set(), set()
    for article in newest_first:
        if article.publishedAt > end:
            continue
        if article.publishedAt < start:
            break
        url = str(article.url)
        if article.id in ids or url in urls:
            continue
        ids.add(article.id)
        urls.add(url)
        found.append(article)
        if len(found) == NEWS_LIMIT:
            break
    return found


def empty_source(meta: SourceMeta) -> SourceMeta:
    status = "unavailable" if meta.status == "unavailable" else "empty"
    return meta.model_copy(update={"through": None, "status": status})


def evidence_id(snapshot_id: str, kind: str, key: str) -> str:
    return f"{kind}:{snapshot_id}:{key}"


def overview_for(instrument: Instrument, data: MarketData) -> Overview:
    history = []
    if data.market_meta.status in ("fresh", "stale"):
        by_session = {bar.sessionDate: bar for bar in data.bars}
        history = sorted(by_session.values(), key=lambda bar: bar.sessionDate)[-HISTORY_SESSIONS:]
    bars = history[-DISPLAY_SESSIONS:]
    indicators = daily_indicators(history, equity=instrument.assetClass == "equity", provider_indicators=data.provider_indicators)
    news = recent_news(data)
    market_meta = data.market_meta if bars else empty_source(data.market_meta)
    news_meta = (
        data.news_meta.model_copy(update={"through": news[0].publishedAt})
        if news else empty_source(data.news_meta)
    )
    return _assemble_overview(instrument, bars, indicators, news, market_meta, news_meta)


def with_archived_market(current: Overview, archived: Overview) -> Overview | None:
    """Reuse the full price history and its warmed indicators, independently of current news."""
    if (current.instrument != archived.instrument or current.marketMeta.source != archived.marketMeta.source
            or current.marketMeta.venue != archived.marketMeta.venue or len(archived.bars) < 2):
        return None
    dates = [bar.sessionDate for bar in archived.bars]
    if dates != [point.sessionDate for point in archived.indicators] or dates != sorted(set(dates)):
        return None
    if current.instrument.assetClass == "equity":
        if dates != list(_us_session_positions(archived.bars)):
            return None
    elif (dates[-1] - dates[0]).days != len(dates) - 1:
        return None
    # A split or correction in the overlapping history invalidates reuse.
    prices = {bar.sessionDate: bar.close for bar in archived.bars}
    if not current.bars or current.bars[-1].sessionDate not in prices or any(
        prices[bar.sessionDate] != bar.close for bar in current.bars if bar.sessionDate in prices
    ):
        return None
    combined = _assemble_overview(current.instrument, archived.bars, archived.indicators, current.news,
                                  archived.marketMeta, current.newsMeta)
    return combined.model_copy(update={"archivedNews": current.archivedNews})


def _assemble_overview(
    instrument: Instrument, bars: list[DailyBar], indicators: list[DailyIndicators], news: list[News],
    market_meta: SourceMeta, news_meta: SourceMeta,
) -> Overview:
    overview = OverviewData(
        instrument=instrument,
        bars=bars,
        indicators=indicators,
        news=news,
        marketMeta=market_meta,
        newsMeta=news_meta,
    )
    # Refreshing the same visible data should preserve the snapshot and its citations.
    content = overview.model_dump_json(exclude={"marketMeta": {"fetchedAt"}, "newsMeta": {"fetchedAt"}})
    snapshot_id = sha256(content.encode()).hexdigest()
    evidence: list[Evidence] = [
        BarEvidence(
            id=evidence_id(snapshot_id, "bar", bar.sessionDate.isoformat()), kind="bar", sessionDate=bar.sessionDate
        )
        for bar in bars
    ]
    if indicators:
        last = indicators[-1]
        evidence.extend(
            IndicatorEvidence(
                id=evidence_id(snapshot_id, "indicator", metric), kind="indicator",
                sessionDate=last.sessionDate, metric=metric,
            )
            for metric in INDICATORS if getattr(last, metric) is not None
        )
    evidence.extend(
        NewsEvidence(id=evidence_id(snapshot_id, "news", article.id), kind="news", newsId=article.id)
        for article in news
    )
    return Overview(
        instrument=instrument,
        bars=bars,
        indicators=indicators,
        news=news,
        marketMeta=market_meta,
        newsMeta=news_meta,
        snapshotId=snapshot_id,
        evidence=evidence,
    )
