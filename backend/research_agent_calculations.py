"""Host calculations over archived evidence, shared by publication and replay."""

from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from itertools import pairwise
from math import isclose, isfinite, prod
from statistics import fmean, stdev

from .market import VOLUME_PERIOD
from .research_agent_macro import (
    MACRO_FORMULA, REVISION_LABELS, revision_contrast, valid_macro, valid_revisions,
)
from .research_agent_quotes import QUOTE_FORMULAS, quote_change
from .research_analysis import key
from .research_filing_comparison import FILING_FORMULA, available_statement, filing_comparison, filing_contrast
from .research_metrics import prediction_close_at, prediction_window
from .research_models import (
    AgentContrast, AgentDirectionCheck, AgentOrigin, AgentTaskResult, CalculationSample, CalculationTrace,
    CalculationWindow, EvidenceItem,
)


@lru_cache(maxsize=2048)
def _target(asset: str, day: date, sessions: int) -> tuple[date, datetime] | None:
    try:
        close = prediction_close_at(asset, day)
        if close:
            # From a completed close, the next UTC midnight starts the next
            # crypto day. An equity close is already past the exchange open.
            window = prediction_window(asset, close, sessions, legacy=True)
            return window.endDate, window.endAt
    except (ValueError, OverflowError, IndexError):
        pass
    return None


def session_target(item: EvidenceItem, sessions: int, cutoff: datetime | None = None) -> date | None:
    if item.kind != "price" or not item.eventDate or len(item.instruments) != 1:
        return None
    asset = "crypto" if item.instruments[0].startswith("CRYPTO:") else "equity"
    target = _target(asset, item.eventDate, sessions)
    if not target or cutoff and item.source != "demo" and target[1] <= cutoff:
        return None
    return target[0]


OBSERVATION_FORMULA = "本次观测值 − 核查基准值"
RETURN_FORMULA = "(期末收盘价 / 期初收盘价 − 1) × 100"
SPREAD_FORMULA = "标的区间收益率 − 对照区间收益率"
DRAWDOWN_FORMULA = "各日（收盘价 / 截至当日的窗口最高收盘价 − 1）的最小值 × 100"
END_DRAWDOWN_FORMULA = "（期末收盘价 / 窗口最高收盘价 − 1）× 100"
VOLATILITY_FORMULA = "相邻收盘价简单收益率的样本标准差 × 100"
VOLATILITY_CHANGE = "本窗口日收益波动率 − 前一等长窗口日收益波动率"
DRAWDOWN_CHANGE = "本窗口最大回撤 − 前一等长窗口最大回撤"
VOLUME_FORMULA = f"当期成交量 / 此前 {VOLUME_PERIOD} 期成交量的算术平均值"


def direction_checks(evidence: list[EvidenceItem], cited: set[str]) -> list[AgentDirectionCheck]:
    """Define comparisons from local evidence only. Never trust a model-selected baseline."""
    checks = []
    for item in evidence:
        if item.id not in cited or not item.calculation or item.value is None or not isfinite(item.value):
            continue
        formula = item.calculation.formula
        if formula == VOLUME_FORMULA:
            baseline = 1
        elif formula in (OBSERVATION_FORMULA, RETURN_FORMULA, SPREAD_FORMULA, FILING_FORMULA, MACRO_FORMULA, *REVISION_LABELS, *QUOTE_FORMULAS,
                         DRAWDOWN_FORMULA, END_DRAWDOWN_FORMULA, VOLATILITY_CHANGE, DRAWDOWN_CHANGE):
            baseline = 0
        else:
            continue
        direction = "higher" if item.value > baseline else "lower" if item.value < baseline else "unchanged"
        checks.append(AgentDirectionCheck(evidenceId=item.id, referenceValue=baseline, direction=direction))
    return checks


