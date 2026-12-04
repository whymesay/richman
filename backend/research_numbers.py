from datetime import date, datetime, timedelta
from math import isfinite

from .research_models import Change, Claim, EvidenceItem, MarketMark, NumericFact, NumericMetric, ResearchPeriod


_LABELS: dict[NumericMetric, str] = {
    "gross_margin": "GAAP 毛利率", "gross_margin_change": "GAAP 毛利率变动", "net_margin": "净利率",
    "daily_return": "单日收益率", "weekly_return": "本周累计收益率", "intraday_return": "盘中较前收盘收益率",
    "mean_event_return": "平均事件窗口收益率", "implied_probability": "盘口隐含概率", "probability_change": "盘口隐含概率变动",
    "btc_window_return": "同窗口收益率",
}


def numeric_claim(
    subject: str, metric: NumericMetric, value: float, refs: list[str], *,
    start_date: date | None = None, end_date: date | None = None,
    start_at: datetime | None = None, end_at: datetime | None = None,
) -> Claim:
    unit = "pp" if metric.endswith("_change") else "%"
    display = " 个百分点" if unit == "pp" else "%"
    return Claim(
        text=f"{subject} · {_LABELS[metric]} {value:.2f}{display}", evidenceIds=refs,
        numericFact=NumericFact(subject=subject, metric=metric, value=value, unit=unit, startDate=start_date,
                                endDate=end_date, startAt=start_at, endAt=end_at),
    )


def material_numeric_claims(item: EvidenceItem) -> list[Claim]:
    if item.material is None or item.nature != "official" or len(item.instruments) != 1:
        return []
    claims = []
    for metric in item.material.financials:
        if metric.label != "GAAP 毛利率" or metric.unit != "%":
            continue
        subject = item.instruments[0]
        claims.append(numeric_claim(subject, "gross_margin", metric.value, [item.id],
                                    start_date=metric.start, end_date=metric.end))
        if metric.previousValue is not None and metric.previousEnd is not None:
            change = metric.value - metric.previousValue
            if isfinite(change):
                claims.append(numeric_claim(subject, "gross_margin_change", change, [item.id],
                                            start_date=metric.previousEnd, end_date=metric.end))
    return claims


def market_numeric_claims(
    marks: list[MarketMark], changes: list[Change], evidence: dict[str, EvidenceItem], period: ResearchPeriod,
) -> list[Claim]:
    claims = []
    for mark in marks:
        if mark.evidenceId not in evidence:
            continue
        refs = [mark.evidenceId]
        if mark.category == "probability" and mark.asOf is not None:
            claims.append(numeric_claim(mark.id, "implied_probability", mark.value, refs, end_at=mark.asOf))
        elif mark.category in ("equity", "crypto") and mark.move is not None and mark.date is not None:
            metric = ("intraday_return" if mark.quality == "delayed" else
                      "weekly_return" if period == "weekly" else "daily_return")
            week_start = mark.date - timedelta(days=mark.date.weekday()) if metric == "weekly_return" else None
            claims.append(numeric_claim(mark.id.removesuffix(":intraday"), metric, mark.move, refs,
                                        start_date=week_start, end_date=mark.date, end_at=mark.asOf))
    for change in changes:
        current, previous = evidence.get(change.evidenceId), evidence.get(change.previousEvidenceId)
        if (change.unit == "pp" and current and current.kind == "probability" and current.observedAt
                and previous and previous.kind == "probability" and previous.observedAt):
            claims.append(numeric_claim(change.id, "probability_change", change.delta, [current.id, previous.id],
                                        start_at=previous.observedAt, end_at=current.observedAt))
    return claims
