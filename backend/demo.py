from datetime import UTC, date, datetime, timedelta
from math import exp
from random import Random
from typing import NamedTuple

from .market import US_EQUITY_INSTRUMENTS, MarketData, evidence_id
from .models import BriefContent, BriefItem, DailyBar, Instrument, News, Overview, SourceMeta


DEMO_SOURCE = "demo"
DEMO_NEWS_PUBLISHER = "Richman 联调样例"
DEMO_FETCHED_AT = datetime(2026, 12, 1, 5, tzinfo=UTC)
DEMO_LAST_CLOSE = datetime(2026, 11, 30, 21, tzinfo=UTC)
DEMO_FIRST_SESSION = date(2025, 9, 1)
DEMO_HOLIDAYS = frozenset(map(date.fromisoformat, (
    "2025-09-01", "2025-11-27", "2025-12-25", "2026-01-01", "2026-01-19", "2026-02-16",
    "2026-04-03", "2026-05-25", "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26",
)))


class DemoArticle(NamedTuple):
    news: News
    body: str


def sample_history(
    sessions: list[date], seed: int, last: float, previous: float, *, crypto: bool = False,
) -> tuple[DailyBar, ...]:
    """A reproducible, wholly synthetic path with a shared market factor and asset-specific noise."""
    factor = Random(903 if crypto else 351)
    noise = Random(seed)
    volatility = 0.019 if crypto else 0.009
    closes = [last, previous]
    while len(closes) < len(sessions):
        change = 0.0009 + volatility * (factor.gauss(0, 0.62) + noise.gauss(0, 0.85))
        closes.append(round(closes[-1] * exp(-change), 2))
    closes.reverse()
    bars = []
    for i, (day, close) in enumerate(zip(sessions, closes, strict=True)):
        before = closes[max(0, i - 1)]
        opening = before if crypto else round(before * exp(noise.gauss(0, 0.0038)), 2)
        volume = noise.uniform(0.55, 1.25) + abs(close / before - 1) / volatility * 0.32
        bars.append(DailyBar(
            sessionDate=day, open=opening, close=close,
            high=round(max(opening, close) * (1 + noise.uniform(.001, volatility)), 2),
            low=round(min(opening, close) * (1 - noise.uniform(.001, volatility)), 2),
            volume=700 if crypto else round(volume * 2_500_000),
        ))
    return tuple(bars)


def demo_bars(seed: int) -> tuple[DailyBar, ...]:
    days = (DEMO_FIRST_SESSION + timedelta(days=i) for i in range((DEMO_LAST_CLOSE.date() - DEMO_FIRST_SESSION).days + 1))
    sessions = [day for day in days if day.weekday() < 5 and day not in DEMO_HOLIDAYS]

    def anchor(index: int) -> float:
        return round(85 + seed * 17 + index * 0.13 + ((index * 7 + seed) % 19 - 9) * 0.29, 2)

    return sample_history(sessions, seed, anchor(len(sessions) - 1), anchor(len(sessions) - 2))


def demo_articles(symbol: str) -> tuple[DemoArticle, ...]:
    prefix = symbol.lower()
    return (
        DemoArticle(
            News(
                id=f"{prefix}-outlook",
                title=f"{symbol} 样例｜市场关注下一次经营展望",
                publisher=DEMO_NEWS_PUBLISHER,
                url=f"/api/v1/demo/news/{prefix}-outlook",
                publishedAt=DEMO_FETCHED_AT - timedelta(hours=10),
                providerSentiment="neutral",
            ),
            "在这篇虚构报道中，研究员计划在下一次公司公告发布后，核对收入展望和经营成本。",
        ),
        DemoArticle(
            News(
                id=f"{prefix}-supply",
                title=f"{symbol} 样例｜研究员关注供应商交付节奏",
                publisher=DEMO_NEWS_PUBLISHER,
                url=f"/api/v1/demo/news/{prefix}-supply",
                publishedAt=DEMO_FETCHED_AT - timedelta(days=4),
            ),
            "在这篇虚构报道中，研究员列出交付周期作为后续跟踪项，样例没有给出实际交付数据。",
        ),
    )


