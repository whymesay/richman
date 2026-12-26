from bisect import bisect_right
from collections import defaultdict
from collections.abc import Callable, Generator, Iterable
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from functools import lru_cache
from itertools import chain, combinations, pairwise
from math import fsum, isclose
from statistics import correlation, fmean
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, validate_call

from .demo import DEMO_SOURCE
from .market import EQUITY_BAR_DELAY, NEW_YORK, current_price_session, equity_calendar
from .models import DailyBar, Overview, UtcDatetime
from .research_models import EarningsWindow, MarketMark, ReportClaimRef


_MIN_PRICE, _MAX_PRICE = 1e-12, 1e12
_DAY = timedelta(days=1)
_BUCKET_EDGES = (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)
_TECH_SECTORS = {
    "tech", "technology", "information technology", "semiconductor", "semiconductors",
    "科技", "科技股", "科技板块", "信息技术", "半导体",
}

_Text = Annotated[str, Field(min_length=1, max_length=240)]
_Price = Annotated[float, Field(strict=True, ge=_MIN_PRICE, le=_MAX_PRICE)]
_Horizon = Annotated[int, Field(strict=True, ge=1, le=60)]
_Lookback = Annotated[int, Field(strict=True, ge=1, le=251)]
_FeeBpsPerSide = Annotated[float, Field(strict=True, ge=0, le=10_000)]
_Direction = Literal["bullish", "bearish"]
_AssetClass = Literal["equity", "crypto"]
_Interval = tuple[datetime, datetime]
_ScenarioId = Literal["technologyDown", "technologyUp", "ratesUp", "ratesDown"]
PredictionStatus = Literal[
    "pending", "missing_history", "source_changed", "baseline_revised", "unscorable", "awaiting_evaluation", "evaluated",
]
ExecutionRule = Literal["next_open", "first_quote", "specified_close"]
SimulationUnavailableReason = Literal["quote_missing", "open_missing", "open_invalid", "close_unavailable"]


class _MetricsModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)


class PredictionDraft(_MetricsModel):
    instrumentId: _Text
    predictionType: Literal["direction"] = "direction"
    horizon: _Horizon
    direction: _Direction
    probability: Annotated[float, Field(strict=True, ge=0, le=1)]
    signalType: _Text = "manual"
    modelVersion: _Text = "manual"
    evidenceIds: list[_Text] = Field(default_factory=list, max_length=20)
    evidenceReportId: _Text | None = None
    sourceClaim: ReportClaimRef | None = None
    judgment: Annotated[str, Field(min_length=1, max_length=450)] | None = None
    invalidationConditions: list[_Text] = Field(default_factory=list, max_length=10)
    feeBpsPerSide: _FeeBpsPerSide = 0
    executionRule: ExecutionRule = "next_open"
    executionCloseDate: date | None = None


class PredictionWindow(_MetricsModel):
    firstDate: date
    firstOpenAt: UtcDatetime
    endDate: date
    endAt: UtcDatetime


class Prediction(PredictionDraft):
    id: _Text
    createdAt: UtcDatetime
    baselineDate: date
    baselineClose: _Price
    source: _Text
    benchmarkId: _Text | None = None
    window: PredictionWindow | None = None
    executionCloseAt: UtcDatetime | None = None


class _PriceOutcome(_MetricsModel):
    direction: _Direction
    entryDate: date
    entryAt: UtcDatetime
    entryClose: float
    endDate: date
    endAt: UtcDatetime
    endClose: float
    returnRatio: float
    maxAdverseExcursionRatio: float | None
    hit: bool


class PredictionSimulation(_MetricsModel):
    entryPrice: float
    grossReturnRatio: float
    feeRatio: float
    netReturnRatio: float
    entryAt: UtcDatetime | None = None
    entryEvidenceId: str | None = None


class PredictionEvaluation(_PriceOutcome):
    predictionId: str
    instrumentId: str
    source: str
    benchmarkReturnRatio: float | None = None
    relativeReturnRatio: float | None = None
    brierScore: float
    simulation: PredictionSimulation | None = None
    simulationUnavailableReason: SimulationUnavailableReason | None = None


class CalibrationBucket(_MetricsModel):
    lowerProbability: float
    upperProbability: float
    sampleCount: int
    meanProbability: float | None
    hitRate: float | None


class PredictionMetrics(_MetricsModel):
    sampleCount: int
    evaluatedCount: int
    benchmarkCount: int
    hitRate: float | None
    meanRelativeReturnRatio: float | None
    meanMaxAdverseExcursionRatio: float | None
    brierScore: float | None
    calibration: list[CalibrationBucket]


class PredictionStats(PredictionMetrics):
    bySignalType: dict[str, PredictionMetrics]
    byModelVersion: dict[str, PredictionMetrics]


class BacktestSample(_PriceOutcome):
    signalStartDate: date
    signalDate: date
    retrospective: bool
    maxAdverseExcursionRatio: float
    directionalReturnRatio: float
    feeRatio: float
    netDirectionalReturnRatio: float
    netLongReturnRatio: float
    excessReturnRatio: float


class ReplayMetrics(_MetricsModel):
    sampleCount: int
    hitRate: float | None
    meanDirectionalReturnRatio: float | None
    meanNetDirectionalReturnRatio: float | None
    meanNetLongReturnRatio: float | None
    meanExcessReturnRatio: float | None


class EquityPoint(_MetricsModel):
    sessionDate: date
    strategy: float
    benchmark: float
    drawdownRatio: float
    entrySignalDate: date | None


class StrategyWindow(_MetricsModel):
    startDate: date | None
    endDate: date | None
    tradeCount: int
    retrospectiveCount: int
    overlapCount: int
    depletedOn: date | None
    netReturnRatio: float | None
    maxDrawdownRatio: float | None
    benchmarkReturnRatio: float | None
    benchmarkMaxDrawdownRatio: float | None
    excessReturnRatio: float | None
    equityCurve: list[EquityPoint]


