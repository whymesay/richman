from datetime import date, datetime
from math import isfinite
from typing import Literal

from pydantic import BaseModel, Field, FiniteFloat

from .demo import DEMO_SOURCE
from .market import NEW_YORK, current_price_session, equity_calendar, last_completed_equity_session
from .models import DailyBar, Instrument, Overview, UtcDatetime
from .research_analysis import BENCHMARK_ID, BTC_ID
from .research_metrics import trailing_completed_closes
from .research_models import ResearchReport, StockSelection
from .research_selection import archived_selections
from .research_risk import chaikin_flow


CLOSE_HISTORY_LIMIT = 100


class ScreenerClose(BaseModel):
    sessionDate: date
    close: FiniteFloat = Field(gt=0)


class ScreenerRow(BaseModel):
    instrumentId: str
    symbol: str
    name: str
    assetClass: Literal["equity", "crypto"]
    currency: str
    closeHistory: list[ScreenerClose] = Field(
        max_length=CLOSE_HISTORY_LIMIT, description="Consecutive completed closes in the archived snapshot, oldest first.",
    )
    sessionDate: date | None = None
    source: str | None = None
    status: Literal["fresh", "stale", "unavailable"] = "unavailable"
    return1Pct: FiniteFloat | None = None
    return5Pct: FiniteFloat | None = None
    return20Pct: FiniteFloat | None = None
    relative20Pp: FiniteFloat | None = None
    benchmarkId: str | None = None
    relativeVolume20: FiniteFloat | None = None
    cmf5: FiniteFloat | None = None
    cmf20: FiniteFloat | None = None
    rsi14: FiniteFloat | None = None
    aboveSma50: bool | None = None
    evidenceId: str | None = None
    selection: StockSelection | None = None


class ResearchScreener(BaseModel):
    reportId: str | None
    reportCreatedAt: UtcDatetime | None
    freshnessCheckedAt: UtcDatetime
    rows: list[ScreenerRow]


def _benchmark(instrument: Instrument) -> str | None:
    if instrument.assetClass == "equity" and instrument.currency == "USD" and instrument.id != BENCHMARK_ID:
        return BENCHMARK_ID
    if instrument.assetClass == "crypto" and instrument.quote == "USD" and instrument.id != BTC_ID:
        return BTC_ID
    return None


def _return_pct(bars: list[DailyBar], sessions: int) -> float | None:
    if len(bars) > sessions:
        first = bars[-(sessions + 1)].close
        return (bars[-1].close - first) / first * 100
    return None


def build_screener(
    report: ResearchReport | None, snapshots: dict[str, Overview], catalog: dict[str, Instrument],
    watched: list[str], now: datetime,
) -> ResearchScreener:
    report_id = report.id if report else None
    created_at = report.createdAt if report else None
    cutoff = min(now, created_at) if created_at else now
    selections = archived_selections(report, now)
    evidence_ids = {item.id for item in report.evidence} if report else set()
    marks = {mark.id: mark for mark in report.marks if mark.category in ("equity", "crypto") and mark.quality != "delayed"} if report else {}
    instruments = {**catalog, **{key: snapshot.instrument for key, snapshot in snapshots.items()}}
    completed = {key: trailing_completed_closes(snapshot, cutoff, CLOSE_HISTORY_LIMIT) for key, snapshot in snapshots.items()}
    calendar = equity_calendar(now.astimezone(NEW_YORK).year)
    expected = {"equity": last_completed_equity_session(calendar, now), "crypto": current_price_session("crypto", now)}
    rows = []
    for asset in dict.fromkeys((*watched, *snapshots, *marks)):
        instrument = instruments.get(asset)
        if instrument is None:
            continue
        snapshot = snapshots.get(asset)
        bars = completed.get(asset, [])
        benchmark_id = _benchmark(instrument)
        row = ScreenerRow(instrumentId=asset, symbol=instrument.symbol, name=instrument.name,
                          assetClass=instrument.assetClass, benchmarkId=benchmark_id,
                          currency=instrument.quote or instrument.currency,
                          closeHistory=[ScreenerClose(sessionDate=item.sessionDate, close=item.close) for item in bars],
                          source=snapshot.marketMeta.source if snapshot else None)
        if row.assetClass == "equity" and row.source != DEMO_SOURCE:
            row.selection = selections.get(asset)
        rows.append(row)
        if snapshot is None or not bars:
            continue
        bar = bars[-1]
        meta = snapshot.marketMeta
        row.sessionDate = bar.sessionDate
        if meta.status == "fresh" and (meta.source == DEMO_SOURCE or (
            bar.sessionDate == expected[instrument.assetClass] and meta.through is not None and meta.through <= now
        )):
            row.status = "fresh"
        else:
            row.status = "stale"
        row.cmf5 = chaikin_flow(bars, 5)
        row.cmf20 = chaikin_flow(bars, 20)
        row.return1Pct = _return_pct(bars, 1)
        row.return5Pct = _return_pct(bars, 5)
        row.return20Pct = _return_pct(bars, 20)
        benchmark = snapshots.get(benchmark_id) if benchmark_id else None
        reference = completed.get(benchmark_id, []) if benchmark_id else []
        if (benchmark is not None and row.return20Pct is not None and len(reference) >= 21
                and (benchmark.marketMeta.source == DEMO_SOURCE) == (meta.source == DEMO_SOURCE)
                and benchmark.instrument.assetClass == instrument.assetClass
                and benchmark.instrument.currency == instrument.currency
                and reference[-21].sessionDate == bars[-21].sessionDate and reference[-1].sessionDate == bar.sessionDate):
            reference_return = _return_pct(reference, 20)
            if reference_return is not None:
                row.relative20Pp = row.return20Pct - reference_return
        indicators = [item for item in snapshot.indicators if item.sessionDate == bar.sessionDate]
        if len(indicators) == 1:
            latest, = indicators
            volume = latest.relativeVolume20
            if volume is not None and isfinite(volume) and volume >= 0:
                row.relativeVolume20 = volume
            if latest.rsi14 is not None and 0 <= latest.rsi14 <= 100:
                row.rsi14 = latest.rsi14
            average = latest.sma50
            if average is not None and isfinite(average) and average > 0:
                row.aboveSma50 = bar.close > average
        mark = marks.get(asset)
        if (mark is not None and mark.date == bar.sessionDate and mark.source == meta.source
                and mark.value == bar.close and mark.evidenceId in evidence_ids):
            row.evidenceId = mark.evidenceId
    return ResearchScreener(reportId=report_id, reportCreatedAt=created_at, freshnessCheckedAt=now, rows=rows)