class DemoUsEquityProvider:
    def __init__(self) -> None:
        self._snapshots: dict[str, MarketData] = {}
        self.articles: dict[str, DemoArticle] = {}
        for seed, instrument in enumerate(US_EQUITY_INSTRUMENTS):
            articles = demo_articles(instrument.symbol)
            self.articles.update((article.news.id, article) for article in articles)
            self._snapshots[instrument.id] = MarketData(
                bars=demo_bars(seed),
                news=tuple(article.news for article in articles),
                market_meta=SourceMeta(
                    source=DEMO_SOURCE, fetchedAt=DEMO_FETCHED_AT, through=DEMO_LAST_CLOSE, status="fresh",
                ),
                news_meta=SourceMeta(
                    source=DEMO_SOURCE, fetchedAt=DEMO_FETCHED_AT, through=articles[0].news.publishedAt, status="fresh",
                ),
            )

    def instruments(self) -> tuple[Instrument, ...]:
        return US_EQUITY_INSTRUMENTS

    def snapshot(self, instrument_id: str) -> MarketData:
        return self._snapshots[instrument_id]


def demo_brief(overview: Overview) -> BriefContent:
    is_demo = overview.marketMeta.source == overview.newsMeta.source == DEMO_SOURCE
    method = "本地样例规则" if is_demo else "本地规则"
    result = BriefContent(
        observations=[], risks=[], nextChecks=[], limitations=[f"解读由{method}生成。"],
    )
    snapshot_id = overview.snapshotId
    if overview.bars:
        bar = overview.bars[-1]
        indicators = overview.indicators[-1]
        bar_id = evidence_id(snapshot_id, "bar", bar.sessionDate.isoformat())
        if overview.marketMeta.status == "stale":
            result.limitations.append(f"行情已过期，指标截至 {bar.sessionDate}。")
        text = f"{bar.sessionDate} 收盘价为 {bar.close:,.2f} {overview.instrument.currency}。"
        citations = [bar_id]
        if indicators.dayChangePct is not None:
            text += f"较上一交易日变动 {indicators.dayChangePct:+.2f}%。"
            citations.append(evidence_id(snapshot_id, "indicator", "dayChangePct"))
        if indicators.relativeVolume20 is not None:
            text += f"成交量为前 20 日均量的 {indicators.relativeVolume20:.2f} 倍。"
            citations.append(evidence_id(snapshot_id, "indicator", "relativeVolume20"))
        else:
            result.limitations.append("相对成交量需要当日成交量和此前连续 20 日的成交量，且均量须大于零。")
        result.observations.append(BriefItem(text=text, evidenceIds=citations))
        result.risks.append(BriefItem(text="单日行情不足以确认趋势是否延续。", evidenceIds=citations))
        if indicators.rsi14 is not None:
            result.observations.append(BriefItem(
                text=f"RSI(14) 为 {indicators.rsi14:.2f}。",
                evidenceIds=[evidence_id(snapshot_id, "indicator", "rsi14")],
            ))
        else:
            result.limitations.append("RSI(14) 暂无可用值，需连续日线和可用的指标数据。")
        if indicators.atr14 is not None:
            result.observations.append(BriefItem(
                text=f"ATR(14) 为 {indicators.atr14:.2f} {overview.instrument.currency}。",
                evidenceIds=[evidence_id(snapshot_id, "indicator", "atr14")],
            ))
        else:
            result.limitations.append("ATR(14) 需要至少 15 根连续日线。")
        if indicators.sma20 is not None:
            sma_id = evidence_id(snapshot_id, "indicator", "sma20")
            result.nextChecks.append(BriefItem(
                text=f"下一交易日收盘后，比较收盘价与更新后的 20 日均线（当前为 {indicators.sma20:.2f}）。",
                evidenceIds=[bar_id, sma_id],
            ))
        else:
            result.limitations.append("20 日均线暂无可用值，需足够的连续交易日和可用的指标数据。")
    else:
        result.limitations.append("当前快照没有可引用的日线。")

    if overview.news:
        article = overview.news[0]
        citations = [evidence_id(snapshot_id, "news", article.id)]
        result.observations.append(BriefItem(text=f"最新新闻为「{article.title}」。", evidenceIds=citations))
        result.risks.append(BriefItem(text="该报道的消息仍需通过公司公告核实。", evidenceIds=citations))
        result.nextChecks.append(BriefItem(text="打开原文，核对发布时间，并找出对应的公司公告。", evidenceIds=citations))
    else:
        result.limitations.append("近七天没有可引用的新闻。")
    return result