class StrategyReplay(_MetricsModel):
    splitDate: date | None
    crossingCount: int
    pointInTimeOnly: bool
    full: StrategyWindow
    inSample: StrategyWindow
    outOfSample: StrategyWindow


class BacktestResult(ReplayMetrics):
    instrumentId: str
    source: str
    lastSessionDate: date | None
    horizon: int
    lookback: int
    feeBpsPerSide: _FeeBpsPerSide
    rule: str
    limitations: list[str]
    meanMaxAdverseExcursionRatio: float | None
    samples: list[BacktestSample]
    pointInTime: ReplayMetrics
    retrospective: ReplayMetrics
    strategy: StrategyReplay


class EventStudySample(_MetricsModel):
    title: str
    evidenceId: str
    availableAt: UtcDatetime
    entryDate: date
    endDate: date
    returnRatio: float


class EventStudyExclusion(_MetricsModel):
    title: str
    evidenceId: str
    availableAt: UtcDatetime
    entryDate: date | None
    endDate: date | None
    reason: Literal["missing_sessions", "calendar_unavailable"]
    missingSessions: list[date]


class EventStudy(_MetricsModel):
    instrumentId: str
    source: str
    horizon: int
    candidateCount: int
    sampleCount: int
    meanReturnRatio: float | None
    samples: list[EventStudySample]
    exclusions: list[EventStudyExclusion]
    limitations: list[str]


class PortfolioPosition(_MetricsModel):
    instrumentId: _Text
    quantity: Annotated[float, Field(strict=True, ge=1e-12, le=1e12)]
    entryPrice: _Price | None = None
    sector: _Text = "未分类"
    leverage: Annotated[float, Field(strict=True, gt=0, le=10)] = 1.0
    thesisId: _Text | None = None


class PositionDay(_MetricsModel):
    startAt: UtcDatetime
    startMarketValue: float
    pnl: float
    returnRatio: float
    contributionRatio: float | None = None


class PositionAnalysis(PortfolioPosition):
    verifiedClose: bool = False
    status: Literal["fresh", "stale", "demo", "missing"] = "missing"
    missingReason: Literal["overview_missing", "instrument_mismatch", "currency_missing", "price_missing"] | None = None
    source: str | None = None
    assetClass: _AssetClass | None = None
    currency: str | None = None
    priceDate: date | None = None
    priceAt: UtcDatetime | None = None
    close: float | None = None
    marketValue: float | None = None
    unrealizedPnl: float | None = None
    unrealizedReturnRatio: float | None = None
    day: PositionDay | None = None


class SectorExposure(_MetricsModel):
    marketValue: float
    weightRatio: float


class SectorContribution(_MetricsModel):
    pnl: float
    contributionRatio: float


class DailyAttribution(_MetricsModel):
    startAt: UtcDatetime
    endAt: UtcDatetime
    positionCount: int
    startMarketValue: float
    pnl: float
    returnRatio: float
    benchmarkReturnRatio: float | None
    relativeReturnRatio: float | None
    bySector: dict[str, SectorContribution]


class StressScenario(_MetricsModel):
    id: _ScenarioId
    label: str
    rateShockBps: int | None = None
    technologyEquityShockRatio: float
    otherEquityShockRatio: float
    cryptoShockRatio: float


class StressImpact(_MetricsModel):
    pnl: float
    returnRatio: float


class CurrencyAnalysis(_MetricsModel):
    marketValue: float
    pricedPositionCount: int
    stalePositionCount: int
    oldestPriceAt: UtcDatetime
    latestPriceAt: UtcDatetime
    sectorExposures: dict[str, SectorExposure]
    dailyAttributions: list[DailyAttribution]
    scenarioImpacts: dict[_ScenarioId, StressImpact]


class ReturnCorrelation(_MetricsModel):
    instrumentId: str
    otherInstrumentId: str
    otherIsBenchmark: bool
    sampleCount: int
    correlation: float | None


class PortfolioAnalysis(_MetricsModel):
    positions: list[PositionAnalysis]
    byCurrency: dict[str, CurrencyAnalysis]
    demoByCurrency: dict[str, CurrencyAnalysis]
    missingPositionCount: int
    demoPositionCount: int
    leveragedPositionCount: int
    benchmarkId: str | None
    correlations: list[ReturnCorrelation]
    scenarioDefinitions: list[StressScenario]
    limitations: list[str]


@dataclass(frozen=True)
class _Observation:
    bar: DailyBar
    open_at: datetime
    close_at: datetime
    previous_date: date | None


@lru_cache(maxsize=4096)
def _session(asset_class: _AssetClass, day: date) -> tuple[datetime, datetime, date | None] | None:
    if asset_class == "crypto":
        if day == date.max:
            return None
        start = datetime.combine(day, time.min, UTC)
        return start, start + _DAY, day - _DAY if day > date.min else None

    try:
        calendar = equity_calendar(day.year)
        label = day.isoformat()
        if calendar.is_session(label):
            previous = calendar.previous_session(label).date() if day > calendar.first_session.date() else None
            return calendar.session_open(label).to_pydatetime(), calendar.session_close(label).to_pydatetime(), previous
    except (ValueError, OverflowError):
        pass
    return None


def prediction_close_at(asset_class: _AssetClass, day: date) -> datetime | None:
    session = _session(asset_class, day)
    return session[1] if session else None


def _iter_observations(
    overview: Overview, *, close_only: bool, newest_first: bool = False,
) -> Generator[_Observation]:
    meta = overview.marketMeta
    if meta.through is None or meta.status not in ("fresh", "stale"):
        return
    cutoff = min(meta.through, meta.fetchedAt or meta.through)
    by_day: dict[date, DailyBar | None] = {}
    for bar in overview.bars:
        by_day[bar.sessionDate] = None if bar.sessionDate in by_day else bar

    # 重复日、异常价格和未完成的日线均视为缺失。
    for day in sorted(by_day, reverse=newest_first):
        bar = by_day[day]
        if bar is None or not _MIN_PRICE <= bar.low <= bar.close <= bar.high <= _MAX_PRICE:
            continue
        if not close_only and not bar.low <= bar.open <= bar.high:
            continue
        session = _session(overview.instrument.assetClass, day)
        if session is None:
            continue
        opens, closes, previous = session
        if closes <= cutoff:
            yield _Observation(bar, opens, closes, previous)


