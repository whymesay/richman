"""Point-in-time US stock screening for research reports and their downstream readers."""

from datetime import UTC, date, datetime, timedelta

from . import alphapilot
from .models import Instrument
from .research_analysis import BENCHMARK_ID, BOND_ID, INDEX_ID, SECTOR_ID, key
from .research_models import EvidenceItem, ResearchReport, StockSelection


INDEX_LABELS = {"sp500": "标普500", "nasdaq100": "纳指100", "dowjones": "道指"}
MAX_PERIOD_AGE = timedelta(days=180)


def _points(value: float | None, revenue: float, weight: int) -> int | None:
    if value is None:
        return None
    # Diminishing marginal weight keeps high-margin names distinguishable without hard cutoffs.
    return round(weight * (value / (abs(value) + revenue * 0.25))) if value else 0


def _contribution(points: int | None) -> str:
    return f"{points:+d}" if points is not None else "缺失"


def _statement(
    filings: list[alphapilot.AlphaPilotFiling], since: date, now: datetime,
) -> tuple[date | None, datetime | None, int | None, int | None, str]:
    # Latest fiscal end first, then the latest filing (including amendments).
    # Use one duration from one filing. Cash flow often only exists year-to-date.
    candidates = [(fact.end, filing.availableAt, filing.accession, filing)
                  for filing in filings if filing.availableAt <= now for fact in filing.facts
                  if since <= fact.end <= filing.availableAt.date() and fact.start and fact.span in ("Q", "H", "9M", "FY")]
    if not candidates:
        return None, None, None, None, "近 180 天无可用报告期"
    end, stamp, _, filing = max(candidates, key=lambda row: row[:3])
    facts = [fact for fact in filing.facts if fact.end == end and fact.start and fact.span in ("Q", "H", "9M", "FY")]
    start = min(fact.start for fact in facts)
    rows = [fact for fact in facts if fact.start == start]
    note = f"{filing.form} {start} 至 {end}，{stamp:%Y-%m-%d %H:%M:%S} UTC 披露，CIK {filing.cik}，申报 {filing.accession}"
    if len({(fact.unit, fact.span) for fact in rows}) != 1 or len({fact.item for fact in rows}) != len(rows):
        return end, stamp, None, None, f"{note}，科目口径冲突"
    values = {fact.item: fact.value for fact in rows}
    revenue, profit, cash = (values.get(name) for name in ("revenue", "net_income", "operating_cash_flow"))
    note += f"。{rows[0].span}（{rows[0].unit}）" + "，".join(
        f"{label} {value:,.2f}" if value is not None else f"{label}缺失"
        for label, value in (("营收", revenue), ("净利润", profit), ("经营现金流", cash)))
    # Balance-sheet facts are point-in-time context. Never divide them by period flows.
    for name, label in (("total_assets", "总资产"), ("total_liabilities", "总负债")):
        matches = [f for f in filing.facts if f.item == name and f.end == end and f.span == "I"
                   and f.start is None and f.unit == rows[0].unit]
        if len(matches) == 1:
            note += f"，{label} {matches[0].value:,.2f}"
    if revenue is None or revenue <= 0:
        return end, stamp, None, None, note
    return end, stamp, _points(profit, revenue, 25), _points(cash, revenue, 20), note


def collect_selections(
    instruments: list[Instrument], now: datetime,
) -> tuple[dict[str, StockSelection], list[EvidenceItem], list[str]]:
    now = now.astimezone(UTC)
    today = now.date()
    since = today - MAX_PERIOD_AGE
    symbols = {item.id: item.symbol.upper().replace(".", "-") for item in instruments
               if item.assetClass == "equity" and item.currency == "USD"
               and item.id not in (BENCHMARK_ID, INDEX_ID, SECTOR_ID, BOND_ID)}
    if not symbols:
        return {}, [], []
    limits = []
    financials_available = True
    try:
        filings = alphapilot.recent_filings(list(symbols.values()), now, since)
    except (OSError, ValueError):
        financials_available = False
        filings = {}
        limits.append("AlphaPilot 美股财报暂不可用，本轮暂停选股评分。")
    indexes = {}
    for name, label in INDEX_LABELS.items():
        try:
            snapshot = alphapilot.index_snapshot(name, today, now)
            if snapshot.coverageStart <= today:
                indexes[label] = {member.symbol.replace(".", "-") for member in snapshot.members}
        except (OSError, ValueError):
            pass
        if label not in indexes:
            limits.append(f"AlphaPilot {label}成分暂缺，本轮不计该指数。")
    selections, evidence = {}, []
    for asset, symbol in symbols.items():
        members = [label for label, names in indexes.items() if symbol in names]
        end, stamp, profit, cash, note = _statement(filings.get(symbol, []), since, now)
        if not stamp and not members:
            continue
        bonus = 5 if members else 0
        score = None if profit is None and cash is None else 50 + (profit or 0) + (cash or 0) + bonus
        membership = "、".join(members) or ("已查指数均未入选" if indexes else "成分未知")
        rating = f"选股 {score} 分" if score is not None else "暂不评分"
        title = f"{symbol} · {rating} · {membership}"
        detail = f"{note if financials_available else '财报暂缺'}。已核对{'、'.join(indexes) or '指数 0 项'}。"
        if score is not None:
            detail += f"基准 50，净利率 {_contribution(profit)}，经营现金流占营收 {_contribution(cash)}，指数覆盖 +{bonus}。"
        ref = key("alphapilot-selection", asset, today, title, detail)
        selections[asset] = StockSelection(evidenceId=ref, asOf=today, membersOf=members, checkedIndexes=list(indexes),
                                           periodEnd=end, availableAt=stamp, profitPoints=profit, cashFlowPoints=cash,
                                           indexPoints=bonus, score=score)
        evidence.append(EvidenceItem(id=ref, kind="fundamental", source="alphapilot", instruments=[asset],
                                     title=title, detail=detail, observedAt=now, publishedAt=stamp, eventDate=today,
                                     value=score, unit="选股分" if score is not None else None,
                                     url="https://www.alphapilot.tech/data"))
    return selections, evidence, limits


def archived_selections(
    report: ResearchReport | None, now: datetime, *, current: bool = False,
) -> dict[str, StockSelection]:
    if not report or not report.stockSelections or report.createdAt > now:
        return {}
    refs = {item.id: item for item in report.evidence if item.source == "alphapilot" and item.kind == "fundamental"}
    return {asset: row for asset, row in report.stockSelections.items()
            if (item := refs.get(row.evidenceId)) and item.instruments == [asset] and item.value == row.score
            and row.asOf == item.eventDate and row.asOf <= report.createdAt.date()
            and row.availableAt == item.publishedAt and (not row.availableAt or row.availableAt <= report.createdAt)
            and (not current or (now.date() - row.asOf <= timedelta(days=7)
                                 and (not row.periodEnd or now.date() - row.periodEnd <= MAX_PERIOD_AGE)))}
