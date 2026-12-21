"""A conservative, evidence-linked decision layer for the personal dashboard.

The autopilot is deliberately read-only. It turns the latest archived research report,
the local portfolio ledger, and the latest available snapshots into a small set of
reviewable actions. It never places an order and it never hides stale or demo data.
"""

from datetime import UTC, date, datetime, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import AnyHttpUrl, BaseModel, Field, FiniteFloat

from .market import evidence_id
from .research import ResearchEngine
from .research_analysis import BENCHMARK_ID, DEFAULT_ASSETS
from .research_api import Engine
from .research_metrics import analyze_portfolio
from .research_models import MarketMark, ResearchReport
from .research_push import WebPushService
from .research_store import ResearchConflict
from .vendor_config import demo_data_enabled


router = APIRouter(prefix="/api/v1/research/autopilot", tags=["AI autopilot"])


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


class PushConfig(BaseModel):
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
    marketValue: FiniteFloat
    dayPnl: FiniteFloat
    dayReturnRatio: FiniteFloat | None
    unrealizedPnl: FiniteFloat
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
    reportId: str | None
    reportPeriod: str | None
    method: Literal["rules", "local_model"]
    freshness: Literal["fresh", "mixed", "stale", "missing"]
    preferences: AutopilotPreferences
    portfolio: AutopilotPortfolio
    actions: list[AutopilotAction] = Field(max_length=24)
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


def _mark_from_snapshot(
    engine: ResearchEngine, instrument_id: str, snapshot_cache: dict[str, object] | None = None,
) -> MarketMark | None:
    """Build a minimal mark when no archived report exists yet."""
    if instrument_id not in engine.instruments:
        return None
    snapshot = snapshot_cache.get(instrument_id) if snapshot_cache is not None else None
    if snapshot is None:
        try:
            snapshot = engine.store.snapshot(instrument_id) or engine.overview(instrument_id)
        except Exception:
            return None
        if snapshot_cache is not None:
            snapshot_cache[instrument_id] = snapshot
    if not snapshot.bars or not snapshot.indicators:
        return None
    bar = snapshot.bars[-1]
    indicator = snapshot.indicators[-1]
    return MarketMark(
        id=instrument_id,
        name=snapshot.instrument.name,
        category="crypto" if snapshot.instrument.assetClass == "crypto" else "equity",
        value=bar.close,
        unit=snapshot.instrument.quote or snapshot.instrument.currency,
        move=indicator.dayChangePct,
        moveUnit="percent",
        asOf=snapshot.marketMeta.fetchedAt,
        date=bar.sessionDate,
        source=snapshot.marketMeta.source,
        status=snapshot.marketMeta.status,
        evidenceId=evidence_id(snapshot.snapshotId, "indicator", "dayChangePct"),
    )


def _snapshot_for(engine: ResearchEngine, instrument_id: str, report: ResearchReport | None = None):
    """Prefer archived data so a dashboard read does not unexpectedly refresh feeds."""
    if report is not None:
        try:
            if snapshot := engine.store.report_snapshot(report.id, instrument_id):
                return snapshot
        except Exception:
            pass
    try:
        if snapshot := engine.store.snapshot(instrument_id):
            return snapshot
    except Exception:
        pass
    try:
        return engine.overview(instrument_id)
    except Exception:
        return None