def _observations(overview: Overview, *, close_only: bool = False) -> list[_Observation]:
    return list(_iter_observations(overview, close_only=close_only))


def session_returns(overview: Overview) -> dict[date, float]:
    return {current.bar.sessionDate: _return_ratio(previous.bar.close, current.bar.close)
            for previous, current in pairwise(_observations(overview, close_only=True))
            if current.previous_date == previous.bar.sessionDate}


def trailing_completed_closes(overview: Overview, as_of: datetime, limit: int) -> list[DailyBar]:
    window: list[_Observation] = []
    for observation in _iter_observations(overview, close_only=True, newest_first=True):
        if observation.close_at > as_of:
            continue
        if window and window[-1].previous_date != observation.bar.sessionDate:
            break
        window.append(observation)
        if len(window) == limit:
            break
    return [observation.bar for observation in reversed(window)]


def _contiguous(window: list[_Observation]) -> bool:
    return all(current.previous_date == previous.bar.sessionDate for previous, current in pairwise(window))


def _return_ratio(start: float, end: float) -> float:
    return (end - start) / start


def _round_trip_fee_ratio(entry: float, exit_price: float, fee_bps_per_side: float) -> float:
    return (1 + exit_price / entry) * fee_bps_per_side / 10_000


def _mean(values: Iterable[float]) -> float | None:
    numbers = list(values)
    return fmean(numbers) if numbers else None


def _currency(overview: Overview) -> str:
    instrument = overview.instrument
    quote = instrument.quote if instrument.assetClass == "crypto" else None
    return (quote or instrument.currency).strip().upper()


def _outcome(
    direction: _Direction, entry: _Observation, end: _Observation, future: list[_Observation] | None,
) -> _PriceOutcome:
    entry_close = entry.bar.close
    realized = _return_ratio(entry_close, end.bar.close)
    adverse = None
    if future is not None:
        if direction == "bullish":
            adverse = max(0.0, -_return_ratio(entry_close, min(row.bar.low for row in future)))
        else:
            adverse = max(0.0, _return_ratio(entry_close, max(row.bar.high for row in future)))
    return _PriceOutcome(
        direction=direction, entryDate=entry.bar.sessionDate, entryAt=entry.close_at, entryClose=entry_close,
        endDate=end.bar.sessionDate, endAt=end.close_at, endClose=end.bar.close, returnRatio=realized,
        maxAdverseExcursionRatio=adverse, hit=realized > 0 if direction == "bullish" else realized < 0,
    )


def prediction_window(asset_class: _AssetClass, published: datetime, horizon: int, *, legacy: bool = False) -> PredictionWindow:
    if asset_class == "crypto":
        at = published.astimezone(UTC)
        first = at.date()
        if not legacy or at.time() != time.min:
            first += _DAY
        end = first + timedelta(days=horizon - 1)
        return PredictionWindow(firstDate=first, firstOpenAt=datetime.combine(first, time.min, UTC),
                                endDate=end, endAt=datetime.combine(end + _DAY, time.min, UTC))

    day = published.astimezone(NEW_YORK).date()
    calendar = equity_calendar(day.year)
    first_session = calendar.date_to_session(day, direction="next")
    opens = calendar.session_open(first_session).to_pydatetime()
    if opens < published or (opens == published and not legacy):
        first_session = calendar.next_session(first_session)
        opens = calendar.session_open(first_session).to_pydatetime()
    offset = horizon - 1
    anchor = first_session
    sessions_remaining = len(calendar.sessions) - calendar.sessions.get_loc(first_session)
    if offset >= sessions_remaining:
        anchor = calendar.last_session
        offset -= sessions_remaining - 1
        calendar = equity_calendar(anchor.year)
    end_session = calendar.session_offset(anchor, offset)
    return PredictionWindow(firstDate=first_session.date(), firstOpenAt=opens, endDate=end_session.date(),
                            endAt=calendar.session_close(end_session).to_pydatetime())


def prediction_baseline(overview: Overview, now: datetime) -> DailyBar | None:
    meta = overview.marketMeta
    if not overview.bars or meta.status != "fresh" or meta.through is None or meta.through > now:
        return None
    history = _observations(overview, close_only=True)
    if history and history[-1].bar.sessionDate == overview.bars[-1].sessionDate:
        return history[-1].bar
    return None


def _evaluation_due(window: PredictionWindow, asset_class: _AssetClass) -> datetime:
    return window.endAt + EQUITY_BAR_DELAY if asset_class == "equity" else window.endAt


@dataclass(frozen=True)
class _PredictionInputs:
    baseline: _Observation
    end: _Observation
    future: list[_Observation] | None
    sessions: dict[date, _Observation]


def _prediction_inputs(
    prediction: Prediction, asset_class: _AssetClass, window: PredictionWindow, overview: Overview | None,
) -> _PredictionInputs | PredictionStatus:
    baseline_session = _session(asset_class, prediction.baselineDate)
    if baseline_session is None or baseline_session[1] > prediction.createdAt:
        return "unscorable"
    if overview is None or not overview.bars or overview.marketMeta.status not in ("fresh", "stale"):
        return "missing_history"
    if overview.instrument.id != prediction.instrumentId:
        return "unscorable"
    if overview.marketMeta.source != prediction.source:
        return "source_changed"

    legacy = prediction.window is None
    sessions = {row.bar.sessionDate: row for row in _observations(overview, close_only=not legacy)}
    baseline = sessions.get(prediction.baselineDate)
    if baseline is None:
        return "missing_history"
    if baseline.bar.close != prediction.baselineClose:
        return "baseline_revised"
    end = sessions.get(window.endDate)
    if end is None:
        return "missing_history"
    future = [row for day, row in sessions.items() if window.firstDate <= day <= window.endDate]
    complete = len(future) == prediction.horizon and _contiguous(future)
    if legacy:
        previous = future[0].previous_date if complete else None
        if previous is None or (baseline := sessions.get(previous)) is None:
            return "missing_history"
    return _PredictionInputs(baseline, end, future if complete else None, sessions)