def calculation_note(item: EvidenceItem) -> str | None:
    """Explain a signed measure without inferring cause, trading flows or significance."""
    if not item.calculation or item.value is None or not isfinite(item.value):
        return None
    formula = item.calculation.formula
    value = item.value
    if formula == VOLUME_FORMULA:
        return "高于前期均量" if value > 1 else "低于前期均量" if value < 1 else "与前期均量持平"
    if formula == FILING_FORMULA:
        return "高于对照列" if value > 0 else "低于对照列" if value < 0 else "与对照列相同"
    if formula in QUOTE_FORMULAS:
        return "高于前次快照" if value > 0 else "低于前次快照" if value < 0 else "与前次快照持平"
    if formula in REVISION_LABELS:
        return "上升" if value > 0 else "下降" if value < 0 else "持平"
    if formula == MACRO_FORMULA:
        return "较期初上升" if value > 0 else "较期初下降" if value < 0 else "与期初持平"
    if formula == DRAWDOWN_FORMULA:
        return "窗口内出现过收盘回撤，回撤为负" if value < 0 else "窗口内未出现收盘回撤，回撤为零"
    if formula == END_DRAWDOWN_FORMULA:
        return "期末低于窗口收盘峰值，回撤为负" if value < 0 else "期末处于窗口收盘峰值，回撤为零"
    if formula == VOLATILITY_FORMULA:
        return "日收益样本波动率，未年化"
    if formula == VOLATILITY_CHANGE:
        return "波动率较前期升高" if value > 0 else "波动率较前期降低" if value < 0 else "波动率与前期相同"
    if formula == DRAWDOWN_CHANGE:
        return "回撤较前期变浅" if value > 0 else "回撤较前期加深" if value < 0 else "回撤与前期相同"
    if formula == RETURN_FORMULA:
        return "区间收盘价上涨" if value > 0 else "区间收盘价下跌" if value < 0 else "区间收盘价持平"
    if formula == SPREAD_FORMULA:
        return "标的跑赢同期对照" if value > 0 else "标的跑输同期对照" if value < 0 else "与同期对照持平"
    return None


def volume_metric(volumes: list[EvidenceItem], topic: str) -> EvidenceItem | None:
    """Require one continuous, single-source series. Never include today in the average."""
    if len(volumes) != VOLUME_PERIOD + 1:
        return None
    first, last = volumes[0], volumes[-1]
    asset = "crypto" if topic.startswith("CRYPTO:") else "equity"
    symbol = first.title.partition(" 成交量 · ")[0]
    if not symbol or not first.unit or (asset == "equity" and first.unit != "股"):
        return None
    for row in volumes:
        if (row.kind != "volume" or row.value is None or row.value < 0 or not row.eventDate
                or row.instruments != [topic] or row.source != first.source or row.unit != first.unit
                or row.title != f"{symbol} 成交量 · {row.eventDate}" or row.observedAt != first.observedAt
                or row.id != key("window-volume", topic, row.source, row.unit, row.eventDate, float(row.value))):
            return None
    for left, right in pairwise(volumes):
        target = _target(asset, left.eventDate, 1)
        if not target or target[0] != right.eventDate:
            return None
    try:
        average = fmean(row.value for row in volumes[:-1])
    except OverflowError:
        return None
    if average <= 0 or not isfinite(average) or not isfinite(last.value / average):
        return None
    inputs = [row.id for row in volumes]
    return EvidenceItem(
        id=key("volume-ratio", *inputs), kind="calculation", instruments=[topic],
        title=f"{symbol} · 成交量相对此前 {VOLUME_PERIOD} 期均量", source=last.source,
        value=last.value / average, unit="倍", eventDate=last.eventDate, observedAt=last.observedAt,
        detail=(f"对照期 {first.eventDate} 至 {volumes[-2].eventDate}，均量 {average:,} {first.unit}。"
                f"{last.eventDate} 的成交量为 {last.value:,} {first.unit}，未计入均量。成交量无法区分资金流向。"),
        calculation=CalculationTrace(formula=VOLUME_FORMULA, inputEvidenceIds=inputs),
    )


@dataclass(frozen=True)
class DrawdownBounds:
    earliest_shallower: int | None
    negative_next: bool


def drawdown_bounds(item: EvidenceItem, rows: dict[str, EvidenceItem]) -> DrawdownBounds | None:
    """What can change when one new close enters a rolling drawdown window?

    A retained peak/trough fixes a lower bound on depth regardless of the
    incoming price. For equal drawdowns use the last peak attaining that depth.
    """
    if not item.calculation or item.calculation.formula != DRAWDOWN_FORMULA:
        return None
    prices = [rows.get(ref) for ref in item.calculation.inputEvidenceIds]
    if len(prices) < 3 or any(not p or p.kind != "price" or p.value is None or p.value <= 0 for p in prices):
        return None
    values = [row.value for row in prices]
    peak = worst_peak = 0
    depth = 0.0
    for index, value in enumerate(values):
        if value >= values[peak]:
            peak = index
        fall = 1 - value / values[peak]
        if fall >= depth:
            depth = fall
            worst_peak = peak
    return DrawdownBounds(
        earliest_shallower=worst_peak + 1 if depth else None,
        negative_next=any(b < a for a, b in pairwise(values[1:])),
    )