def _long_term_metrics(
    engine: ResearchEngine, instrument_id: str, report: ResearchReport | None,
    snapshot_cache: dict[str, object] | None = None,
) -> tuple[float | None, float | None, Literal["up", "down", "mixed", "unknown"], list[str]]:
    """Return conservative trailing returns and trend evidence from one snapshot.

    A one-month return needs 22 completed observations. A one-year return is only
    reported when the visible series spans at least 300 calendar days. This keeps
    short or crypto-only histories from being presented as a full-year result.
    """
    snapshot = snapshot_cache.get(instrument_id) if snapshot_cache is not None else None
    if snapshot is None:
        snapshot = _snapshot_for(engine, instrument_id, report)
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

    one_month, month_evidence = trailing_return(21)
    one_year = None
    year_evidence = None
    if len(bars) >= 200 and (latest.sessionDate - bars[0].sessionDate).days >= 300:
        baseline = bars[0]
        if baseline.close > 0:
            one_year = (latest.close / baseline.close - 1) * 100
            year_evidence = evidence_id(snapshot.snapshotId, "bar", baseline.sessionDate.isoformat())

    latest_indicator = next(
        (indicator for indicator in reversed(snapshot.indicators) if indicator.sessionDate == latest.sessionDate),
        snapshot.indicators[-1] if snapshot.indicators else None,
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


def _portfolio(engine: ResearchEngine, now: datetime, base_currency: BaseCurrency = "USD") -> AutopilotPortfolio:
    with engine.store.connect() as db:
        ledger, snapshots = engine.store.priced_ledger(db, BENCHMARK_ID)
    # A fresh installation has no archived research snapshot yet. Pull only the
    # local holdings and benchmark so the dashboard can still show a useful
    # valuation without running a full research job.
    for instrument_id in [position.instrumentId for position in ledger.positions] + [BENCHMARK_ID]:
        if instrument_id in snapshots or instrument_id not in engine.instruments:
            continue
        try:
            snapshots[instrument_id] = engine.overview(instrument_id)
        except Exception:
            continue
    analysis = analyze_portfolio(ledger.positions, snapshots, snapshots.get(BENCHMARK_ID), now=now)
    rows = analysis.positions
    valued = [row for row in rows if row.marketValue is not None and row.currency]
    currencies = {row.currency for row in valued if row.currency is not None}
    supported_currencies = {"USD", "CNY", "HKD", "EUR", "JPY", "GBP"}
    fx_missing: set[str] = {currency for currency in currencies if currency not in supported_currencies}
    needed = tuple(sorted(currency for currency in {*currencies, base_currency}
                         if currency != "USD" and currency in supported_currencies))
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
        if currency is None or currency not in available or base_currency not in available:
            return None
        return available[base_currency] / available[currency]

    converted: list[tuple[object, float, float, float, bool]] = []
    for row in valued:
        current_factor = factor(row.currency, rates)
        risk_factor = factor(row.currency, fresh_rates)
        if current_factor is None:
            continue
        converted.append((row, row.marketValue * current_factor,
                          (row.day.pnl if row.day else 0) * current_factor,
                          (row.unrealizedPnl or 0) * current_factor,
                          risk_factor is not None and row.status in ("fresh", "demo")))
    converted_by_id = {item[0].instrumentId: item for item in converted}
    market_value = sum(item[1] for item in converted)
    day_pnl = sum(item[2] for item in converted)
    unrealized = sum(item[3] for item in converted)
    risk_rows = [item for item in converted if item[4]]
    risk_market_value = sum(item[1] for item in risk_rows)
    risk_cost = sum((row.quantity * row.entryPrice * (factor(row.currency, fresh_rates) or 0))
                    for row in rows if row.entryPrice is not None and factor(row.currency, fresh_rates) is not None)
    all_concentration = sorted(
        ({"instrumentId": row.instrumentId, "weightRatio": converted_by_id[row.instrumentId][1] / risk_market_value}
         for row in rows if row.instrumentId in converted_by_id and converted_by_id[row.instrumentId][4] and risk_market_value > 0),
        key=lambda item: float(item["weightRatio"]), reverse=True,
    )
    concentration = all_concentration[:5]
    position_weights = {
        str(item["instrumentId"]): float(item["weightRatio"])
        for item in all_concentration
    }
    limitations = list(analysis.limitations)
    if base_currency != "USD":
        limitations.append(f"持仓已按 USD/{base_currency} 真实日线汇率折算，汇率不会替代人工确认的税费和换汇成本。")
    if fx_missing:
        limitations.append(f"缺少 {', '.join(sorted(fx_missing))} 的有效汇率，相关持仓未计入统一币种风险权重。")
    elif fx_stale:
        limitations.append("部分汇率已过期。统一币种市值仍显示最近可用值，但过期汇率不计入风险权重。")
    if risk_market_value < market_value:
        limitations.append("风险权重只使用 fresh 或 demo 行情和 fresh 汇率，陈旧数据保留展示但不参与集中度判断。")
    if analysis.demoPositionCount:
        limitations.append("部分持仓使用样例行情，自动驾驶只用于验证流程。")
    fx_status = "demo" if demo_data_enabled() and not fx_stale and not fx_missing else "missing" if fx_missing else "mixed" if fx_stale else "fresh"
    return AutopilotPortfolio(
        baseCurrency=base_currency, marketValue=market_value, dayPnl=day_pnl,
        dayReturnRatio=day_pnl / market_value if market_value else None,
        unrealizedPnl=unrealized, unrealizedReturnRatio=unrealized / risk_cost if risk_cost else None,
        positionCount=len(ledger.positions), pricedPositionCount=len(valued),
        stalePositionCount=sum(row.status == "stale" for row in rows),
        missingPositionCount=analysis.missingPositionCount, fxMissingPositionCount=sum(
            row.marketValue is not None and row.currency in fx_missing for row in rows
        ), concentration=concentration, positionWeights=position_weights,
        riskMarketValue=risk_market_value,
        riskCoverageRatio=risk_market_value / market_value if market_value else None,
        riskPositionCount=len(risk_rows), fxStatus=fx_status, fxRates=fx_rows,
        fxMissingCurrencies=sorted(fx_missing),
        limitations=limitations,
    )


def _actions(
    engine: ResearchEngine, marks: list[MarketMark], report: ResearchReport | None,
    portfolio: AutopilotPortfolio, preferences: AutopilotPreferences, now: datetime,
    snapshot_cache: dict[str, object] | None = None,
) -> list[AutopilotAction]:
    held = {position.instrumentId for position in engine.store.position_ledger().positions}
    watched = set(engine.store.watched_instruments())
    universe = list(dict.fromkeys([*held, *watched, *DEFAULT_ASSETS, *[mark.id for mark in marks]]))
    known = {mark.id: mark for mark in marks}
    signals = report.signals if report else []
    saved_theses = {thesis.id: thesis for thesis in engine.store.theses()}
    weights = {instrument_id: float(weight_ratio) * 100 for instrument_id, weight_ratio in portfolio.positionWeights.items()}
    profile_adjustment = {"defensive": -4.0, "balanced": 0.0, "growth": 4.0}[preferences.riskProfile]
    result: list[AutopilotAction] = []
    for instrument_id in universe:
        if instrument_id not in engine.instruments or len(result) >= 24:
            continue
        mark = known.get(instrument_id)
        if mark is None:
            continue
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
        move = mark.move or 0
        return1m, return1y, trend, trend_evidence = _long_term_metrics(engine, instrument_id, report, snapshot_cache)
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
        data_unavailable = mark.status != "fresh" and mark.source != "demo"
        if data_unavailable:
            action = "review"
            headline = "行情不可用，暂停买卖判断"
            rationale = "这条标的的最新可用行情已过期或缺失。长线模型不会用陈旧价格触发买入或减仓，先恢复数据源再复核。"
            invalidation = "行情状态恢复为 fresh，并重新核对价格、主题证据和仓位上限后，才恢复行动判断。"
            horizon = "1y"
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
            rationale = f"当前价格变动 {move:+.2f}%，没有足够证据支持立即改变仓位。"
            invalidation = "主题出现反证、价格连续跌破长期趋势，或仓位超过风险上限时重新评估。"
        else:
            action = "watch"
            headline = "加入观察清单"
            rationale = "已有可用行情，但尚未达到分批建仓所需的价格、主题和证据组合。"
            invalidation = "数据变旧或关联主题被反证时移出观察清单。"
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
        long_term = []
        if return1m is not None:
            long_term.append(f"近一个月 {return1m:+.2f}%")
        if return1y is not None:
            long_term.append(f"近一年 {return1y:+.2f}%")
        if trend != "unknown":
            long_term.append(f"50 日趋势{ {'up': '向上', 'down': '向下', 'mixed': '混合'}[trend] }")
        if long_term:
            rationale += " 长线背景：" + "，".join(long_term) + "。"
        if mark.source == "demo":
            rationale += " 当前为本地样例数据。"
        result.append(AutopilotAction(
            id=f"autopilot:{instrument_id}:{mark.evidenceId}", instrumentId=instrument_id,
            symbol=engine.instruments[instrument_id].symbol, name=engine.instruments[instrument_id].name,
            action=action, confidence=_confidence(score), horizon=horizon if action in ("consider_buy", "consider_reduce") else "1y",
            score=score, headline=headline, rationale=rationale, invalidation=invalidation,
            evidenceIds=[mark.evidenceId, *trend_evidence,
                         *(evidence for signal in related[:3] for evidence in signal.evidenceIds),
                         *(evidence for review in thesis_reviews[:2] for evidence in review.evidenceIds),
                         *(evidence for thesis in saved_related[:2] for evidence in (item.evidenceId for item in thesis.evidence))][:12],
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
    return [
        AutopilotCheckpoint(horizon="1m", dueAt=now + timedelta(days=1), title="下一完整收盘复核", checklist=[
            "核对收盘价是否延续当前方向", "确认数据源仍为 fresh", "若有买卖线索，先检查失效条件和仓位上限",
        ]),
        AutopilotCheckpoint(horizon="1y", dueAt=now + timedelta(days=7), title="每周长期组合复盘", checklist=[
            "比较持仓相对基准的表现", "检查主题支持证据和反证", "把高集中度或缺少成本的持仓列入人工复核",
        ]),
        AutopilotCheckpoint(horizon="1y", dueAt=now + timedelta(days=30), title="月度投资假设复盘", checklist=[
            "重新评估每个主题的核心假设", "核对财报和宏观事件后的实际结果", "仅在长期证据改善时调整资产配置",
        ]),
    ]


def dashboard_for(engine: ResearchEngine) -> AutopilotDashboard:
    now = engine.now().astimezone(UTC)
    report = engine.store.latest()
    snapshot_cache: dict[str, object] = {}
    preferences = _preferences(engine)
    portfolio = _portfolio(engine, now, preferences.baseCurrency)
    ids = list(dict.fromkeys([position.instrumentId for position in engine.store.position_ledger().positions]
                             + engine.store.watched_instruments() + list(DEFAULT_ASSETS)))
    marks = list(report.marks) if report else []
    by_id = {mark.id: mark for mark in marks}
    for instrument_id in ids:
        if instrument_id not in by_id and len(by_id) < 16:
            if mark := _mark_from_snapshot(engine, instrument_id, snapshot_cache):
                by_id[instrument_id] = mark
    marks = list(by_id.values())
    actions = _actions(engine, marks, report, portfolio, preferences, now, snapshot_cache)
    theses = _theses(engine, report)
    notifications = _notifications(engine, report, actions, now)
    statuses = {mark.status for mark in marks}
    freshness = "missing" if not marks else "stale" if statuses == {"stale"} else "fresh" if statuses <= {"fresh"} else "mixed"
    limitations = list(portfolio.limitations)
    if report is None:
        limitations.append("尚无归档研究报告，当前研判由最近可用快照和本地规则生成。")
    if demo_data_enabled():
        limitations.append("当前运行在 demo 模式，所有样例行情和事件只用于验证工作流。")
    return AutopilotDashboard(
        generatedAt=now, asOf=max((mark.asOf for mark in marks if mark.asOf), default=now),
        dataMode="demo" if demo_data_enabled() else "live", reportId=report.id if report else None,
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
    return _push_config(service)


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