def pending_prediction_status(
    prediction: Prediction, asset_class: _AssetClass | None, now: datetime, snapshot: Callable[[str], Overview | None],
) -> PredictionStatus:
    if asset_class is None:
        return "unscorable"
    window = prediction.window or prediction_window(asset_class, prediction.createdAt, prediction.horizon, legacy=True)
    if now < _evaluation_due(window, asset_class):
        return "pending"
    inputs = _prediction_inputs(prediction, asset_class, window, snapshot(prediction.instrumentId))
    return inputs if isinstance(inputs, str) else "awaiting_evaluation"


def _simulate(
    prediction: Prediction, window: PredictionWindow, inputs: _PredictionInputs,
    quotes: Callable[[Prediction, datetime], Generator[MarketMark]] | None,
) -> tuple[PredictionSimulation | None, SimulationUnavailableReason | None]:
    evidence_id = None
    if prediction.executionRule == "first_quote":
        if quotes is None:
            return None, "quote_missing"
        with closing(quotes(prediction, window.endAt)) as candidates:
            mark = next((quote for quote in candidates if _MIN_PRICE <= quote.value <= _MAX_PRICE), None)
        if mark is None:
            return None, "quote_missing"
        entry, at, evidence_id = mark.value, mark.asOf, mark.evidenceId
    elif prediction.executionRule == "specified_close":
        day = prediction.executionCloseDate
        row = inputs.sessions.get(day) if day is not None else None
        if row is None or row.close_at != prediction.executionCloseAt:
            return None, "close_unavailable"
        entry, at = row.bar.close, row.close_at
    else:
        row = inputs.sessions.get(window.firstDate)
        if row is None:
            return None, "open_missing"
        entry, at = row.bar.open, row.open_at
        if not row.bar.low <= entry <= row.bar.high:
            return None, "open_invalid"

    exit_price = inputs.end.bar.close
    gross = _return_ratio(entry, exit_price) * (1 if prediction.direction == "bullish" else -1)
    fee = _round_trip_fee_ratio(entry, exit_price, prediction.feeBpsPerSide)
    return PredictionSimulation(entryPrice=entry, entryAt=at, entryEvidenceId=evidence_id,
                                grossReturnRatio=gross, feeRatio=fee, netReturnRatio=gross - fee), None


def evaluate_prediction(
    prediction: Prediction, overview: Overview, benchmark: Overview | None, *, now: datetime | None = None,
    quotes: Callable[[Prediction, datetime], Generator[MarketMark]] | None = None,
) -> PredictionEvaluation | None:
    asset_class = overview.instrument.assetClass
    window = prediction.window or prediction_window(asset_class, prediction.createdAt, prediction.horizon, legacy=True)
    if now is not None and now < _evaluation_due(window, asset_class):
        return None
    inputs = _prediction_inputs(prediction, asset_class, window, overview)
    if isinstance(inputs, str):
        return None
    outcome = _outcome(prediction.direction, inputs.baseline, inputs.end, inputs.future)
    simulation = reason = None
    if prediction.window is not None:
        simulation, reason = _simulate(prediction, window, inputs, quotes)

    benchmark_return = None
    currency = _currency(overview)
    if (
        benchmark is not None and benchmark.instrument.id == prediction.benchmarkId
        and (benchmark.marketMeta.source == DEMO_SOURCE) == (prediction.source == DEMO_SOURCE)
        and currency and currency == _currency(benchmark)
    ):
        closes = {row.close_at: row.bar.close for row in _observations(benchmark, close_only=prediction.window is not None)}
        if outcome.entryAt in closes and outcome.endAt in closes:
            benchmark_return = _return_ratio(closes[outcome.entryAt], closes[outcome.endAt])
    return PredictionEvaluation(
        **outcome.model_dump(), predictionId=prediction.id, instrumentId=prediction.instrumentId, source=prediction.source,
        benchmarkReturnRatio=benchmark_return,
        relativeReturnRatio=None if benchmark_return is None else outcome.returnRatio - benchmark_return,
        brierScore=(prediction.probability - outcome.hit) ** 2,
        simulation=simulation, simulationUnavailableReason=reason,
    )


def _prediction_metrics(samples: list[tuple[Prediction, PredictionEvaluation | None]]) -> PredictionMetrics:
    evaluated = [(prediction, row) for prediction, row in samples if row is not None]
    buckets: list[list[tuple[float, bool]]] = [[] for _ in range(len(_BUCKET_EDGES) - 1)]
    relative_returns = []
    for prediction, row in evaluated:
        buckets[bisect_right(_BUCKET_EDGES[1:-1], prediction.probability)].append((prediction.probability, row.hit))
        if row.relativeReturnRatio is not None:
            relative_returns.append(row.relativeReturnRatio)
    return PredictionMetrics(
        sampleCount=len(samples), evaluatedCount=len(evaluated), benchmarkCount=len(relative_returns),
        hitRate=_mean(row.hit for _, row in evaluated), meanRelativeReturnRatio=_mean(relative_returns),
        meanMaxAdverseExcursionRatio=_mean(row.maxAdverseExcursionRatio for _, row in evaluated if row.maxAdverseExcursionRatio is not None),
        brierScore=_mean(row.brierScore for _, row in evaluated),
        calibration=[
            CalibrationBucket(
                lowerProbability=lower, upperProbability=upper, sampleCount=len(rows),
                meanProbability=_mean(probability for probability, _ in rows), hitRate=_mean(hit for _, hit in rows),
            )
            for (lower, upper), rows in zip(pairwise(_BUCKET_EDGES), buckets, strict=True)
        ],
    )