def risk_metrics(prices: list[EvidenceItem], symbol: str) -> list[EvidenceItem]:
    sessions = len(prices) - 1
    inputs = [price.id for price in prices]
    peak = high = low = prices[0]
    worst = 0.0
    for bar in prices[1:]:
        if bar.value > peak.value:
            peak = bar
        drawdown = bar.value / peak.value - 1
        if drawdown < worst:
            worst, high, low = drawdown, peak, bar
    last = prices[-1]
    period = f"{prices[0].eventDate} 至 {last.eventDate}"
    drawdown_note = (f"峰值日 {high.eventDate}，谷值日 {low.eventDate}。" if worst < 0
                     else "窗口内的收盘价没有低于此前峰值。")
    changes = [b.value / a.value - 1 for a, b in pairwise(prices)]

    def metric(name: str, label: str, value: float, formula: str, note: str) -> EvidenceItem:
        return EvidenceItem(
            id=key("risk-window", name, *inputs), kind="calculation", instruments=prices[-1].instruments,
            title=f"{symbol} · {sessions} 期{label}", source=prices[-1].source,
            value=value * 100, unit="%", eventDate=last.eventDate, observedAt=prices[-1].observedAt,
            detail=f"{period}。{note}按连续收盘价计算，不含盘中波动、股息与费用。",
            calculation=CalculationTrace(formula=formula, inputEvidenceIds=inputs),
        )

    return [
        metric("max_drawdown", "最大回撤", worst,
               DRAWDOWN_FORMULA, drawdown_note),
        metric("end_drawdown", "期末回撤", last.value / peak.value - 1,
               END_DRAWDOWN_FORMULA, f"窗口峰值日 {peak.eventDate}。"),
        metric("daily_volatility", "日收益波动率", stdev(changes),
               VOLATILITY_FORMULA, f"共 {sessions} 个收益样本，分母为样本数减一，未年化。"),
    ]


def risk_change(current: EvidenceItem, previous: EvidenceItem) -> EvidenceItem | None:
    """Compare contiguous equal-length samples. Only the boundary close is shared."""
    first, second = previous.calculation, current.calculation
    if (not first or not second or first.formula != second.formula
            or current.value is None or previous.value is None or current.unit != "%" or previous.unit != "%"
            or current.instruments != previous.instruments or current.source != previous.source
            or not previous.eventDate or not current.eventDate or previous.eventDate >= current.eventDate):
        return None
    prior, latest = first.inputEvidenceIds, second.inputEvidenceIds
    if (len(prior) not in (6, 21, 61) or len(prior) != len(latest) or prior[-1] != latest[0]
            or set(prior[:-1]).intersection(latest[1:])):
        return None
    if first.formula == DRAWDOWN_FORMULA:
        formula, label = DRAWDOWN_CHANGE, "最大回撤变化"
        interpretation = "回撤用非正数表示，差额为正表示本期回撤较浅。"
    elif first.formula == VOLATILITY_FORMULA:
        formula, label = VOLATILITY_CHANGE, "日收益波动率变化"
        interpretation = "样本标准差未年化，差值不能说明统计显著性。"
    else:
        return None
    periods = len(prior) - 1
    symbol = current.title.partition(" · ")[0]
    refs = [current.id, previous.id]
    return EvidenceItem(
        id=key("risk-change", *refs), kind="calculation", source=current.source,
        instruments=current.instruments, title=f"{symbol} · 相邻 {periods} 期{label}",
        value=current.value - previous.value, unit="个百分点",
        eventDate=current.eventDate, observedAt=current.observedAt,
        detail=(f"本期截至 {current.eventDate}，前期截至 {previous.eventDate}。"
                f"每段 {periods} 个日收益，只共用分界日收盘价。{interpretation}"),
        calculation=CalculationTrace(formula=formula, inputEvidenceIds=refs),
    )


def interval_return(first: EvidenceItem, last: EvidenceItem, sessions: int) -> EvidenceItem:
    symbol = first.title.partition(" 收盘价 · ")[0]
    inputs = [first.id, last.id]
    return EvidenceItem(
        id=key("window-return", sessions, *inputs), kind="calculation", instruments=last.instruments,
        title=f"{symbol} · 连续 {sessions} 期收盘收益率", source=last.source,
        value=(last.value / first.value - 1) * 100, unit="%", eventDate=last.eventDate,
        observedAt=last.observedAt,
        detail=f"{first.eventDate} 至 {last.eventDate}，按完整日线计算，不含股息。",
        calculation=CalculationTrace(formula=RETURN_FORMULA, inputEvidenceIds=inputs),
    )


