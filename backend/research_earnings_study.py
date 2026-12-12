from collections.abc import Iterable
from datetime import date, datetime
from math import isfinite
from statistics import fmean
from typing import Annotated, Literal

from pydantic import BaseModel, Field, FiniteFloat, HttpUrl, validate_call

from .demo import DEMO_SOURCE
from .market import NEW_YORK
from .models import Overview, UtcDatetime
from .research_metrics import _FeeBpsPerSide, _observations, _round_trip_fee_ratio, _study_sessions, prediction_window
from .research_models import Input, InstrumentId, Text


class EarningsSurpriseEvent(Input):
    id: Text
    instrumentId: InstrumentId
    reportDate: date
    actualAvailableAt: UtcDatetime
    actualEps: FiniteFloat
    estimateEps: FiniteFloat | None = None
    estimateCapturedAt: UtcDatetime | None = None
    fiscalYear: int | None = None
    fiscalPeriod: Text | None = None
    epsMethod: Text | None = None
    currency: Text | None = None
    actualSourceUrl: HttpUrl | None = None
    estimateSourceUrl: HttpUrl | None = None
    demo: bool = False


Partition = Literal["training", "holdout"]
ExclusionReason = Literal[
    "missing_estimate", "zero_estimate", "late_estimate", "invalid_surprise", "no_surprise",
    "pending_actual", "calendar_unavailable", "crosses_split", "missing_sessions",
]


class EarningsSurpriseSample(BaseModel):
    event: EarningsSurpriseEvent
    partition: Partition
    surpriseRatio: FiniteFloat
    direction: Literal["bullish", "bearish"]
    entryDate: date
    endDate: date
    entryAt: UtcDatetime
    endAt: UtcDatetime
    entryOpen: FiniteFloat
    endClose: FiniteFloat
    returnRatio: FiniteFloat
    directionalReturnRatio: FiniteFloat
    feeRatio: FiniteFloat
    netDirectionalReturnRatio: FiniteFloat
    netLongReturnRatio: FiniteFloat
    excessReturnRatio: FiniteFloat
    hit: bool


class EarningsSurpriseExclusion(BaseModel):
    eventId: str
    reportDate: date
    fiscalYear: int | None
    fiscalPeriod: str | None
    reason: ExclusionReason
    missingSessions: list[date] = Field(default_factory=list)


class EarningsSurpriseMetrics(BaseModel):
    sampleCount: int
    hitRate: FiniteFloat | None
    meanDirectionalReturnRatio: FiniteFloat | None
    meanReturnRatio: FiniteFloat | None
    meanNetDirectionalReturnRatio: FiniteFloat | None
    meanNetLongReturnRatio: FiniteFloat | None
    meanExcessReturnRatio: FiniteFloat | None


class EarningsSurpriseResult(BaseModel):
    instrumentId: str
    source: str | None
    lastSessionDate: date | None
    horizon: int
    splitDate: date
    feeBpsPerSide: _FeeBpsPerSide
    candidateCount: int
    training: EarningsSurpriseMetrics
    holdout: EarningsSurpriseMetrics
    samples: list[EarningsSurpriseSample]
    exclusions: list[EarningsSurpriseExclusion]
    limitations: list[str]


def _summarize(samples: list[EarningsSurpriseSample], partition: Partition) -> EarningsSurpriseMetrics:
    group = [row for row in samples if row.partition == partition]
    return EarningsSurpriseMetrics(
        sampleCount=len(group), hitRate=fmean(row.hit for row in group) if group else None,
        meanDirectionalReturnRatio=fmean(row.directionalReturnRatio for row in group) if group else None,
        meanReturnRatio=fmean(row.returnRatio for row in group) if group else None,
        meanNetDirectionalReturnRatio=fmean(row.netDirectionalReturnRatio for row in group) if group else None,
        meanNetLongReturnRatio=fmean(row.netLongReturnRatio for row in group) if group else None,
        meanExcessReturnRatio=fmean(row.excessReturnRatio for row in group) if group else None,
    )


def _surprise(event: EarningsSurpriseEvent) -> float | ExclusionReason:
    estimate, captured = event.estimateEps, event.estimateCapturedAt
    if estimate is None or captured is None:
        return "missing_estimate"
    if captured >= event.actualAvailableAt or captured.astimezone(NEW_YORK).date() >= event.reportDate:
        return "late_estimate"
    if estimate == 0:
        return "zero_estimate"
    change = (event.actualEps - estimate) / abs(estimate)
    if not isfinite(change):
        return "invalid_surprise"
    return change if change else "no_surprise"


_BASIS_PRIORITY = {"adj": 0, "gaap": 1, "ffo": 2}


