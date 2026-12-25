"""A conservative, evidence-linked decision layer for the personal dashboard.

The autopilot is deliberately read-only. It turns the latest archived research report,
the local portfolio ledger, and the latest available snapshots into a small set of
reviewable actions. It never places an order and it never hides stale or demo data.
"""

from datetime import UTC, date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import AnyHttpUrl, BaseModel, Field, FiniteFloat

from .market import EQUITY_BAR_DELAY, NEW_YORK, equity_calendar, evidence_id, last_completed_equity_session
from .models import Overview
from .research import ResearchEngine
from .research_analysis import BENCHMARK_ID, DEFAULT_ASSETS, current_mark_status
from .research_api import Engine
from .research_metrics import PositionAnalysis, analyze_portfolio
from .research_autonomy import topic_page
from .research_models import AgentTopicPage, MarketMark, ResearchReport
from .research_positions import PositionLedger
from .research_selection import archived_selections
from .research_push import WebPushService
from .research_store import ResearchConflict
from .vendor_config import demo_data_enabled


router = APIRouter(prefix="/api/v1/research/autopilot", tags=["AI autopilot"])


ACTION_LIMIT = 24

ActionKind = Literal["consider_buy", "consider_reduce", "hold", "watch", "review"]
Confidence = Literal["low", "medium", "high"]
Horizon = Literal["1m", "1y"]
NotificationLevel = Literal["priority", "attention", "info"]
RiskProfile = Literal["defensive", "balanced", "growth"]
BaseCurrency = Literal["USD", "CNY", "HKD", "EUR", "JPY", "GBP"]


DEFAULT_PREFERENCES = {
    "riskProfile": "balanced",
    "baseCurrency": "USD",
    "maxPositionWeightPct": 25.0,
    "buyThresholdPct": 2.0,
    "reduceThresholdPct": 2.5,
    "notifyBrowser": True,
}


class AutopilotPreferences(BaseModel):
    revision: int = Field(ge=0)
    riskProfile: RiskProfile
    baseCurrency: BaseCurrency = "USD"
    maxPositionWeightPct: FiniteFloat = Field(ge=5, le=100)
    buyThresholdPct: FiniteFloat = Field(gt=0, le=20)
    reduceThresholdPct: FiniteFloat = Field(gt=0, le=20)
    notifyBrowser: bool = True


class PushSubscriptionKeys(BaseModel):
    p256dh: str = Field(min_length=16, max_length=256)
    auth: str = Field(min_length=8, max_length=256)


class PushSubscription(BaseModel):
    endpoint: AnyHttpUrl
    expirationTime: FiniteFloat | None = None
    keys: PushSubscriptionKeys


class PushRegistration(BaseModel):
    registered: bool
    failed: bool


class PushConfig(BaseModel):
    keepSubscription: bool = False
    enabled: bool
    publicKey: str | None
    subscribed: bool
    subscriptionCount: int = Field(ge=0)
    failedCount: int = Field(ge=0)
    lastSentAt: datetime | None = None
    lastError: str | None = None
    updatedAt: datetime | None = None


class PushSendResult(BaseModel):
    sent: int = Field(ge=0)
    removed: int = Field(ge=0)


class PushCleanupResult(BaseModel):
    removed: int = Field(ge=0)
    subscriptionCount: int = Field(ge=0)


class AutopilotAction(BaseModel):
    id: str
    instrumentId: str
    symbol: str
    name: str
    action: ActionKind
    confidence: Confidence
    horizon: Horizon
    score: FiniteFloat = Field(ge=0, le=100)
    headline: str
    rationale: str
    invalidation: str
    evidenceIds: list[str] = Field(default_factory=list, max_length=12)
    reportEvidenceIds: list[str] = Field(max_length=12)
    asOf: datetime | None
    dataStatus: Literal["fresh", "stale", "demo", "missing"]
    positionWeightPct: FiniteFloat | None = Field(default=None, ge=0, le=100)
    positionCapPct: FiniteFloat = Field(ge=5, le=100)
    return1mPct: FiniteFloat | None = None
    return1yPct: FiniteFloat | None = None
    trend: Literal["up", "down", "mixed", "unknown"] = "unknown"


class AutopilotFxRate(BaseModel):
    quote: BaseCurrency
    rate: FiniteFloat = Field(gt=0)
    day: date
    source: Literal["frankfurter", "alpha_vantage", "demo"]
    status: Literal["fresh", "stale"]


class AutopilotNotification(BaseModel):
    id: str
    level: NotificationLevel
    kind: Literal["price", "thesis", "calendar", "data"]
    title: str
    detail: str
    instrumentIds: list[str] = Field(default_factory=list, max_length=12)
    action: str
    dueAt: datetime | None
    evidenceIds: list[str] = Field(default_factory=list, max_length=12)


class AutopilotThesis(BaseModel):
    thesisId: str
    title: str
    status: Literal["watch", "supported", "challenged", "invalidated"]
    action: Literal["maintain", "increase_review", "reduce_risk", "rebuild"]
    summary: str
    nextCheck: str | None
    instrumentIds: list[str] = Field(default_factory=list, max_length=16)
    evidenceIds: list[str] = Field(default_factory=list, max_length=12)