def summarize_predictions(predictions: list[Prediction], evaluations: dict[str, PredictionEvaluation]) -> PredictionStats:
    """校准按已评估样本入桶，区间左闭右开，最后一个桶包含概率 1。"""
    samples = []
    by_signal, by_model = defaultdict(list), defaultdict(list)
    for prediction in predictions:
        row = evaluations.get(prediction.id)
        if row is not None and (row.predictionId, row.instrumentId, row.source, row.direction) != (
            prediction.id, prediction.instrumentId, prediction.source, prediction.direction,
        ):
            row = None
        sample = (prediction, row)
        samples.append(sample)
        by_signal[prediction.signalType].append(sample)
        by_model[prediction.modelVersion].append(sample)
    return PredictionStats(
        **_prediction_metrics(samples).model_dump(),
        bySignalType={key: _prediction_metrics(by_signal[key]) for key in sorted(by_signal)},
        byModelVersion={key: _prediction_metrics(by_model[key]) for key in sorted(by_model)},
    )


def _signal_direction(window: list[_Observation]) -> _Direction | None:
    if all(previous.bar.close < current.bar.close for previous, current in pairwise(window)):
        return "bullish"
    if all(previous.bar.close > current.bar.close for previous, current in pairwise(window)):
        return "bearish"
    return None


def _replay_metrics(samples: list[BacktestSample]) -> ReplayMetrics:
    return ReplayMetrics(
        sampleCount=len(samples), hitRate=_mean(row.hit for row in samples),
        meanDirectionalReturnRatio=_mean(row.directionalReturnRatio for row in samples),
        meanNetDirectionalReturnRatio=_mean(row.netDirectionalReturnRatio for row in samples),
        meanNetLongReturnRatio=_mean(row.netLongReturnRatio for row in samples),
        meanExcessReturnRatio=_mean(row.excessReturnRatio for row in samples),
    )


def _stale_replay_note(overview: Overview) -> str:
    if overview.marketMeta.status == "stale" and overview.bars:
        return f"行情已过期，日线截至 {overview.bars[-1].sessionDate}。"
    return ""


def _strategy_window(
    history: list[_Observation], samples: list[BacktestSample], fee_bps_per_side: float,
) -> StrategyWindow:
    """Mark one position at each close. An exit releases its capital before a same-close entry."""
    first = history[0].bar if history else None
    last = history[-1].bar if history else None
    result = StrategyWindow(
        startDate=first.sessionDate if first else None, endDate=last.sessionDate if last else None,
        tradeCount=0, retrospectiveCount=0, overlapCount=0, depletedOn=None,
        netReturnRatio=None, maxDrawdownRatio=None, benchmarkReturnRatio=None,
        benchmarkMaxDrawdownRatio=None, excessReturnRatio=None, equityCurve=[],
    )
    if first is None or last is None or first is last or not samples:
        return result

    entries = {sample.entryDate: sample for sample in samples}
    fee = fee_bps_per_side / 10_000
    equity = basis = peak = benchmark = benchmark_peak = 1.0
    worst = benchmark_worst = 0.0
    active = None
    for observation in history:
        day, close = observation.bar.sessionDate, observation.bar.close
        if active is not None:
            if day == active.endDate:
                equity = max(0.0, basis * (1 + active.netDirectionalReturnRatio))
                active = None
            else:
                sign = 1 if active.direction == "bullish" else -1
                equity = max(0.0, basis * (1 + sign * _return_ratio(active.entryClose, close) - fee))
        entry_signal = None
        if equity > 0 and (entry := entries.get(day)) is not None:
            if active is None:
                active, basis = entry, equity
                equity = basis * (1 - fee)
                entry_signal = entry.signalDate
                result.tradeCount += 1
                result.retrospectiveCount += int(entry.retrospective)
            else:
                result.overlapCount += 1
        if equity == 0 and result.depletedOn is None:
            result.depletedOn = day
            active = None
        if benchmark > 0:
            value = close / first.close
            benchmark = max(0.0, value - fee - (value * fee if day == last.sessionDate else 0))
        peak, benchmark_peak = max(peak, equity), max(benchmark_peak, benchmark)
        drawdown = equity / peak - 1
        worst = min(worst, drawdown)
        benchmark_worst = min(benchmark_worst, benchmark / benchmark_peak - 1)
        result.equityCurve.append(EquityPoint(
            sessionDate=day, strategy=equity, benchmark=benchmark, drawdownRatio=drawdown, entrySignalDate=entry_signal,
        ))
    result.netReturnRatio = equity - 1
    result.benchmarkReturnRatio = benchmark - 1
    result.excessReturnRatio = equity - benchmark
    result.maxDrawdownRatio = worst
    result.benchmarkMaxDrawdownRatio = benchmark_worst
    return result


