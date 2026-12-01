from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from statistics import fmean
from typing import Protocol

from .models import (
    BarEvidence,
    DailyBar,
    DailyIndicators,
    Evidence,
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
NEWS_WINDOW = timedelta(days=7)
NEWS_LIMIT = 20
INDICATORS: tuple[IndicatorName, ...] = ("dayChangePct", "sma20", "sma50")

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
    )
)


@dataclass(frozen=True)
class MarketData:
    bars: Sequence[DailyBar]
    news: Sequence[News]
    market_meta: SourceMeta
    news_meta: SourceMeta


class MarketDataProvider(Protocol):
    def instruments(self) -> Sequence[Instrument]: ...

    def snapshot(self, instrument_id: str) -> MarketData:
        """Load normalized split-adjusted bars, news and source status for an instrument."""
        ...


def daily_indicators(history: list[DailyBar]) -> list[DailyIndicators]:
    closes = [bar.close for bar in history]
    rows = []
    for index in range(max(0, len(history) - DISPLAY_SESSIONS), len(history)):
        rows.append(DailyIndicators(
            sessionDate=history[index].sessionDate,
            dayChangePct=round((closes[index] / closes[index - 1] - 1) * 100, 6) if index else None,
            sma20=round(fmean(closes[index - 19:index + 1]), 6) if index >= 19 else None,
            sma50=round(fmean(closes[index - 49:index + 1]), 6) if index >= 49 else None,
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
    indicators = daily_indicators(history)
    news = recent_news(data)
    market_meta = data.market_meta if bars else empty_source(data.market_meta)
    news_meta = (
        data.news_meta.model_copy(update={"through": news[0].publishedAt})
        if news else empty_source(data.news_meta)
    )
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