class AutopilotCheckpoint(BaseModel):
    horizon: Horizon
    dueAt: datetime
    title: str
    checklist: list[str] = Field(min_length=1, max_length=6)


class AutopilotPortfolio(BaseModel):
    baseCurrency: BaseCurrency
    marketValue: FiniteFloat | None
    dayStartAt: datetime | None
    dayEndAt: datetime | None
    dayPnl: FiniteFloat | None
    dayReturnRatio: FiniteFloat | None
    unrealizedPnl: FiniteFloat | None
    unrealizedReturnRatio: FiniteFloat | None
    positionCount: int = Field(ge=0)
    pricedPositionCount: int = Field(ge=0)
    stalePositionCount: int = Field(ge=0)
    missingPositionCount: int = Field(ge=0)
    fxMissingPositionCount: int = Field(ge=0)
    riskMarketValue: FiniteFloat
    riskCoverageRatio: FiniteFloat | None
    riskPositionCount: int = Field(ge=0)
    fxStatus: Literal["fresh", "mixed", "missing", "demo"]
    fxRates: list[AutopilotFxRate] = Field(default_factory=list, max_length=8)
    fxMissingCurrencies: list[str] = Field(default_factory=list, max_length=6)
    concentration: list[dict[str, FiniteFloat | str]] = Field(default_factory=list, max_length=5)
    positionWeights: dict[str, FiniteFloat] = Field(default_factory=dict)
    limitations: list[str] = Field(default_factory=list, max_length=8)


class AutopilotDashboard(BaseModel):
    generatedAt: datetime
    asOf: datetime
    dataMode: Literal["demo", "live"]
    automatic: bool
    reportId: str | None
    reportPeriod: str | None
    reportResearch: AgentTopicPage | None = None
    method: Literal["rules", "local_model"]
    freshness: Literal["fresh", "mixed", "stale", "missing"]
    preferences: AutopilotPreferences
    portfolio: AutopilotPortfolio
    actions: list[AutopilotAction] = Field(max_length=ACTION_LIMIT)
    notifications: list[AutopilotNotification] = Field(max_length=24)
    theses: list[AutopilotThesis] = Field(max_length=16)
    checkpoints: list[AutopilotCheckpoint] = Field(min_length=3, max_length=3)
    limitations: list[str] = Field(default_factory=list, max_length=12)


def _confidence(score: float) -> Confidence:
    return "high" if score >= 72 else "medium" if score >= 48 else "low"


def _preferences(engine: ResearchEngine) -> AutopilotPreferences:
    revision, saved = engine.store.autopilot_preferences()
    values = {**DEFAULT_PREFERENCES, **(saved or {})}
    return AutopilotPreferences.model_validate({**values, "revision": revision})


def _status(mark: MarketMark | None, *, demo: bool) -> Literal["fresh", "stale", "demo", "missing"]:
    if mark is None:
        return "missing"
    if demo:
        return "demo"
    return mark.status if mark.status in ("fresh", "stale") else "missing"


def _mark_from_snapshot(snapshot: Overview) -> MarketMark | None:
    """Use the latest daily data when the chosen report did not cover this symbol."""
    if not snapshot.bars or not snapshot.indicators:
        return None
    instrument_id = snapshot.instrument.id
    bar = snapshot.bars[-1]
    indicator = next((row for row in reversed(snapshot.indicators) if row.sessionDate == bar.sessionDate), None)
    return MarketMark(
        id=instrument_id,
        name=snapshot.instrument.name,
        category="crypto" if snapshot.instrument.assetClass == "crypto" else "equity",
        value=bar.close,
        unit=snapshot.instrument.quote or snapshot.instrument.currency,
        move=indicator.dayChangePct if indicator else None,
        moveUnit="percent",
        asOf=snapshot.marketMeta.through,
        date=bar.sessionDate,
        source=snapshot.marketMeta.source,
        status=snapshot.marketMeta.status,
        evidenceId=evidence_id(snapshot.snapshotId, "indicator", "dayChangePct"),
    )