def relative_spread(own: EvidenceItem, peer: EvidenceItem, start: date,
                    samples: list[CalculationSample]) -> EvidenceItem:
    sessions = len(samples)
    topic, benchmark = own.instruments[0], peer.instruments[0]
    symbol = own.title.partition(" · ")[0]
    other = peer.title.partition(" · ")[0]
    window = CalculationWindow(
        startDate=start, endDate=own.eventDate, sampleCount=len(samples),
        firstSampleDate=samples[0].sessionDate, lastSampleDate=samples[-1].sessionDate,
        sources={topic: own.source, benchmark: peer.source}, pairedReturns=samples,
        alignment="同类资产、同报价货币，每个完整交易日逐项对齐，未补齐缺失值。",
    )
    inputs = [own.id, peer.id]
    return EvidenceItem(
        id=key("relative-window", *inputs, window.model_dump_json()), kind="calculation",
        instruments=[topic, benchmark], source=own.source if own.source == peer.source else "richman",
        title=f"{symbol} 相对 {other} · {sessions} 期收益差",
        value=own.value - peer.value, unit="个百分点", eventDate=own.eventDate,
        observedAt=max(own.observedAt, peer.observedAt),
        detail=f"{start} 至 {own.eventDate}，区间收盘收益率之差，不含股息、费用。",
        calculation=CalculationTrace(formula=SPREAD_FORMULA, inputEvidenceIds=inputs, window=window),
    )


def _close(row: EvidenceItem, asset: str, start: EvidenceItem) -> bool:
    symbol = start.title.partition(" 收盘价 · ")[0]
    return bool(
        symbol and row.kind == "price" and row.value and row.value > 0 and row.eventDate and row.unit
        and row.title == f"{symbol} 收盘价 · {row.eventDate}" and row.observedAt and row.observedAt == start.observedAt
        and row.instruments == [asset] and row.source == start.source and row.unit == start.unit
        # A provider may pass an integer close. Pydantic reads the same
        # value as a float after a round trip through the archive.
        and (row.id == key("window-price", asset, row.source, row.eventDate, row.value)
             or row.value.is_integer() and row.id == key("window-price", asset, row.source, row.eventDate, int(row.value)))
    )


def _valid_return(row: EvidenceItem, inputs: list[EvidenceItem]) -> bool:
    if len(inputs) != 2 or len(row.instruments) != 1:
        return False
    start, end = inputs
    if not all(_close(price, row.instruments[0], start) for price in inputs):
        return False
    return any(row.id == key("window-return", sessions, start.id, end.id)
               and session_target(start, sessions) == end.eventDate
               and row == interval_return(start, end, sessions) for sessions in (1, 5, 20, 60))


def _valid_spread(row: EvidenceItem, inputs: list[EvidenceItem], evidence: dict[str, EvidenceItem]) -> bool:
    window = row.calculation.window
    if not window or not window.pairedReturns or len(inputs) != 2 or len(set(row.instruments)) != 2:
        return False
    left, right = inputs
    samples = window.pairedReturns
    if (any(item.kind != "calculation" or not item.calculation or item.calculation.formula != RETURN_FORMULA
            or len(item.instruments) != 1 or not item.observedAt or not item.eventDate or item.value is None
            for item in inputs)
            or len(samples) not in (1, 5, 20, 60)
            or left.instruments[0].startswith("CRYPTO:") != right.instruments[0].startswith("CRYPTO:")
            or row != relative_spread(left, right, window.startDate, samples)):
        return False
    asset = "crypto" if left.instruments[0].startswith("CRYPTO:") else "equity"
    previous = window.startDate
    for sample in samples:
        target = _target(asset, previous, 1)
        if (not target or target[0] != sample.sessionDate or sample.leftReturn <= -1 or sample.rightReturn <= -1):
            return False
        previous = sample.sessionDate
    if previous != window.endDate:
        return False
    # Each side must use the very same dates and quote currency. Recompound
    # the saved daily pairs to independently check both endpoint returns.
    units = set()
    for metric, field in ((left, "leftReturn"), (right, "rightReturn")):
        first, last = [evidence[ref] for ref in metric.calculation.inputEvidenceIds]
        units.add(first.unit)
        compounded = prod(1 + getattr(sample, field) for sample in samples) - 1
        if (first.eventDate != window.startDate or last.eventDate != window.endDate
                or not isclose(compounded * 100, metric.value, abs_tol=1e-9, rel_tol=1e-10)):
            return False
    return len(units) == 1