def _first_reports(events: Iterable[EarningsSurpriseEvent]) -> list[EarningsSurpriseEvent]:
    # A basis published later cannot supersede the first observed result for a quarter.
    ordered = sorted(events, key=lambda item: (item.actualAvailableAt, item.reportDate,
                                               _BASIS_PRIORITY.get((item.epsMethod or "").casefold(), 3), item.id))
    quarters: set[tuple[int, str]] = set()
    reports: dict[date, EarningsSurpriseEvent] = {}
    for event in ordered:
        quarter = ((event.fiscalYear, event.fiscalPeriod.upper())
                   if event.fiscalYear is not None and event.fiscalPeriod is not None else None)
        if quarter is not None and quarter in quarters:
            continue
        if quarter is not None:
            quarters.add(quarter)
        reports.setdefault(event.reportDate, event)
    return [reports[day] for day in sorted(reports, reverse=True)]


@validate_call
def earnings_surprise_study(
    instrument_id: InstrumentId, overview: Overview | None, events: Iterable[EarningsSurpriseEvent], *,
    horizon: Annotated[int, Field(strict=True, ge=1, le=60)], split_date: date, now: UtcDatetime,
    fee_bps_per_side: _FeeBpsPerSide = 0, demo: bool = False, start: date | None = None, end: date | None = None,
) -> EarningsSurpriseResult:
    if overview is not None and (overview.instrument.id != instrument_id or overview.instrument.assetClass != "equity"):
        raise ValueError("Earnings surprise study requires prices of the selected equity")
    if overview is not None and (overview.marketMeta.source == DEMO_SOURCE) != demo:
        overview = None
    source = overview.marketMeta.source if overview is not None else None
    history = {row.bar.sessionDate: row for row in _observations(overview) if row.close_at <= now} if overview is not None else {}
    first_releases = _first_reports(event for event in events if event.instrumentId == instrument_id and event.demo == demo)
    candidates = [item for item in first_releases if (start is None or item.reportDate >= start) and (end is None or item.reportDate <= end)]

    samples: list[EarningsSurpriseSample] = []
    exclusions: list[EarningsSurpriseExclusion] = []
    for event in candidates:
        exclusion = EarningsSurpriseExclusion(eventId=event.id, reportDate=event.reportDate, fiscalYear=event.fiscalYear,
                                              fiscalPeriod=event.fiscalPeriod, reason="pending_actual")
        available = event.actualAvailableAt
        if available > now or available.astimezone(NEW_YORK).date() < event.reportDate:
            exclusions.append(exclusion)
            continue
        surprise = _surprise(event)
        if isinstance(surprise, str):
            exclusions.append(exclusion.model_copy(update={"reason": surprise}))
            continue
        try:
            window = prediction_window("equity", available, horizon)
            dates = _study_sessions("equity", window.firstOpenAt, horizon)
        except (ValueError, OverflowError):
            exclusions.append(exclusion.model_copy(update={"reason": "calendar_unavailable"}))
            continue
        partition: Partition
        if window.endDate <= split_date:
            partition = "training"
        elif event.reportDate > split_date and window.firstDate > split_date:
            partition = "holdout"
        else:
            exclusions.append(exclusion.model_copy(update={"reason": "crosses_split"}))
            continue
        missing = [session for session in dates if session not in history]
        if missing:
            exclusions.append(exclusion.model_copy(update={"reason": "missing_sessions", "missingSessions": missing}))
            continue
        entry, end = history[window.firstDate], history[window.endDate]
        realized = (end.bar.close - entry.bar.open) / entry.bar.open
        directional = realized if surprise > 0 else -realized
        fee = _round_trip_fee_ratio(entry.bar.open, end.bar.close, fee_bps_per_side)
        net, long_net = directional - fee, realized - fee
        samples.append(EarningsSurpriseSample(
            event=event, partition=partition, surpriseRatio=surprise, direction="bullish" if surprise > 0 else "bearish",
            entryDate=window.firstDate, endDate=window.endDate, entryAt=entry.open_at, endAt=end.close_at,
            entryOpen=entry.bar.open, endClose=end.bar.close, returnRatio=realized,
            directionalReturnRatio=directional, feeRatio=fee, netDirectionalReturnRatio=net,
            netLongReturnRatio=long_net, excessReturnRatio=net - long_net, hit=directional > 0,
        ))

    return EarningsSurpriseResult(
        instrumentId=instrument_id, source=source, lastSessionDate=max(history, default=None),
        horizon=horizon, splitDate=split_date, feeBpsPerSide=fee_bps_per_side,
        candidateCount=len(candidates), samples=samples, exclusions=exclusions,
        training=_summarize(samples, "training"), holdout=_summarize(samples, "holdout"), limitations=[
            "EPS 超预期幅度为（实际值 − 公告日前冻结的一致预期）÷ 预期绝对值。高于预期看涨，低于预期看跌。规则预先固定。",
            "美东分界日纳入训练期。验证期只纳入分界日后公布且入场的公告，跨分界日的样本排除。",
            "本机首次采集实际值后的第一个常规开盘入场，第 N 个完整交易日收盘离场。基准在同一窗口做多，两者均按双边成交额扣费。",
            "回放假设按开盘和收盘价成交，未另计滑点、借券成本或股息。只使用连续的完整日线，行情可能经过复权或修订，窗口可能重叠。",
        ],
    )