def _long_term_metrics(
    engine: ResearchEngine, instrument_id: str, report: ResearchReport | None,
    snapshot_cache: dict[str, Overview] | None = None,
) -> tuple[float | None, float | None, Literal["up", "down", "mixed", "unknown"], list[str]]:
    """Return conservative trailing returns and trend evidence from one snapshot.

    Use 21 equity sessions or 30 crypto days for the month. A one-year return is only
    reported when the visible series spans at least 300 calendar days. This keeps
    short or crypto-only histories from being presented as a full-year result.
    """
    snapshot = snapshot_cache.get(instrument_id) if snapshot_cache is not None else None
    if snapshot is None and report:
        snapshot = engine.store.report_snapshot(report.id, instrument_id)
        if snapshot is not None and snapshot_cache is not None:
            snapshot_cache[instrument_id] = snapshot
    if snapshot is None or not snapshot.bars:
        return None, None, "unknown", []
    bars = sorted(snapshot.bars, key=lambda item: item.sessionDate)
    latest = bars[-1]

    def trailing_return(lookback: int) -> tuple[float | None, str | None]:
        if len(bars) <= lookback:
            return None, None
        baseline = bars[-lookback - 1]
        if baseline.close <= 0:
            return None, None
        return (latest.close / baseline.close - 1) * 100, evidence_id(snapshot.snapshotId, "bar", baseline.sessionDate.isoformat())

    one_month, month_evidence = trailing_return(30 if snapshot.instrument.assetClass == "crypto" else 21)
    one_year = None
    year_evidence = None
    if len(bars) >= 200 and (latest.sessionDate - bars[0].sessionDate).days >= 300:
        baseline = bars[0]
        if baseline.close > 0:
            one_year = (latest.close / baseline.close - 1) * 100
            year_evidence = evidence_id(snapshot.snapshotId, "bar", baseline.sessionDate.isoformat())

    latest_indicator = next(
        (indicator for indicator in reversed(snapshot.indicators) if indicator.sessionDate == latest.sessionDate),
        None,
    )
    trend: Literal["up", "down", "mixed", "unknown"] = "unknown"
    trend_evidence: list[str] = []
    if latest_indicator is not None and latest_indicator.sma50 is not None:
        trend_evidence.append(evidence_id(snapshot.snapshotId, "indicator", "sma50"))
        above_sma50 = latest.close >= latest_indicator.sma50
        if one_month is None:
            trend = "up" if above_sma50 else "down"
        elif above_sma50 and one_month >= 0:
            trend = "up"
        elif not above_sma50 and one_month <= 0:
            trend = "down"
        else:
            trend = "mixed"
    return one_month, one_year, trend, [item for item in (month_evidence, year_evidence, *trend_evidence) if item]


def _valuation_sources(engine: ResearchEngine) -> tuple[PositionLedger, dict[str, Overview]]:
    with engine.store.connect() as db:
        ledger, snapshots = engine.store.priced_ledger(db, BENCHMARK_ID)
    # A fresh installation has no archived research snapshot yet. Pull only the
    # local holdings so the dashboard can still show a useful
    # valuation without running a full research job.
    for instrument_id in (position.instrumentId for position in ledger.positions):
        if instrument_id in snapshots or instrument_id not in engine.instruments:
            continue
        try:
            snapshots[instrument_id] = engine.overview(instrument_id)
        except Exception:
            continue
    if not demo_data_enabled():
        snapshots = {key: snapshot for key, snapshot in snapshots.items() if snapshot.marketMeta.source != "demo"}
    return ledger, snapshots


def _portfolio(
    engine: ResearchEngine, now: datetime, base_currency: BaseCurrency = "USD", *,
    sources: tuple[PositionLedger, dict[str, Overview]] | None = None,
) -> AutopilotPortfolio:
    ledger, snapshots = sources if sources is not None else _valuation_sources(engine)
    analysis = analyze_portfolio(ledger.positions, snapshots, snapshots.get(BENCHMARK_ID), now=now, completed_equity=True)
    rows = analysis.positions
    valued = [row for row in rows if row.marketValue is not None and row.currency]
    currencies = {row.currency for row in valued if row.currency is not None}
    supported_currencies = {"USD", "CNY", "HKD", "EUR", "JPY", "GBP"}
    fx_missing: set[str] = {currency for currency in currencies if currency not in supported_currencies}
    needed = tuple(sorted(({*currencies, base_currency} & supported_currencies) - {"USD"}))
    if currencies == {base_currency}:
        needed = ()
    references = engine.fx.references(needed) if needed else {}
    rates: dict[str, float] = {"USD": 1.0}
    fresh_rates: dict[str, float] = {"USD": 1.0}
    fx_rows: list[AutopilotFxRate] = []
    fx_stale = False
    for currency in needed:
        reference = references.get(currency)
        if reference is None or not reference.points or reference.status == "unavailable":
            fx_missing.add(currency)
            continue
        point = reference.points[-1]
        rates[currency] = point.rate
        if reference.status == "fresh":
            fresh_rates[currency] = point.rate
        else:
            fx_stale = True
        fx_rows.append(AutopilotFxRate(
            quote=currency, rate=point.rate, day=point.day, source=reference.source,
            status="fresh" if reference.status == "fresh" else "stale",
        ))

    def factor(currency: str | None, available: dict[str, float]) -> float | None:
        if currency == base_currency:
            return 1.0
        if currency is None or currency not in available or base_currency not in available:
            return None
        return available[base_currency] / available[currency]

    # A common reference FX rate on both legs measures the price change only.
    # Never silently treat a missing cost or a different session as a zero return.
    converted: list[tuple[PositionAnalysis, float]] = []
    risk_values: dict[str, float] = {}
    for row in valued:
        rate = factor(row.currency, rates)
        if rate is None:
            continue
        converted.append((row, rate))
        if row.status in ("fresh", "demo") and factor(row.currency, fresh_rates) is not None:
            risk_values[row.instrumentId] = row.marketValue * rate
    market_value = sum(row.marketValue * rate for row, rate in converted)
    complete = bool(rows) and len(converted) == len(rows)
    cost = unrealized = None
    if complete and all(row.entryPrice is not None and row.unrealizedPnl is not None for row in rows):
        cost = sum(row.quantity * row.entryPrice * rate for row, rate in converted)
        unrealized = sum(row.unrealizedPnl * rate for row, rate in converted)

    day_start = day_end = day_pnl = start_value = None
    if complete and len(risk_values) == len(rows) and all(row.day and row.priceAt for row in rows):
        intervals = {(row.day.startAt, row.priceAt) for row in rows}
        if len(intervals) == 1:
            day_start, day_end = intervals.pop()
            start_value = sum(row.day.startMarketValue * rate for row, rate in converted)
            day_pnl = sum(row.day.pnl * rate for row, rate in converted)

    risk_market_value = sum(risk_values.values())
    weights = {key: value / risk_market_value for key, value in risk_values.items() if risk_market_value > 0}
    concentration = [
        {"instrumentId": key, "weightRatio": weight}
        for key, weight in sorted(weights.items(), key=lambda item: -item[1])[:5]
    ]
    limitations = []
    if fx_missing:
        limitations.append(f"缺少 {', '.join(sorted(fx_missing))} 的有效汇率。市值只含能折算的持仓。")
    elif fx_stale:
        limitations.append("部分汇率已过期。市值使用最近可用值，过期汇率不参与风险权重。")
    if len(risk_values) < len(rows):
        limitations.append("部分持仓缺少有效行情或汇率，暂停依赖组合权重的判断。")
    if analysis.demoPositionCount:
        limitations.append("部分持仓使用样例行情，自动驾驶只用于验证流程。")
    if currencies - {base_currency}:
        limitations.append("成本和市值按同一参考汇率折算，损益不含汇兑变化和税费。")
    if rows:
        limitations.append("单日损益使用持仓数量和同一起止时刻的完整日线计算。日线区间不一致或缺失时不合计。")
    fx_status = "demo" if demo_data_enabled() and not fx_stale and not fx_missing else "missing" if fx_missing else "mixed" if fx_stale else "fresh"
    return AutopilotPortfolio(
        baseCurrency=base_currency, marketValue=market_value if converted or not rows else None,
        dayStartAt=day_start, dayEndAt=day_end, dayPnl=day_pnl,
        dayReturnRatio=day_pnl / start_value if start_value else None,
        unrealizedPnl=unrealized, unrealizedReturnRatio=unrealized / cost if cost else None,
        positionCount=len(ledger.positions), pricedPositionCount=len(valued),
        stalePositionCount=sum(row.status == "stale" for row in rows),
        missingPositionCount=analysis.missingPositionCount,
        fxMissingPositionCount=len(valued) - len(converted), concentration=concentration, positionWeights=weights,
        riskMarketValue=risk_market_value,
        riskCoverageRatio=risk_market_value / market_value if complete and market_value else None,
        riskPositionCount=len(risk_values), fxStatus=fx_status, fxRates=fx_rows,
        fxMissingCurrencies=sorted(fx_missing), limitations=limitations,
    )


