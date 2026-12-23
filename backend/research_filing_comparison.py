"""Derive comparisons from the two columns of one archived, official statement."""

from datetime import datetime
from math import isfinite
import re
from typing import TYPE_CHECKING

from .research_analysis import filing_archive, key, news_available_at
from .research_materials import FinancialMetric
from .research_models import AgentContrast, AgentOrigin, CalculationTrace, EvidenceItem, Reading

FILING_FORMULA = "本次披露列 − 同表对照列"


if TYPE_CHECKING:
    from .research_tools import ToolOutput


def available_statement(item: EvidenceItem, cutoff: datetime) -> bool:
    material = item.material
    if (item.kind != "news" or item.nature != "official" or not material or not material.financials
            or material.form not in ("10-Q", "10-Q/A", "10-K", "10-K/A") or not material.reportDate
            or not material.filed or not material.accession or not material.reportDate <= material.filed <= cutoff.date()):
        return False
    stamp = news_available_at(item)
    archive = filing_archive(item)
    if not stamp or stamp > cutoff or item.observedAt and item.observedAt > cutoff:
        return False
    if item.source != "demo" and (not archive or not re.fullmatch(r"sec:[0-9]{1,10}", item.source)
            or not archive.endswith(f"/{int(item.source[4:])}/{material.accession.replace('-', '')}/")):
        return False
    return True


def _comparable(metric: FinancialMetric, annual: bool) -> bool:
    if (metric.previousValue is None or metric.previousEnd is None or metric.previousEnd >= metric.end
            or not isfinite(metric.value - metric.previousValue) or metric.unit not in ("USD", "%")):
        return False
    gap = (metric.end - metric.previousEnd).days
    if metric.start is None:
        return metric.previousStart is None and gap <= 380
    if metric.previousStart is None or metric.previousEnd >= metric.start or not 350 <= gap <= 380:
        return False
    span = (metric.end - metric.start).days
    other = (metric.previousEnd - metric.previousStart).days
    # Cash flow can be year-to-date. Never treat it as an isolated quarter.
    bounds = [(350, 380)] if annual else [(75, 105), (165, 200), (255, 290)]
    return abs(span - other) <= 7 and any(low <= span <= high and low <= other <= high for low, high in bounds)


def _value(filing: EvidenceItem, metric: FinancialMetric, *, previous: bool) -> EvidenceItem:
    start = metric.previousStart if previous else metric.start
    end = metric.previousEnd if previous else metric.end
    value = metric.previousValue if previous else metric.value
    period = f"{start} 至 {end}" if start else f"截至 {end}"
    label = "对照" if previous else "本次"
    return EvidenceItem(
        id=key("filing-value", filing.id, metric.label, start, end, value, metric.unit),
        kind="fundamental", title=f"{metric.label} · {label}列", value=value, unit=metric.unit,
        instruments=filing.instruments, source=filing.source, nature="official", eventDate=end,
        publishedAt=filing.publishedAt, observedAt=filing.observedAt, url=filing.url if previous else str(metric.url),
        detail=f"{filing.material.form} · {filing.material.accession} · {period}。取自本次申报，可能包含追溯重述。",
    )


def _statement_rows(filing: EvidenceItem):
    material = filing.material
    archive = filing_archive(filing)
    labels = [entry.label for entry in material.financials]
    for entry in material.financials:
        if (entry.end != material.reportDate or labels.count(entry.label) != 1
                or entry.start and entry.start > entry.end or entry.unit not in ("USD", "%")
                or archive and not str(entry.url).startswith(archive)):
            continue
        yield entry, _comparable(entry, material.form in ("10-K", "10-K/A"))


def statement_rows_for_model(filing: EvidenceItem) -> list[dict]:
    rows = []
    for entry, comparable in _statement_rows(filing):
        fields = {"label", "start", "end", "unit", "value"}
        if comparable:
            fields.update({"previousValue", "previousStart", "previousEnd"})
        rows.append(entry.model_dump(mode="json", include=fields))
    return rows


def _change_id(filing: EvidenceItem, metric: FinancialMetric) -> str:
    return key("filing-change", _value(filing, metric, previous=False).id, _value(filing, metric, previous=True).id)


