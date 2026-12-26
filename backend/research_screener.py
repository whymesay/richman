from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from math import isfinite
from typing import Literal

from pydantic import BaseModel, Field, FiniteFloat

from .demo import DEMO_SOURCE
from .equity_outlook import MIN_SESSIONS, EquitySignal, equity_signal, fresh_equity
from .market import NEW_YORK, current_price_session, equity_calendar, last_completed_equity_session
from .models import DailyBar, DailyIndicators, Instrument, Overview, SourceMeta, UtcDatetime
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
    signal: EquitySignal | None = None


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


@dataclass(frozen=True, slots=True)
class ScreenPrices:
    """One validated price window, with no news, articles or evidence payload."""
    instrument: Instrument
    meta: SourceMeta
    bars: list[DailyBar]
    latest: DailyIndicators | None
    signal: EquitySignal | None


def screen_prices(snapshot: Overview, cutoff: datetime, signal_day: date, history_limit: int) -> ScreenPrices:
    equity = snapshot.instrument.assetClass == "equity"
    limit = max(history_limit, MIN_SESSIONS + 1) if equity else history_limit
    bars = trailing_completed_closes(snapshot, cutoff, limit)
    matches = [i for i in snapshot.indicators if i.sessionDate == bars[-1].sessionDate] if bars else []
    latest = matches[0] if len(matches) == 1 else None
    signal = equity_signal(bars) if equity and fresh_equity(snapshot, bars, cutoff, signal_day) else None
    return ScreenPrices(snapshot.instrument, snapshot.marketMeta, bars, latest, signal)


def build_screener(
    report: ResearchReport | None, snapshots: Mapping[str, Overview | ScreenPrices], catalog: dict[str, Instrument],
    watched: list[str], now: datetime, *, history_limit: int = CLOSE_HISTORY_LIMIT,
) -> ResearchScreener:
    report_id = report.id if report else None
    created_at = report.createdAt if report else None
    cutoff = min(now, created_at) if created_at else now
    selections = archived_selections(report, now)
    evidence_ids = {item.id for item in report.evidence} if report else set()
    marks = {mark.id: mark for mark in report.marks if mark.category in ("equity", "crypto") and mark.quality != "delayed"} if report else {}
    instruments = {**catalog, **{key: snapshot.instrument for key, snapshot in snapshots.items()}}
    calendar = equity_calendar(now.astimezone(NEW_YORK).year)
    expected = {"equity": last_completed_equity_session(calendar, now), "crypto": current_price_session("crypto", now)}
    signal_day = current_price_session("equity", cutoff, completed_equity=True) if report else expected["equity"]
    completed = {key: value if isinstance(value, ScreenPrices) else screen_prices(value, cutoff, signal_day, history_limit)
                 for key, value in snapshots.items()}
    rows = []
    for asset in dict.fromkeys((*watched, *snapshots, *marks)):
        instrument = instruments.get(asset)
        if instrument is None:
            continue
        snapshot = completed.get(asset)
        bars = snapshot.bars if snapshot else []
        benchmark_id = _benchmark(instrument)
        row = ScreenerRow(instrumentId=asset, symbol=instrument.symbol, name=instrument.name,
                          assetClass=instrument.assetClass, benchmarkId=benchmark_id,
                          currency=instrument.quote or instrument.currency,
                          closeHistory=[ScreenerClose(sessionDate=item.sessionDate, close=item.close)
                                        for item in bars[-history_limit:]],
                          source=snapshot.meta.source if snapshot else None)
        if row.assetClass == "equity" and row.source != DEMO_SOURCE:
            row.selection = selections.get(asset)
        rows.append(row)
        if snapshot is None or not bars:
            continue
        bar = bars[-1]
        meta = snapshot.meta
        row.sessionDate = bar.sessionDate
        if meta.status == "fresh" and (meta.source == DEMO_SOURCE or (
            bar.sessionDate == expected[instrument.assetClass] and meta.through is not None and meta.through <= now
        )):
            row.status = "fresh"
        else:
            row.status = "stale"
        # The signal describes the report's own cutoff. Status above describes
        # freshness today, even when reopening a fixed historical report.
        row.signal = snapshot.signal
        row.cmf5 = chaikin_flow(bars, 5)
        row.cmf20 = chaikin_flow(bars, 20)
        row.return1Pct = _return_pct(bars, 1)
        row.return5Pct = _return_pct(bars, 5)
        row.return20Pct = _return_pct(bars, 20)
        benchmark = completed.get(benchmark_id) if benchmark_id else None
        reference = benchmark.bars if benchmark else []
        if (benchmark is not None and row.return20Pct is not None and len(reference) >= 21
                and (benchmark.meta.source == DEMO_SOURCE) == (meta.source == DEMO_SOURCE)
                and benchmark.instrument.assetClass == instrument.assetClass
                and benchmark.instrument.currency == instrument.currency
                and reference[-21].sessionDate == bars[-21].sessionDate and reference[-1].sessionDate == bar.sessionDate):
            reference_return = _return_pct(reference, 20)
            if reference_return is not None:
                row.relative20Pp = row.return20Pct - reference_return
        if latest := snapshot.latest:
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