def _actions(
    engine: ResearchEngine, marks: list[MarketMark], report: ResearchReport | None,
    portfolio: AutopilotPortfolio, preferences: AutopilotPreferences, now: datetime,
    snapshot_cache: dict[str, Overview] | None = None, *, held: set[str] | None = None,
) -> list[AutopilotAction]:
    if snapshot_cache is None:
        snapshot_cache = {}
    if held is None:
        held = {position.instrumentId for position in engine.store.position_ledger().positions}
    selections = archived_selections(report, now, current=True)
    signals = report.signals if report else []
    report_evidence = {item.id for item in report.evidence} if report else set()
    saved_theses = {thesis.id: thesis for thesis in engine.store.theses()}
    weights = {instrument_id: float(weight_ratio) * 100 for instrument_id, weight_ratio in portfolio.positionWeights.items()}
    profile_adjustment = {"defensive": -4.0, "balanced": 0.0, "growth": 4.0}[preferences.riskProfile]
    result: list[AutopilotAction] = []
    for mark in marks:
        instrument_id = mark.id
        if instrument_id not in engine.instruments or mark.category not in ("equity", "crypto"):
            continue
        # Recheck the archived date at read time without changing the saved report.
        current_status = current_mark_status(mark, now, completed_equity=True)
        if current_status and current_status != mark.status:
            mark = mark.model_copy(update={"status": current_status})
        related = [signal for signal in signals if instrument_id in signal.instruments]
        thesis_reviews = [review for review in (report.theses if report else [])
                          if (saved := saved_theses.get(review.thesisId)) is not None
                          and instrument_id in saved.instruments]
        saved_related = [thesis for thesis in saved_theses.values() if instrument_id in thesis.instruments]
        saved_challenged = [thesis for thesis in saved_related if thesis.status in ("challenged", "invalidated")]
        saved_supported = [thesis for thesis in saved_related if thesis.status == "supported"]
        challenged_reviews = [review for review in thesis_reviews
                              if (saved_theses[review.thesisId].status in ("challenged", "invalidated")
                                  or any(item.invalidationMatches for item in review.hypothesisReviews))]
        supported_reviews = [review for review in thesis_reviews
                             if any(item.supportEvidenceIds for item in review.hypothesisReviews)]
        return1m, return1y, trend, trend_evidence = _long_term_metrics(engine, instrument_id, report, snapshot_cache)
        if report and report.period == "weekly" and mark.evidenceId in report_evidence:
            # A weekly mark's move is week-to-date. Only a matching daily indicator
            # from the same snapshot can be used with the daily thresholds.
            snapshot = snapshot_cache.get(instrument_id)
            daily = next((row.dayChangePct for row in snapshot.indicators if row.sessionDate == mark.date), None) if (
                snapshot and snapshot.marketMeta.source == mark.source and snapshot.bars
                and snapshot.bars[-1].sessionDate == mark.date and snapshot.bars[-1].close == mark.value
            ) else None
            mark = mark.model_copy(update={"move": daily})
        move = mark.move or 0
        signal_boost = min(20.0, len(related) * 5)
        thesis_boost = min(12.0, (len(supported_reviews) + len(saved_supported)) * 6)
        weight = weights.get(instrument_id)
        over_cap = weight is not None and weight > preferences.maxPositionWeightPct
        trend_boost = 7.0 if trend == "up" else -7.0 if trend == "down" else 0.0
        score = min(88.0, 28 + min(abs(move) * 3, 18) + signal_boost + thesis_boost + trend_boost + profile_adjustment)
        if mark.status != "fresh":
            score = min(score, 42)
        horizon: Horizon = "1m"
        # Never turn an old or unavailable live quote into a buy/sell prompt.
        # The dashboard still keeps the row visible so the user can repair the
        # feed, but the action is explicitly a data review until freshness is
        # restored. Demo marks are represented by ``source == demo`` and keep
        # the offline walkthrough useful.
        data_unavailable = not demo_data_enabled() if mark.source == "demo" else mark.status != "fresh"
        if data_unavailable:
            action = "review"
            headline = "行情不可用，暂停买卖判断"
            rationale = "当前缺少有效的完整日线。请先检查数据源和最近一次报告。"
            invalidation = "取得最新完整日线后，重新核对价格、主题证据和仓位上限。"
            horizon = "1y"
            score = min(score, 30.0)
        elif portfolio.riskPositionCount < portfolio.positionCount:
            action = "review"
            headline = "组合权重不完整，先核对持仓"
            rationale = "部分持仓缺少有效价格或汇率，已估值部分的占比不能代表完整组合。"
            invalidation = "补齐行情和汇率后，重新核对组合权重。"
            weight = None
            score = min(score, 30.0)
        elif instrument_id in held and over_cap:
            action: ActionKind = "consider_reduce"
            headline = "仓位超过上限，先做减仓复核"
            rationale = f"当前组内权重约 {weight:.1f}%，超过你设置的 {preferences.maxPositionWeightPct:.1f}% 上限。风险偏好为{ {'defensive': '防守', 'balanced': '均衡', 'growth': '成长'}[preferences.riskProfile] }。"
            invalidation = "只有在重新设定仓位上限并确认集中度风险可接受后，才撤销这条复核。"
            score = min(95.0, max(score, 72.0))
        elif instrument_id in held and (challenged_reviews or saved_challenged):
            action = "consider_reduce"
            horizon = "1y"
            headline = "公司投资主题出现反证，减仓复核"
            titles = "、".join([review.title for review in challenged_reviews[:2]]
                              + [thesis.title for thesis in saved_challenged[:2 - len(challenged_reviews)]])
            rationale = f"长期研究主题“{titles}”已经出现挑战或失效证据。先回到公司研究核对反证、管理层承诺和下一次检查，再决定是否分批降低仓位。"
            if saved_challenged and not challenged_reviews:
                rationale += "当前状态来自已保存主题，等待下一轮研究补充最新证据。"
            invalidation = "后续披露重新支持核心假设，且反证被证据解释后，撤销这条长期减仓复核。"
            score = min(95.0, max(score, 76.0))
        elif instrument_id in held and (
            move <= -preferences.reduceThresholdPct
            or (trend == "down" and return1m is not None and return1m <= -preferences.reduceThresholdPct * 2)
        ):
            action: ActionKind = "consider_reduce"
            headline = "可能需要减仓复核"
            if move <= -preferences.reduceThresholdPct:
                rationale = f"最近完整日线变动 {move:+.2f}%，达到你设置的 −{preferences.reduceThresholdPct:.2f}% 减仓阈值，且该标的在本地持仓中。先检查失效条件和仓位上限。"
            else:
                horizon = "1y"
                rationale = f"50 日趋势向下，近一个月 {return1m:+.2f}%，达到长期减仓复核条件。该标的在本地持仓中，先检查主题是否失效。"
            invalidation = "若下一完整交易日收复前一收盘且没有新的反证，撤销减仓假设。"
        elif instrument_id not in held and mark.status == "fresh" and (
            (move >= preferences.buyThresholdPct and trend in ("up", "mixed", "unknown"))
            or (trend == "up" and return1m is not None and return1m <= -preferences.buyThresholdPct * 2)
        ):
            action = "consider_buy"
            headline = "可能进入分批建仓观察区"
            if move >= preferences.buyThresholdPct:
                rationale = f"最近完整日线变动 {move:+.2f}%，达到你设置的 +{preferences.buyThresholdPct:.2f}% 买入观察阈值，且长期趋势没有向下。只建议分批验证，不追单日上涨。"
            else:
                horizon = "1y"
                rationale = f"长期趋势向上，但近一个月回撤 {return1m:+.2f}%，进入分批建仓观察区。先核对基本面和失效条件。"
            invalidation = f"若价格跌回前收盘下方、行情变旧，或新增仓位会超过 {preferences.maxPositionWeightPct:.1f}% 上限，暂停新增仓位。"
        elif instrument_id in held:
            action = "hold"
            headline = "继续持有，等待长期证据"
            rationale = (f"最近完整日线变动 {move:+.2f}%。" if mark.move is not None else "缺少日线变动。") + "继续跟踪长期证据。"
            invalidation = "主题出现反证、价格连续跌破长期趋势，或仓位超过风险上限时重新评估。"
        else:
            action = "watch"
            headline = "加入观察清单"
            rationale = "已有可用行情，但尚未达到分批建仓所需的价格、主题和证据组合。"
            invalidation = "数据变旧或关联主题被反证时移出观察清单。"
        # Adjust only ranking within eligible research candidates. Keep risk decisions independent.
        selection = selections.get(instrument_id)
        selection_refs = []
        if (selection and selection.score is not None and selection.periodEnd and mark.category == "equity"
                and mark.source != "demo" and mark.evidenceId in report_evidence and mark.status == "fresh"
                and action in ("watch", "consider_buy")):
            adjustment = (selection.score - 50) / 5
            score = round(score + adjustment, 2)
            membership = "、".join(selection.membersOf) or "无已确认成分"
            rationale += (f" AlphaPilot 选股 {selection.score} 分（{selection.periodEnd} 财报，{membership}），"
                          f"观察评分 {adjustment:+.1f} 分。")
            selection_refs.append(selection.evidenceId)
        if related:
            rationale += f" 研究层已有 {len(related)} 条相关信号。"
        if thesis_reviews:
            rationale += f" 公司主题复核 {len(thesis_reviews)} 条"
            if challenged_reviews:
                rationale += "，其中包含反证。"
            elif supported_reviews:
                rationale += "，当前仍有支持证据。"
            else:
                rationale += "，证据仍在跟踪。"
        elif saved_related:
            rationale += f" 已保存公司主题 {len(saved_related)} 条"
            if saved_challenged:
                rationale += "，其中包含挑战或失效状态。"
            elif saved_supported:
                rationale += "，当前标记为支持。"
            else:
                rationale += "，等待下一轮研究复核。"
        if mark.source == "demo":
            rationale += " 当前为本地样例数据。"
        references = list(dict.fromkeys([
            mark.evidenceId, *selection_refs, *trend_evidence,
            *(evidence for signal in related[:3] for evidence in signal.evidenceIds),
            *(evidence for review in thesis_reviews[:2] for evidence in review.evidenceIds),
            *(item.evidenceId for thesis in saved_related[:2] for item in thesis.evidence),
        ]))[:12]
        result.append(AutopilotAction(
            id=f"autopilot:{instrument_id}:{mark.evidenceId}", instrumentId=instrument_id,
            symbol=engine.instruments[instrument_id].symbol, name=engine.instruments[instrument_id].name,
            action=action, confidence=_confidence(score), horizon=horizon if action in ("consider_buy", "consider_reduce") else "1y",
            score=score, headline=headline, rationale=rationale, invalidation=invalidation,
            evidenceIds=references, reportEvidenceIds=[ref for ref in references if ref in report_evidence],
            asOf=mark.asOf, dataStatus=_status(mark, demo=mark.source == "demo"),
            positionWeightPct=weight, positionCapPct=preferences.maxPositionWeightPct,
            return1mPct=return1m, return1yPct=return1y, trend=trend,
        ))
    return sorted(result, key=lambda item: (item.action not in ("consider_buy", "consider_reduce"), -item.score, item.symbol))