def filing_focus_refs(origin: AgentOrigin, current: list[EvidenceItem]) -> dict[str, list[str]]:
    """A higher priority signal must not hide a new comparable statement."""
    new = set(origin.newEvidenceIds or origin.evidenceIds)
    pairs = {}
    for item in current:
        if item.id in new and available_statement(item, origin.asOf):
            changes = [_change_id(item, entry) for entry, comparable in _statement_rows(item) if comparable]
            if changes:
                pairs[item.id] = changes
    return pairs


def cites_filing(pairs: dict[str, list[str]], reading: Reading) -> bool:
    """The same claim must link the new filing and its own measured difference."""
    return not pairs or any(filing in claim.evidenceIds and set(claim.evidenceIds).intersection(changes)
                            for claim in [*reading.summary, *reading.risks] for filing, changes in pairs.items())


def filing_contrast(filing: EvidenceItem, by_id: dict[str, EvidenceItem]) -> AgentContrast | None:
    """Compare flows from this exact filing only, over identical pairs of periods."""
    metrics = {row.label: row for row, paired in _statement_rows(filing) if paired and row.unit == "USD"}
    revenue = metrics.get("营业收入")
    if not revenue or not revenue.start:
        return None
    dates = (revenue.start, revenue.end, revenue.previousStart, revenue.previousEnd)
    for label in ("营业利润", "净利润"):
        profit = metrics.get(label)
        if not profit or (profit.start, profit.end, profit.previousStart, profit.previousEnd) != dates:
            continue
        refs = [_change_id(filing, metric) for metric in (revenue, profit)]
        if not all(ref in by_id and by_id[ref].value is not None for ref in refs):
            continue
        sales, earnings = (by_id[ref].value for ref in refs)
        if sales > 0 > earnings or sales < 0 < earnings:
            first, second = ("增加", "减少") if sales > 0 else ("减少", "增加")
            return AgentContrast(kind="filing", evidenceIds=refs,
                                 detail=f"同一申报的可比期间，营业收入同比{first}，{label}同比{second}。")
    return None


def filing_comparison(filings: list[EvidenceItem]) -> "ToolOutput":
    """Only derived differences count as new comparisons, never repackaged trigger facts."""
    # Loading the tool registry also loads the store and its validation code.
    from .research_tools import ToolOutput

    metrics = []
    values = []
    skipped = sum(len(row.material.financials) for row in filings)
    for filing in filings:
        for entry, comparable in _statement_rows(filing):
            if not comparable:
                continue
            skipped -= 1
            current = _value(filing, entry, previous=False)
            prior = _value(filing, entry, previous=True)
            values.extend((current, prior))
            balance = entry.start is None
            label = "较对照日变动" if balance else "同比变动"
            unit = "个百分点" if entry.unit == "%" else entry.unit
            metrics.append(EvidenceItem(
                id=key("filing-change", current.id, prior.id), title=f"{entry.label} · {label}", kind="calculation",
                source=filing.source, instruments=filing.instruments, value=current.value - prior.value, unit=unit,
                publishedAt=filing.publishedAt, observedAt=filing.observedAt, eventDate=entry.end, url=filing.url,
                detail=(f"{entry.previousEnd} 与 {entry.end} 的期末余额，不能视作期间流量。" if balance else
                        f"本期 {entry.start} 至 {entry.end}，对照期 {entry.previousStart} 至 {entry.previousEnd}。"
                        "使用同一申报的相应期间，绝对差额不代表增长率。"),
                calculation=CalculationTrace(formula=FILING_FORMULA,
                                             inputEvidenceIds=[current.id, prior.id]),
            ))
    if not metrics:
        return ToolOutput(status="error", error="no_comparable_filing",
                          limitations=["本次归档的财务披露没有可比的两列数据。"])
    return ToolOutput(
        data={"comparisons": len(metrics), "excluded": skipped}, evidence=[*metrics, *values],
        limitations=["已排除缺少对照值、期间不匹配或口径冲突的科目。"] if skipped else [],
    )