def _strategy_replay(
    history: list[_Observation], samples: list[BacktestSample], fee_bps_per_side: float,
    split_date: date | None, point_in_time_only: bool,
) -> StrategyReplay:
    if split_date is None and len(history) >= 2:
        split_date = history[max(1, len(history) * 7 // 10) - 1].bar.sessionDate
    eligible = [sample for sample in samples if not (point_in_time_only and sample.retrospective)]
    # Neither a lookback nor a holding window may straddle the split.
    boundary = bisect_right(history, split_date, key=lambda row: row.bar.sessionDate) if split_date is not None else len(history)
    early = [sample for sample in eligible if split_date is None or sample.endDate <= split_date]
    later = [sample for sample in eligible if split_date is not None and sample.signalStartDate > split_date]
    return StrategyReplay(
        splitDate=split_date, crossingCount=len(eligible) - len(early) - len(later), pointInTimeOnly=point_in_time_only,
        full=_strategy_window(history, eligible, fee_bps_per_side),
        inSample=_strategy_window(history[:boundary], early, fee_bps_per_side),
        outOfSample=_strategy_window(history[boundary:], later, fee_bps_per_side),
    )


@validate_call
def backtest_direction(
    overview: Overview, horizon: _Horizon, lookback: _Lookback, *, archives: Iterable[tuple[datetime, Overview]] = (),
    fee_bps_per_side: _FeeBpsPerSide = 0, split_date: date | None = None, point_in_time_only: bool = False,
) -> BacktestResult:
    history = _observations(overview)
    entries = {row.previous_date: index for index, row in enumerate(history[:-horizon]) if row.previous_date is not None}
    decisions: dict[date, tuple[_Direction | None, bool, date]] = {}
    if entries:
        versions = ((max(at, snapshot.marketMeta.fetchedAt or at), _observations(snapshot)) for at, snapshot in archives)
        has_archive = False
        for known_at, observed in chain(versions, ((None, history),)):
            if known_at is None and has_archive:
                break
            if not observed:
                continue
            for signal in range(lookback, len(observed)):
                row = observed[signal]
                if known_at is not None and row.close_at > known_at:
                    break
                day = row.bar.sessionDate
                entry = entries.get(day)
                if entry is None or day in decisions:
                    continue
                retrospective = known_at is None or known_at >= history[entry].close_at
                # 仅首次归档可为采集开始前的信号提供回溯样本。
                if retrospective and has_archive:
                    continue
                window = observed[signal - lookback:signal + 1]
                if _contiguous(window):
                    decisions[day] = (_signal_direction(window), retrospective, window[0].bar.sessionDate)
            has_archive = True
            if len(decisions) == len(entries):
                break

    samples = []
    point_in_time, reconstructed = [], []
    for day, entry in entries.items():
        direction, retrospective, signal_start = decisions.get(day, (None, False, day))
        if direction is None:
            continue
        window = history[entry:entry + horizon + 1]
        if _contiguous(window):
            outcome = _outcome(direction, window[0], window[-1], window[1:])
            gross = outcome.returnRatio if direction == "bullish" else -outcome.returnRatio
            fee = _round_trip_fee_ratio(outcome.entryClose, outcome.endClose, fee_bps_per_side)
            net, long_net = gross - fee, outcome.returnRatio - fee
            sample = BacktestSample(
                **outcome.model_dump(), signalStartDate=signal_start, signalDate=day, retrospective=retrospective,
                directionalReturnRatio=gross, feeRatio=fee, netDirectionalReturnRatio=net,
                netLongReturnRatio=long_net, excessReturnRatio=net - long_net,
            )
            samples.append(sample)
            (reconstructed if retrospective else point_in_time).append(sample)
    signal_basis = "信号使用下一交易日收盘前首次归档的完整日线。"
    if reconstructed:
        signal_basis += f" 有 {len(reconstructed)} 个回溯样本缺少时点归档，使用首次归档或当前可用日线。"
    return BacktestResult(
        instrumentId=overview.instrument.id, source=overview.marketMeta.source,
        lastSessionDate=history[-1].bar.sessionDate if history else None,
        horizon=horizon, lookback=lookback, feeBpsPerSide=fee_bps_per_side,
        rule=f"连续 {lookback} 个收盘涨幅为正则看涨，为负则看跌。下一交易日收盘入场，第 {horizon} 个后续交易日收盘离场。",
        limitations=[
            signal_basis + _stale_replay_note(overview),
            "日线缺口使窗口失效。收益使用当前可用的日线，可能经过复权或修订。",
            "同窗口做多以相同入场和离场收盘价计算，两者均按双边成交金额扣费。净超额为扣费后方向收益减去做多净收益。",
            "持有窗口可能重叠，均值为单次信号的平均结果。回放假设按收盘价成交，未另计滑点、借券成本或股息。",
            "这些样本是历史规则信号，独立于已发布预测的统计。",
        ],
        **_replay_metrics(samples).model_dump(), pointInTime=_replay_metrics(point_in_time), retrospective=_replay_metrics(reconstructed),
        meanMaxAdverseExcursionRatio=_mean(row.maxAdverseExcursionRatio for row in samples), samples=samples,
        strategy=_strategy_replay(history, samples, fee_bps_per_side, split_date, point_in_time_only),
    )


def _study_sessions(asset_class: _AssetClass, available: datetime, count: int) -> list[date]:
    window = prediction_window(asset_class, available, count, legacy=True)
    if asset_class == "crypto":
        return [window.firstDate + timedelta(days=offset) for offset in range(count)]
    calendar = equity_calendar(window.firstDate.year)
    first = calendar.date_to_session(window.firstDate)
    days = calendar.sessions_in_range(first, min(window.endDate, calendar.last_session.date()))
    dates = [day.date() for day in days]
    if dates[-1] < window.endDate:
        following = equity_calendar(window.endDate.year)
        dates.extend(day.date() for day in following.sessions_in_range(dates[-1] + _DAY, window.endDate))
    return dates


def event_study(
    overview: Overview, horizon: _Horizon, events: Iterable[tuple[str, str, datetime]], *, macro: bool = False,
) -> EventStudy:
    closes = {row.bar.sessionDate: row.bar.close for row in _observations(overview)}
    samples, exclusions = [], []
    for title, evidence_id, available in events:
        try:
            dates = _study_sessions(overview.instrument.assetClass, available, horizon + 1)
        except (ValueError, OverflowError):
            exclusions.append(EventStudyExclusion(title=title, evidenceId=evidence_id, availableAt=available,
                                                  entryDate=None, endDate=None, reason="calendar_unavailable", missingSessions=[]))
            continue
        entry, end = dates[0], dates[-1]
        missing = [day for day in dates if day not in closes]
        if missing:
            exclusions.append(EventStudyExclusion(title=title, evidenceId=evidence_id, availableAt=available,
                                                  entryDate=entry, endDate=end, reason="missing_sessions", missingSessions=missing))
            continue
        samples.append(EventStudySample(title=title, evidenceId=evidence_id, availableAt=available, entryDate=entry,
                                        endDate=end, returnRatio=_return_ratio(closes[entry], closes[end])))
    timing = ("宏观样本使用本地报告首次捕获的宏观观测更新，再从首个完整交易日收盘开始观察。" if macro else
              "新闻样本按匹配证据的原始发布时间与本地采集时间中的较晚者计时，再从首个完整交易日收盘开始观察。")
    return EventStudy(instrumentId=overview.instrument.id, source=overview.marketMeta.source, horizon=horizon,
                      candidateCount=len(samples) + len(exclusions), sampleCount=len(samples),
                      meanReturnRatio=_mean(sample.returnRatio for sample in samples),
                      samples=sorted(samples, key=lambda item: item.availableAt, reverse=True),
                      exclusions=sorted(exclusions, key=lambda item: item.availableAt, reverse=True), limitations=[
                          timing + _stale_replay_note(overview),
                          "使用可获得且连续的历史日线。事件窗口可能重叠，缺少完整样本时不报告平均值。",
                      ])


def earnings_windows(
    snapshot: Overview | None, releases: Iterable[tuple[str, datetime]], horizon: int, *, now: datetime,
) -> list[EarningsWindow]:
    closes = {}
    if snapshot is not None and snapshot.marketMeta.source != DEMO_SOURCE:
        closes = {row.bar.sessionDate: row.bar.close for row in _observations(snapshot) if row.close_at <= now}

    windows = []
    for evidence_id, released in releases:
        try:
            dates = _study_sessions("equity", released, horizon)
            calendar = equity_calendar(dates[0].year)
            dates.insert(0, calendar.previous_session(dates[0]).date())
        except (ValueError, OverflowError):
            continue
        missing = [day for day in dates if day not in closes]
        baseline, end = closes.get(dates[0]), closes.get(dates[-1])
        windows.append(EarningsWindow(evidenceId=evidence_id, sessionDates=dates, baselineClose=baseline,
                                     endClose=end, missingSessions=missing,
                                     returnRatio=None if missing else _return_ratio(closes[dates[0]], closes[dates[-1]])))
    return windows


def _position_analysis(
    position: PortfolioPosition, overview: Overview | None, history: list[_Observation], now: datetime,
    *, completed_equity: bool = False,
) -> PositionAnalysis:
    row = PositionAnalysis(**position.model_dump())
    if overview is None:
        row.missingReason = "overview_missing"
        return row
    if overview.instrument.id != position.instrumentId:
        row.missingReason = "instrument_mismatch"
        return row

    row.source = overview.marketMeta.source
    row.assetClass = overview.instrument.assetClass
    row.currency = _currency(overview) or None
    if row.currency is None or not history:
        row.missingReason = "currency_missing" if row.currency is None else "price_missing"
        return row

    latest = history[-1]
    meta = overview.marketMeta
    demo = row.source == DEMO_SOURCE
    # At the opening bell a completed daily close stops being a current valuation,
    # but remains a valid comparison until the next daily bar is due.
    confirmed = meta.status == "fresh" and latest.close_at == meta.through
    asset = overview.instrument.assetClass
    row.verifiedClose = (confirmed and not demo and latest.bar.sessionDate == current_price_session(
        asset, now, completed_equity=True,
    ))
    if completed_equity or asset == "crypto":
        fresh = row.verifiedClose or (demo and confirmed)
    else:
        fresh = confirmed and (demo or latest.bar.sessionDate == current_price_session(asset, now))
    row.status = "demo" if demo else "fresh" if fresh else "stale"
    row.priceDate = latest.bar.sessionDate
    row.priceAt = latest.close_at
    row.close = latest.bar.close
    row.marketValue = position.quantity * row.close
    if position.entryPrice is not None:
        row.unrealizedPnl = position.quantity * (row.close - position.entryPrice)
        row.unrealizedReturnRatio = _return_ratio(position.entryPrice, row.close)
    if fresh and len(history) >= 2 and _contiguous(history[-2:]):
        previous = history[-2]
        row.day = PositionDay(
            startAt=previous.close_at, startMarketValue=position.quantity * previous.bar.close,
            pnl=position.quantity * (row.close - previous.bar.close), returnRatio=_return_ratio(previous.bar.close, row.close),
        )
    return row


def _daily_returns(history: list[_Observation]) -> dict[_Interval, float]:
    return {
        (previous.close_at, current.close_at): _return_ratio(previous.bar.close, current.bar.close)
        for previous, current in pairwise(history) if current.previous_date == previous.bar.sessionDate
    }


def _correlation(
    instrument: str, other: str, left: dict[_Interval, float], right: dict[_Interval, float], *, benchmark: bool = False,
) -> ReturnCorrelation:
    overlap = sorted(left.keys() & right.keys())
    value = None
    if len(overlap) >= 3:
        first = [left[interval] for interval in overlap]
        second = [right[interval] for interval in overlap]
        if all(not isclose(min(values), max(values), rel_tol=1e-12, abs_tol=1e-15) for values in (first, second)):
            value = max(-1.0, min(1.0, correlation(first, second)))
    return ReturnCorrelation(
        instrumentId=instrument, otherInstrumentId=other, otherIsBenchmark=benchmark,
        sampleCount=len(overlap), correlation=value,
    )


def _attribution(
    rows: list[tuple[str, PositionDay]], interval: _Interval, benchmark_return: float | None,
) -> DailyAttribution:
    total_start = fsum(day.startMarketValue for _, day in rows)
    total_pnl = fsum(day.pnl for _, day in rows)
    pnl_by_sector = defaultdict(list)
    for sector, day in rows:
        day.contributionRatio = day.pnl / total_start
        pnl_by_sector[sector].append(day.pnl)
    by_sector = {}
    for sector, values in sorted(pnl_by_sector.items()):
        pnl = fsum(values)
        by_sector[sector] = SectorContribution(pnl=pnl, contributionRatio=pnl / total_start)
    return_ratio = total_pnl / total_start
    return DailyAttribution(
        startAt=interval[0], endAt=interval[1], positionCount=len(rows), startMarketValue=total_start,
        pnl=total_pnl, returnRatio=return_ratio, benchmarkReturnRatio=benchmark_return,
        relativeReturnRatio=None if benchmark_return is None else return_ratio - benchmark_return, bySector=by_sector,
    )


def _currency_analysis(
    rows: list[PositionAnalysis], scenarios: list[StressScenario], benchmark_returns: dict[_Interval, float],
) -> CurrencyAnalysis:
    values_by_sector = defaultdict(list)
    by_interval: dict[_Interval, list[tuple[str, PositionDay]]] = defaultdict(list)
    tech = other = crypto = 0.0
    for row in rows:
        values_by_sector[row.sector].append(row.marketValue)
        if row.day is not None and row.priceAt is not None:
            by_interval[row.day.startAt, row.priceAt].append((row.sector, row.day))
        exposure = row.marketValue * row.leverage
        if row.assetClass == "crypto":
            crypto += exposure
        elif row.sector.casefold() in _TECH_SECTORS:
            tech += exposure
        else:
            other += exposure

    total = fsum(row.marketValue for row in rows)
    sectors = {}
    for sector, values in sorted(values_by_sector.items()):
        value = fsum(values)
        sectors[sector] = SectorExposure(marketValue=value, weightRatio=value / total)
    impacts = {}
    for scenario in scenarios:
        pnl = (
            tech * scenario.technologyEquityShockRatio
            + other * scenario.otherEquityShockRatio
            + crypto * scenario.cryptoShockRatio
        )
        impacts[scenario.id] = StressImpact(pnl=pnl, returnRatio=pnl / total)
    return CurrencyAnalysis(
        marketValue=total, pricedPositionCount=len(rows), stalePositionCount=sum(row.status == "stale" for row in rows),
        oldestPriceAt=min(row.priceAt for row in rows), latestPriceAt=max(row.priceAt for row in rows),
        sectorExposures=sectors,
        dailyAttributions=[
            _attribution(positions, interval, benchmark_returns.get(interval))
            for interval, positions in sorted(by_interval.items())
        ],
        scenarioImpacts=impacts,
    )


def analyze_portfolio(
    positions: list[PortfolioPosition], overviews: dict[str, Overview], benchmark: Overview | None = None,
    *, now: datetime, completed_equity: bool = False,
) -> PortfolioAnalysis:
    """按报价币种汇总真实行情下的持仓，收益、权重和冲击均使用小数比率。"""
    scenarios = [
        StressScenario(
            id=key, label=label, rateShockBps=rate, technologyEquityShockRatio=tech,
            otherEquityShockRatio=other, cryptoShockRatio=crypto,
        )
        for key, label, rate, tech, other, crypto in (
            ("technologyDown", "科技股下跌", None, -0.10, 0.00, 0.00),
            ("technologyUp", "科技股上涨", None, 0.10, 0.00, 0.00),
            ("ratesUp", "利率上升", 100, -0.08, -0.03, -0.06),
            ("ratesDown", "利率下降", -100, 0.08, 0.03, 0.06),
        )
    ]
    histories = {
        instrument_id: _observations(overview)
        for instrument_id in dict.fromkeys(position.instrumentId for position in positions)
        if (overview := overviews.get(instrument_id)) is not None and overview.instrument.id == instrument_id
    }
    rows = [
        _position_analysis(position, overviews.get(position.instrumentId), histories.get(position.instrumentId, []), now,
                           completed_equity=completed_equity)
        for position in positions
    ]
    by_currency = defaultdict(list)
    demo_by_currency = defaultdict(list)
    for row in rows:
        if row.status in ("fresh", "stale"):
            by_currency[row.currency].append(row)
        elif row.status == "demo":
            demo_by_currency[row.currency].append(row)

    benchmark_id = benchmark.instrument.id if benchmark is not None else None
    benchmark_currency = None
    benchmark_returns = {}
    if benchmark is not None and benchmark.marketMeta.source != DEMO_SOURCE:
        benchmark_currency = _currency(benchmark)
        benchmark_returns = _daily_returns(_observations(benchmark))

    priced_ids = sorted({row.instrumentId for group in by_currency.values() for row in group})
    returns = {instrument_id: _daily_returns(histories[instrument_id]) for instrument_id in priced_ids}
    correlations = [_correlation(left, right, returns[left], returns[right]) for left, right in combinations(priced_ids, 2)]
    if benchmark_currency and benchmark_id is not None:
        correlations.extend(
            _correlation(key, benchmark_id, returns[key], benchmark_returns, benchmark=True)
            for key in priced_ids if key != benchmark_id
        )
    return PortfolioAnalysis(
        positions=rows,
        byCurrency={
            currency: _currency_analysis(group, scenarios, benchmark_returns if currency == benchmark_currency else {})
            for currency, group in sorted(by_currency.items())
        },
        demoByCurrency={currency: _currency_analysis(group, scenarios, {}) for currency, group in sorted(demo_by_currency.items())},
        missingPositionCount=sum(row.status == "missing" for row in rows),
        demoPositionCount=sum(row.status == "demo" for row in rows),
        leveragedPositionCount=sum(row.leverage > 1 for row in rows),
        benchmarkId=benchmark_id, correlations=correlations, scenarioDefinitions=scenarios,
        limitations=[
            "按报价币种分别汇总真实行情和合成样例。美股开盘后，上一交易日收盘价在当前估值中标为已过期。",
            "单日贡献以同币种、同收盘区间且有完整日线的持仓期初市值为分母，按期内数量不变计算。",
            "相关性使用相同起止时刻的本币日收益，至少需要三个重合区间和两组非常数序列。",
            "压力情景使用预设价格冲击。持仓的杠杆参数只放大或缩小情景冲击，实际账户杠杆需另行测算。",
        ],
    )