def _theses(engine: ResearchEngine, report: ResearchReport | None) -> list[AutopilotThesis]:
    saved = {thesis.id: thesis for thesis in engine.store.theses()}
    reviews = {review.thesisId: review for review in (report.theses if report else [])}
    rows = []
    for thesis_id, thesis in saved.items():
        review = reviews.get(thesis_id)
        status = thesis.status if thesis else "watch"
        if review is not None and any(h.invalidationMatches for h in review.hypothesisReviews):
            action = "reduce_risk"
        elif review is not None and any(h.supportEvidenceIds for h in review.hypothesisReviews):
            action = "maintain"
        elif review is not None and review.evidenceIds:
            action = "increase_review"
        elif status in ("challenged", "invalidated"):
            action = "rebuild" if status == "invalidated" else "reduce_risk"
        elif status == "supported":
            action = "maintain"
        else:
            action = "increase_review"
        summary = (review.conclusion if review is not None else None) or thesis.description or thesis.updateNote \
            or "尚无最新归档复核，等待下一轮研究验证这个长期判断。"
        next_check = (review.nextCheck if review is not None else None) or next(
            (hypothesis.nextCheck for hypothesis in thesis.hypotheses if hypothesis.nextCheck), None,
        )
        evidence_ids = review.evidenceIds[:12] if review is not None else [item.evidenceId for item in thesis.evidence[:12]]
        rows.append(AutopilotThesis(
            thesisId=thesis_id, title=review.title if review is not None else thesis.title, status=status, action=action,
            summary=summary, nextCheck=next_check, instrumentIds=thesis.instruments, evidenceIds=evidence_ids,
        ))
    return rows[:16]


