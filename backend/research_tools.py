"""A single, permission-aware registry for analyst data tools.

The registry deliberately exposes structured read operations.  Models never receive
database handles, provider objects, credentials, or arbitrary URLs.
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime
import inspect
import sqlite3
from typing import Any, Literal
from collections.abc import Awaitable, Callable

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .models import BarEvidence, IndicatorEvidence, NewsEvidence
from .polymarket_source import UpstreamUnavailable
from .research_analysis import key, probability_mark
from .research_models import AgentToolDefinition, EvidenceItem, PolymarketEvidence
from .research_risk import portfolio_review


class ToolArguments(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class EmptyArguments(ToolArguments):
    pass


class InstrumentArguments(ToolArguments):
    instrumentId: str = Field(min_length=1, max_length=48)


class LimitArguments(ToolArguments):
    limit: int = Field(default=10, ge=1, le=50)


class SearchEventsArguments(ToolArguments):
    query: str = Field(default="", max_length=120)
    limit: int = Field(default=10, ge=1, le=50)


class MacroArguments(ToolArguments):
    series: str = Field(min_length=1, max_length=32)
    limit: int = Field(default=12, ge=1, le=120)


class ReplayArguments(InstrumentArguments):
    horizon: int = Field(default=5, ge=1, le=60)


class PortfolioArguments(ToolArguments):
    sessions: int = Field(default=60, ge=20, le=120)
    days: int = Field(default=30, ge=1, le=365)


class PredictionListArguments(ToolArguments):
    topic: Literal["finance", "economy", "crypto"] | None = None
    limit: int = Field(default=20, ge=1, le=50)


class PredictionDetailArguments(ToolArguments):
    conditionId: str = Field(pattern=r"^0x[0-9a-fA-F]{64}$")


class PredictionHistoryArguments(PredictionDetailArguments):
    outcome: int = Field(default=0, ge=0, le=1)
    interval: Literal["1d", "1w", "1m"] = "1w"


@dataclass(frozen=True)
class ToolContext:
    engine: Any
    scopes: frozenset[str]
    now: datetime
    prediction_markets: Any | None = None


@dataclass(frozen=True)
class RegisteredTool:
    name: str
    description: str
    arguments: type[BaseModel]
    handler: Callable[[ToolContext, BaseModel], "ToolOutput | Awaitable[ToolOutput]"]
    scopes: tuple[str, ...] = ("public",)
    read_only: bool = True

    def definition(self) -> AgentToolDefinition:
        return AgentToolDefinition(
            name=self.name,
            description=self.description,
            inputSchema=self.arguments.model_json_schema(),
            readOnly=self.read_only,
            scopes=list(self.scopes),
        )


class ToolOutput(BaseModel):
    status: str = "ok"
    data: Any = None
    evidence: list[EvidenceItem] = Field(default_factory=list)
    error: str | None = None
    limitations: list[str] = Field(default_factory=list)
    # Only tools that verified quote quality may populate this list. Directory prices are indicative.
    currentQuoteIds: list[str] = Field(default_factory=list)


class ResearchToolRegistry:
    def __init__(self, tools: list[RegisteredTool] | None = None):
        self._tools = {tool.name: tool for tool in (tools or [])}

    def register(self, tool: RegisteredTool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"duplicate_research_tool:{tool.name}")
        self._tools[tool.name] = tool

    def definitions(self) -> list[AgentToolDefinition]:
        return [tool.definition() for tool in self._tools.values()]

    def get(self, name: str) -> RegisteredTool | None:
        return self._tools.get(name)

    def prepare(self, name: str, arguments: dict[str, Any], context: ToolContext):
        tool = self._tools.get(name)
        if tool is None:
            return ToolOutput(status="error", error="unknown_tool")
        if not tool.read_only or not set(tool.scopes).issubset(context.scopes):
            return ToolOutput(status="error", error="scope_denied")
        try:
            return tool, tool.arguments.model_validate(arguments)
        except ValidationError:
            return ToolOutput(status="error", error="invalid_arguments")

    def call(self, name: str, arguments: dict[str, Any], context: ToolContext) -> ToolOutput:
        resolved = self.prepare(name, arguments, context)
        if isinstance(resolved, ToolOutput):
            return resolved
        tool, parsed = resolved
        try:
            output = tool.handler(context, parsed)
            if inspect.isawaitable(output):
                if inspect.iscoroutine(output):
                    output.close()
                return ToolOutput(status="error", error="tool_unavailable")
            return output if isinstance(output, ToolOutput) else ToolOutput(data=output)
        except KeyError:
            return ToolOutput(status="error", error="not_found")
        except (OSError, ValueError, RuntimeError, TypeError, AttributeError, sqlite3.Error, UpstreamUnavailable):
            return ToolOutput(status="error", error="tool_unavailable")

    async def acall(self, name: str, arguments: dict[str, Any], context: ToolContext) -> ToolOutput:
        resolved = self.prepare(name, arguments, context)
        if isinstance(resolved, ToolOutput):
            return resolved
        return await self.execute(*resolved, context)

    @staticmethod
    async def execute(tool: RegisteredTool, parsed: BaseModel, context: ToolContext) -> ToolOutput:
        try:
            if inspect.iscoroutinefunction(tool.handler):
                output = await tool.handler(context, parsed)
            else:
                output = await asyncio.to_thread(tool.handler, context, parsed)
            return output if isinstance(output, ToolOutput) else ToolOutput(data=output)
        except KeyError:
            return ToolOutput(status="error", error="not_found")
        except (OSError, ValueError, RuntimeError, TypeError, AttributeError, sqlite3.Error, UpstreamUnavailable):
            return ToolOutput(status="error", error="tool_unavailable")


def _overview_payload(overview):
    # Bar/indicator values are referenced through the evidence array. Never send archive links or news URLs.
    payload = overview.model_dump(mode="json", include={"instrument", "marketMeta", "newsMeta"})
    payload["sessions"] = len(overview.bars)
    payload["lastCompleted"] = str(overview.bars[-1].sessionDate) if overview.bars else None
    return payload


def _evidence_from_overview(overview) -> list[EvidenceItem]:
    bars = {item.sessionDate: item for item in overview.bars}
    indicators = {item.sessionDate: item for item in overview.indicators}
    news = {item.id: item for item in overview.news}
    recent_dates = set(sorted(bars)[-30:])
    quote = overview.instrument.quote or overview.instrument.currency
    crypto = overview.instrument.assetClass == "crypto"
    items = []
    for reference in overview.evidence:
        if isinstance(reference, BarEvidence):
            if reference.sessionDate not in recent_dates:
                continue
            bar = bars.get(reference.sessionDate)
            if bar is None:
                continue
            items.append(EvidenceItem(
                id=reference.id, kind="price", title=f"{overview.instrument.symbol} 收盘价 · {reference.sessionDate}",
                source=overview.marketMeta.source, observedAt=overview.marketMeta.through,
                eventDate=reference.sessionDate, instruments=[overview.instrument.id], value=bar.close,
                unit=quote, detail="已完成 UTC 日的收盘价。" if crypto else "已完成交易日的复权日线收盘价。",
            ))
        elif isinstance(reference, IndicatorEvidence):
            if reference.sessionDate not in recent_dates:
                continue
            indicator = indicators.get(reference.sessionDate)
            value = getattr(indicator, reference.metric, None) if indicator else None
            if value is None:
                continue
            items.append(EvidenceItem(
                id=reference.id, kind="calculation", title=f"{overview.instrument.symbol} {reference.metric} · {reference.sessionDate}",
                source="richman:indicators", observedAt=overview.marketMeta.through,
                eventDate=reference.sessionDate, instruments=[overview.instrument.id], value=value,
                unit={"dayChangePct": "%", "relativeVolume20": "倍", "rsi14": "点",
                      "volumeAvg20": "成交量"}.get(reference.metric, quote),
                detail="由同一份日线概览按固定公式计算。",
            ))
        elif isinstance(reference, NewsEvidence):
            article = news.get(reference.newsId)
            if article is None:
                continue
            items.append(EvidenceItem(
                id=reference.id, kind="news", title=article.title,
                source="demo" if overview.newsMeta.source == "demo" else article.publisher,
                publishedAt=article.publishedAt, url=str(article.url), instruments=[overview.instrument.id],
                detail="新闻正文需通过对应的安全来源链接查看。", nature="report",
            ))
    return items


def _instrument(context: ToolContext, args: InstrumentArguments) -> ToolOutput:
    if args.instrumentId not in context.engine.instruments:
        return ToolOutput(status="error", error="instrument_not_found")
    overview = context.engine.overview(args.instrumentId)
    if overview is None:
        return ToolOutput(status="error", error="overview_unavailable")
    evidence = context.engine.news_archive.enrich(_evidence_from_overview(overview), context.engine.now())
    meta = overview.marketMeta
    fresh = meta.status == "fresh" and meta.through is not None and meta.through <= context.now
    latest = overview.bars[-1].sessionDate if overview.bars else None
    quotes = [item.id for item in evidence if fresh and item.kind == "price" and item.eventDate == latest]
    notes = [] if quotes else ["日线缺失或已过期，只能作为历史资料。"]
    if overview.newsMeta.status != "fresh":
        notes.append("没有最新的新闻数据，不能据此推断没有新公告。")
    return ToolOutput(data=_overview_payload(overview), evidence=evidence, currentQuoteIds=quotes, limitations=notes)


def _crypto_overview(context: ToolContext, args: InstrumentArguments) -> ToolOutput:
    instrument = context.engine.instruments.get(args.instrumentId)
    if instrument is None:
        return ToolOutput(status="error", error="instrument_not_found")
    if instrument.assetClass != "crypto":
        return ToolOutput(status="error", error="crypto_instrument_required")
    return _instrument(context, args)


def _instruments(context: ToolContext, _args: EmptyArguments) -> ToolOutput:
    return ToolOutput(data=[item.model_dump(mode="json") for item in context.engine.instruments.values()])


def _crypto_instruments(context: ToolContext, _args: EmptyArguments) -> ToolOutput:
    return ToolOutput(data=[item.model_dump(mode="json") for item in context.engine.instruments.values()
                            if item.assetClass == "crypto"])


def _latest_report(context: ToolContext, _args: EmptyArguments) -> ToolOutput:
    report = context.engine.store.latest()
    if report is None:
        return ToolOutput(data=None, limitations=["暂无已归档研究报告。"])
    data = report.model_dump(mode="json", include={"id", "createdAt", "period", "method"})
    data["signalTypes"] = [signal.kind for signal in report.signals]
    data["observations"] = len(report.evidence)
    return ToolOutput(data=data, evidence=report.evidence[:60],
                      limitations=["归档观测固定在报告生成时点，不能代替当前报价。"])


def _history(context: ToolContext, args: LimitArguments) -> ToolOutput:
    return ToolOutput(data=[item.model_dump(mode="json", include={"id", "createdAt", "period", "method"})
                            for item in context.engine.store.history(args.limit)])


def _events(context: ToolContext, args: SearchEventsArguments) -> ToolOutput:
    query = args.query.casefold()
    events = context.engine.store.events(args.limit * 2)
    selected = [item for item in events if not query or query in item.title.casefold()][:args.limit]
    evidence = [item for event in selected for item in event.evidence]
    return ToolOutput(
        data=[event.model_dump(mode="json", include={"title", "firstPublishedAt", "instruments"}) for event in selected],
        evidence=evidence,
    )


def _macro(context: ToolContext, args: MacroArguments) -> ToolOutput:
    rows = context.engine.store.macro_updates(args.series)[:args.limit]
    evidence = context.engine.store.evidence([evidence_id for _, evidence_id, _ in rows])
    by_id = {item.id: item for item in evidence}
    return ToolOutput(
        data=[{"series": args.series, "observation": title, "observed": observed}
              for title, evidence_id, observed in rows],
        evidence=[by_id[evidence_id] for _, evidence_id, _ in rows if evidence_id in by_id],
    )


def _replay(context: ToolContext, args: ReplayArguments) -> ToolOutput:
    snapshot = context.engine.store.snapshot(args.instrumentId)
    if snapshot is None:
        return ToolOutput(data=None, limitations=["暂无该标的的归档行情。"])
    result = context.engine.store.price_replay(snapshot, args.horizon, 3)
    return ToolOutput(data=result.model_dump(mode="json"), evidence=_evidence_from_overview(snapshot))


def _portfolio(context: ToolContext, args: PortfolioArguments) -> ToolOutput:
    if "portfolio" not in context.scopes:
        return ToolOutput(status="error", error="scope_denied")
    review = portfolio_review(
        context.engine.store,
        context.now,
        args.sessions,
        args.days,
        public_store=context.engine.public_store,
    )
    return ToolOutput(
        data=review.model_dump(mode="json", exclude={"groups": {"__all__": {"members": {"__all__": {"dailyReturnsPct"}}}}}),
        limitations=["组合风险结果依赖当前本地持仓和可用行情归档。"],
    )


def _prediction_evidence(market, *, label: str, stamp: datetime | None, value: float | None,
                         detail: str, mode: str, rules: str | None = None) -> EvidenceItem:
    return EvidenceItem(
        id=key("polymarket", market.source, market.conditionId, label, stamp, value, mode, rules, market.marketEndUtc),
        kind="probability", title=f"{market.question} · {label}",
        source=market.source, observedAt=stamp, url=market.marketUrl, value=value,
        unit="probability" if value is not None else None, detail=detail,
        polymarket=PolymarketEvidence(conditionId=market.conditionId, marketEndUtc=market.marketEndUtc,
                                      rulesText=rules, association=None),
    )


async def _prediction_list(context: ToolContext, args: PredictionListArguments) -> ToolOutput:
    if context.prediction_markets is None:
        return ToolOutput(status="error", error="prediction_markets_unavailable")
    markets = (await context.prediction_markets.list(args.topic))[:args.limit]
    evidence = []
    for item in markets:
        preview = item.preview
        evidence.append(_prediction_evidence(
            item, label=item.outcomeLabels[0], stamp=preview.updatedAt if preview else None,
            value=preview.outcomePrices[0] if preview and preview.outcomePrices else None,
            detail="目录预览仅用于选取市场，需读取详情核对盘口和规则。", mode="listing",
        ))
    return ToolOutput(data=[item.model_dump(mode="json", include={
        "conditionId", "question", "tradingStatus", "marketEndUtc", "outcomeLabels",
    }) for item in markets], evidence=evidence)


async def _prediction_detail(context: ToolContext, args: PredictionDetailArguments) -> ToolOutput:
    if context.prediction_markets is None:
        return ToolOutput(status="error", error="prediction_markets_unavailable")
    market = await context.prediction_markets.detail(args.conditionId.lower())
    if market is None:
        return ToolOutput(status="error", error="prediction_market_not_found")
    evidence = []
    current = []
    for outcome in market.outcomes:
        stamp = outcome.bookAt if outcome.method == "midpoint" else outcome.tradeAt
        quote = probability_mark(market, outcome.label, context.now)
        usable = (quote and quote[0].status == "fresh" and quote[0].quality == "midpoint"
                  and market.tradingStatus == "open" and (not market.marketEndUtc or context.now < market.marketEndUtc))
        note = ("报价不可用，保留规则、澄清和结算资料。" if outcome.impliedProbability is None else
                "有效盘口中点，按 0 到 1 记录。" if usable else "仅供参考的报价，不能作为当前有效盘口中点。")
        item = _prediction_evidence(market, label=outcome.label, stamp=stamp or outcome.asOf,
                                    value=outcome.impliedProbability, detail=note, mode=outcome.method,
                                    rules=market.rulesText)
        evidence.append(item)
        if usable:
            current.append(item.id)
    data = market.model_dump(mode="json", include={
        "conditionId", "question", "marketEndUtc", "tradingStatus", "resolutionStatus", "settlementResult",
        "clarifications", "resolutionSourceName", "outcomes",
    })
    return ToolOutput(data=data, evidence=evidence, currentQuoteIds=current,
                      limitations=[] if current else ["此市场没有合格的当前盘口，仍可核对判定规则与结算状态。"])


async def _prediction_history(context: ToolContext, args: PredictionHistoryArguments) -> ToolOutput:
    if context.prediction_markets is None:
        return ToolOutput(status="error", error="prediction_markets_unavailable")
    history = await context.prediction_markets.history(args.conditionId.lower(), args.outcome, args.interval)
    if history is None:
        return ToolOutput(status="error", error="prediction_history_not_found")
    if not history.points:
        return ToolOutput(data={"points": 0}, limitations=["区间内没有历史报价。"])
    points = history.points
    evidence = [
        EvidenceItem(
            id=key("polymarket-history", history.conditionId, history.assetId, point.observedAt, point.price),
            title=f"{history.label} · 历史概率 · {point.observedAt:%Y-%m-%d %H:%M} UTC",
            kind="probability", source="polymarket", observedAt=point.observedAt, value=point.price,
            unit="probability", url=f"/prediction-markets/{history.conditionId}",
            detail=f"历史点数 {len(points)}，区间 {args.interval}。不代表当前报价。",
        ) for point in ([points[0], points[-1]] if len(points) > 1 else points)
    ]
    return ToolOutput(data={"conditionId": history.conditionId, "points": len(points), "interval": args.interval},
                      evidence=evidence)


def build_research_tool_registry(engine) -> ResearchToolRegistry:
    registry = ResearchToolRegistry()
    registry.register(RegisteredTool("list_instruments", "列出当前已注册的股票、加密资产和其他标的。", EmptyArguments, _instruments))
    registry.register(RegisteredTool("list_crypto_instruments", "列出当前已注册的加密资产。", EmptyArguments, _crypto_instruments))
    registry.register(RegisteredTool("get_instrument_overview", "读取一个标的的行情、指标、新闻和证据概览。", InstrumentArguments, _instrument))
    registry.register(RegisteredTool("get_crypto_overview", "读取一个加密资产的日线、指标和证据概览。", InstrumentArguments, _crypto_overview))
    registry.register(RegisteredTool("get_latest_report", "读取最近一份归档研究报告及其证据。", EmptyArguments, _latest_report))
    registry.register(RegisteredTool("get_research_history", "读取最近的研究报告摘要。", LimitArguments, _history))
    registry.register(RegisteredTool("search_financial_events", "按标题搜索已归档财务事件和对应证据。", SearchEventsArguments, _events))
    registry.register(RegisteredTool("get_macro_updates", "读取一个宏观序列的归档观测期。", MacroArguments, _macro))
    registry.register(RegisteredTool("run_price_replay", "用归档行情执行确定性的价格回放。", ReplayArguments, _replay))
    registry.register(RegisteredTool("get_portfolio_risk", "读取组合波动、回撤和风险窗口分析。", PortfolioArguments, _portfolio, ("portfolio",)))
    registry.register(RegisteredTool("list_prediction_markets", "读取 Polymarket 可用二元市场目录。", PredictionListArguments, _prediction_list))
    registry.register(RegisteredTool("get_prediction_market", "读取一个 Polymarket 市场的规则、盘口和结算信息。", PredictionDetailArguments, _prediction_detail))
    registry.register(RegisteredTool("get_prediction_market_history", "读取一个 Polymarket 结果的历史概率。", PredictionHistoryArguments, _prediction_history))
    return registry