def cross_checks(evidence: list[EvidenceItem], origin: AgentOrigin) -> list[AgentContrast]:
    """Identify opposing observations, independently of the model's chosen narrative."""
    by_id = {item.id: item for item in evidence}
    found = []
    if contrast := revision_contrast(evidence):
        found.append(contrast)
    for ref in origin.evidenceIds:
        item = by_id.get(ref)
        if item and item.material and item.material.financials:
            if available_statement(item, origin.asOf) and (pair := filing_contrast(item, by_id)):
                found.append(pair)
                break
    # Pick the largest observed spread with opposing signs, keeping the
    # comparison about the same instrument, dates and currency.
    candidates = [row for row in evidence if row.calculation and row.calculation.window
                  and row.calculation.formula == SPREAD_FORMULA
                  and row.instruments[:1] == [origin.topic] and row.value is not None
                  and len(row.calculation.inputEvidenceIds) == 2]
    for spread in sorted(candidates, key=lambda row: abs(row.value), reverse=True):
        own = by_id.get(spread.calculation.inputEvidenceIds[0])
        if not own or own.value is None:
            continue
        # Only highlight divergences visible to a hundredth as priority contrasts.
        # Per-observation directions and the full evidence view use the raw value.
        absolute, relative = round(own.value, 2), round(spread.value, 2)
        if absolute > 0 > relative or absolute < 0 < relative:
            direction = "上涨，但跑输同期基准" if absolute > 0 else "下跌，但跑赢同期基准"
            found.append(AgentContrast(kind="relative_return", evidenceIds=[own.id, spread.id],
                                       detail=f"同一观察窗口内，标的收盘价{direction}。"))
            break
    return found


def valid_calculations(task: AgentTaskResult, evidence: dict[str, EvidenceItem]) -> bool:
    """Never use model output or a fresh provider query to fill a broken calculation."""
    if not valid_revisions(task, evidence):
        return False
    risks = {}
    filings = None
    for row in evidence.values():
        if row.kind != "calculation":
            if row.calculation:
                return False
            continue
        trace = row.calculation
        if not trace or row.value is None:
            return False
        inputs = [evidence[ref] for ref in trace.inputEvidenceIds]
        if task.comparison and row.id == task.comparison.deltaId:
            continue  # The direction check validates this separately, including any revised baseline.
        if trace.formula == RETURN_FORMULA:
            if not _valid_return(row, inputs):
                return False
        elif trace.formula == SPREAD_FORMULA:
            if not _valid_spread(row, inputs, evidence):
                return False
        elif trace.formula in (DRAWDOWN_CHANGE, VOLATILITY_CHANGE):
            if len(inputs) != 2 or risk_change(*inputs) != row:
                return False
        elif trace.formula == VOLUME_FORMULA:
            if volume_metric(inputs, task.origin.topic) != row:
                return False
        elif trace.formula in QUOTE_FORMULAS:
            if (len(inputs) != 2 or inputs[0].id not in task.origin.evidenceIds
                    or quote_change(task.origin.topic, *inputs) != row):
                return False
        elif trace.formula in REVISION_LABELS:
            continue  # Recomputed together with both versions above.
        elif trace.formula == MACRO_FORMULA:
            if not valid_macro(task, row, inputs, evidence):
                return False
        elif trace.formula == FILING_FORMULA:
            if filings is None:
                records = [evidence[ref] for ref in task.origin.evidenceIds
                           if available_statement(evidence[ref], task.origin.asOf)]
                expected = filing_comparison(records)
                steps = [step for step in task.steps if step.tool == "filing_comparison" and step.status == "ok"]
                filings = {item.id: item for item in expected.evidence}
                if len(steps) != 1 or steps[0].output != expected.data or steps[0].evidenceIds != list(filings):
                    return False
            if any(filings.get(item.id) != item for item in [row, *inputs]):
                return False
        else:
            # Risk metrics share one daily series. Recompute it only once for
            # all three values and reject unknown or altered formulas.
            series = tuple(trace.inputEvidenceIds)
            if series not in risks:
                if (len(series) not in (6, 21, 61)
                        or not all(_close(price, task.origin.topic, inputs[0]) for price in inputs)
                        or any(session_target(a, 1) != b.eventDate for a, b in pairwise(inputs))):
                    return False
                symbol = inputs[0].title.partition(" 收盘价 · ")[0]
                risks[series] = {item.id: item for item in risk_metrics(inputs, symbol)}
            if risks[series].get(row.id) != row:
                return False
    return True