def _notifications(
    engine: ResearchEngine, report: ResearchReport | None, actions: list[AutopilotAction], now: datetime,
) -> list[AutopilotNotification]:
    rows: list[AutopilotNotification] = []
    for action in actions:
        if action.action not in ("consider_buy", "consider_reduce"):
            continue
        rows.append(AutopilotNotification(
            id=f"notify:{action.id}", level="priority", kind="price", title=action.headline,
            detail=f"{action.symbol} · {action.rationale}", instrumentIds=[action.instrumentId], action="打开标的详情并核对证据",
            dueAt=now, evidenceIds=action.evidenceIds,
        ))
    if report:
        saved_theses = {thesis.id: thesis for thesis in engine.store.theses()}
        for thesis in report.theses:
            if thesis.evidenceIds:
                saved = saved_theses.get(thesis.thesisId)
                challenged = bool(saved and saved.status in ("challenged", "invalidated"))
                invalidated = any(review.invalidationMatches for review in thesis.hypothesisReviews)
                rows.append(AutopilotNotification(
                    id=f"notify:thesis:{thesis.thesisId}:{report.id}",
                    level="priority" if challenged or invalidated else "attention", kind="thesis",
                    title=(f"主题可能失效 · {thesis.title}" if invalidated or challenged else f"主题需要复核 · {thesis.title}"),
                    detail=thesis.conclusion,
                    instrumentIds=saved.instruments[:12] if saved else [],
                    action=("打开主题研究，先核对失效证据" if invalidated or challenged else "打开主题研究，确认支持或反证"),
                    dueAt=now, evidenceIds=thesis.evidenceIds[:12],
                ))
        for release in report.calendar[:8]:
            due = release.scheduledAt or datetime.combine(release.date, datetime.min.time(), UTC)
            if due >= now - timedelta(days=1):
                rows.append(AutopilotNotification(
                    id=f"notify:calendar:{release.id}", level="info", kind="calendar", title=f"事件临近 · {release.title}",
                    detail="事件前不追价，事件后核对实际数据与原有主题假设。", instrumentIds=release.instruments[:12],
                    action="加入事件后复核清单", dueAt=due, evidenceIds=[],
                ))
    if not rows:
        rows.append(AutopilotNotification(
            id="notify:data", level="info", kind="data", title="自动驾驶等待更多证据",
            detail="当前没有达到阈值的买入或减仓线索。系统会在新研究、主题变化或风险数据变旧时提醒。",
            instrumentIds=[], action="保持观察", dueAt=now, evidenceIds=[],
        ))
    return rows[:24]


def _checkpoints(now: datetime) -> list[AutopilotCheckpoint]:
    # Reopening a panel must not move its review deadlines. Use the same sessions
    # and publication delay as the equity daily bars, including early closes.
    calendar = equity_calendar(now.astimezone(NEW_YORK).year)
    upcoming = calendar.next_session(last_completed_equity_session(calendar, now)).date()
    week_end = upcoming + timedelta(days=6 - upcoming.weekday())
    month_end = (upcoming.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)

    def published_by(day: date) -> datetime:
        session = calendar.date_to_session(day, direction="previous")
        return calendar.session_close(session).to_pydatetime() + EQUITY_BAR_DELAY

    return [
        AutopilotCheckpoint(horizon="1m", dueAt=published_by(upcoming), title="下一完整收盘复核", checklist=[
            "核对收盘价是否延续当前方向", "确认日线和汇率均已更新", "若有买卖线索，先检查失效条件和仓位上限",
        ]),
        AutopilotCheckpoint(horizon="1y", dueAt=published_by(week_end), title="每周长期组合复盘", checklist=[
            "比较持仓相对基准的表现", "检查主题支持证据和反证", "把高集中度或缺少成本的持仓列入人工复核",
        ]),
        AutopilotCheckpoint(horizon="1y", dueAt=published_by(month_end), title="月度投资假设复盘", checklist=[
            "重新评估每个主题的核心假设", "核对财报和宏观事件后的实际结果", "仅在长期证据改善时调整资产配置",
        ]),
    ]


def dashboard_for(engine: ResearchEngine) -> AutopilotDashboard:
    now = engine.now().astimezone(UTC)
    report = engine.store.latest()
    preferences = _preferences(engine)
    ledger, prices = _valuation_sources(engine)
    portfolio = _portfolio(engine, now, preferences.baseCurrency, sources=(ledger, prices))
    demo = demo_data_enabled()
    held = [position.instrumentId for position in ledger.positions]
    watched = engine.store.watched_instruments()
    reported = {mark.id: mark for mark in report.marks if mark.category in ("equity", "crypto")
                and mark.id in engine.instruments and (demo or mark.source != "demo")} if report else {}
    # A report also contains macro series and intraday samples. These must never consume
    # the slots reserved for holdings and watchlist symbols in the daily action queue.
    universe = dict.fromkeys([*held, *watched, *DEFAULT_ASSETS, *reported])
    marks: list[MarketMark] = []
    snapshot_cache: dict[str, Overview] = {}
    missing = 0
    truncated = False
    for instrument_id in universe:
        if instrument_id not in engine.instruments:
            continue
        if len(marks) == ACTION_LIMIT:
            truncated = True
            break
        if mark := reported.get(instrument_id):
            marks.append(mark)
            continue
        snapshot = prices.get(instrument_id) or engine.store.snapshot(instrument_id)
        if snapshot is None and demo:
            try:
                snapshot = engine.overview(instrument_id)
            except Exception:
                missing += 1
                continue
        if (snapshot is None or snapshot.instrument.id != instrument_id or (not demo and snapshot.marketMeta.source == "demo")
                or (mark := _mark_from_snapshot(snapshot)) is None):
            missing += 1
            continue
        marks.append(mark)
        snapshot_cache[instrument_id] = snapshot
    actions = _actions(engine, marks, report, portfolio, preferences, now, snapshot_cache, held=set(held))
    theses = _theses(engine, report)
    notifications = _notifications(engine, report, actions, now)
    statuses = {item.dataStatus for item in actions}
    freshness = ("missing" if not statuses or statuses == {"missing"} else "stale" if statuses == {"stale"}
                 else "fresh" if statuses <= {"fresh", "demo"} else "mixed")
    limitations = list(portfolio.limitations)
    if missing:
        limitations.append(f"{missing} 个标的尚无完整日线。生成包含相关标的的研究报告后可加入复核。")
    if truncated:
        limitations.append(f"行动队列最多展示 {ACTION_LIMIT} 个标的，优先覆盖持仓，其次为自选。")
    if report is None:
        limitations.append("尚无归档研究报告，当前研判由最近可用快照和本地规则生成。")
    if demo_data_enabled():
        limitations.append("当前运行在 demo 模式，所有样例行情和事件只用于验证工作流。")
    return AutopilotDashboard(
        generatedAt=now, asOf=max((item.asOf for item in actions if item.asOf), default=now),
        dataMode="demo" if demo_data_enabled() else "live", automatic=engine.automatic,
        reportId=report.id if report else None,
        reportResearch=topic_page(engine.store, "all", 1, report_id=report.id) if report else None,
        reportPeriod=report.period if report else None, method=report.method if report else "rules",
        freshness=freshness, preferences=preferences, portfolio=portfolio, actions=actions,
        notifications=notifications, theses=theses, checkpoints=_checkpoints(now), limitations=limitations,
    )


@router.get("", response_model=AutopilotDashboard)
def autopilot(engine: Engine, response: Response) -> AutopilotDashboard:
    response.headers["Cache-Control"] = "no-store"
    return dashboard_for(engine)


@router.get("/preferences", response_model=AutopilotPreferences)
def autopilot_preferences(engine: Engine, response: Response) -> AutopilotPreferences:
    response.headers["Cache-Control"] = "no-store"
    return _preferences(engine)


@router.put("/preferences", response_model=AutopilotPreferences)
def save_autopilot_preferences(preferences: AutopilotPreferences, engine: Engine) -> AutopilotPreferences:
    try:
        revision = engine.store.save_autopilot_preferences(
            preferences.model_dump(exclude={"revision"}), preferences.revision,
        )
    except ResearchConflict as error:
        if str(error) == "autopilot_preferences_changed":
            raise HTTPException(409, str(error)) from None
        raise
    return preferences.model_copy(update={"revision": revision})


def push_service_from(request: Request) -> WebPushService:
    return request.app.state.web_push


def _push_config(service: WebPushService) -> PushConfig:
    status = service.status()
    return PushConfig(
        enabled=service.enabled,
        publicKey=service.public_key if service.enabled else None,
        subscribed=status["subscriptionCount"] > 0,
        **status,
    )


@router.get("/push/config", response_model=PushConfig)
def push_config(request: Request) -> PushConfig:
    service = push_service_from(request)
    return _push_config(service)


@router.post("/push/subscription/status", response_model=PushRegistration)
def push_subscription_status(subscription: PushSubscription, request: Request) -> PushRegistration:
    """Read-only check. Keep subscription endpoints and keys out of URLs."""
    registered, failed = push_service_from(request).registration(
        str(subscription.endpoint), subscription.keys.model_dump(),
    )
    return PushRegistration(registered=registered, failed=failed)


@router.put("/push/subscription", response_model=PushConfig)
def save_push_subscription(subscription: PushSubscription, request: Request) -> PushConfig:
    service = push_service_from(request)
    if not service.enabled:
        raise HTTPException(503, "web_push_unavailable")
    service.save_subscription(subscription.model_dump(mode="json"))
    return _push_config(service)


@router.delete("/push/subscription", response_model=PushConfig)
def remove_push_subscription(subscription: PushSubscription, request: Request) -> PushConfig:
    service = push_service_from(request)
    service.delete_subscription(str(subscription.endpoint))
    config = _push_config(service)
    config.keepSubscription = service.market_registered(str(subscription.endpoint), subscription.keys.model_dump())[0]
    return config


@router.post("/push/test", response_model=PushSendResult)
def test_push(request: Request) -> PushSendResult:
    service = push_service_from(request)
    if not service.enabled:
        raise HTTPException(503, "web_push_unavailable")
    deliveries = service.send_test()
    return PushSendResult(sent=sum(item.sent for item in deliveries), removed=sum(item.gone for item in deliveries))


@router.post("/push/cleanup", response_model=PushCleanupResult)
def cleanup_push(request: Request) -> PushCleanupResult:
    service = push_service_from(request)
    removed = service.purge_failed_subscriptions()
    return PushCleanupResult(removed=removed, subscriptionCount=service.count())
