"""Store the first observable quarterly revenue baseline, never reconstruct consensus after the fact."""

from calendar import monthrange
from datetime import date, datetime, timedelta
import re
from typing import Literal

from pydantic import BaseModel, Field

from .company_records import Citation
from .research_materials import MaterialHTML, earnings_outlook
from .research_sources import _iso_date


class Forecast(BaseModel):
    source: Literal["issuer", "yahoo", "demo"]
    period: date  # nominal month end, not necessarily the last day of an issuer's fiscal week
    dated: date
    url: str | None
    low: float = Field(gt=0, le=1e10)
    high: float = Field(gt=0, le=1e10)


class RevenueComparison(Forecast):
    actual: float | None
    actualEnd: date | None
    actualUrl: str | None
    outcome: Literal["pending", "above", "within", "below"]
    differencePct: float | None


def estimates(row, url: str, today: date) -> list[Forecast]:
    result = []
    trends = (row.get("earningsTrend") or {}).get("trend")
    if not isinstance(trends, list):
        return result
    for t in trends[:6]:
        if not isinstance(t, dict) or t.get("period") not in ("0q", "+1q"):
            continue
        end = _iso_date(t.get("endDate"))
        estimate = t.get("revenueEstimate")
        if (not end or not 7 < (end-today).days <= 200 or not isinstance(estimate, dict)
                or estimate.get("revenueCurrency") != "USD"):
            continue
        amount = estimate.get("avg")
        if isinstance(amount, dict):
            amount = amount.get("raw")
        if type(amount) in (float, int) and 0 < amount <= 1e16:
            result.append(Forecast(source="yahoo", period=end, dated=today, url=url,
                                   low=amount/1e6, high=amount/1e6))
    return result


def next_end(anchor: date) -> date:
    year, month = anchor.year + int(anchor.month > 9), (anchor.month+2) % 12 + 1
    return date(year, month, monthrange(year, month)[1])


def issuer_range(body: bytes, url: str, source: str, anchor: date) -> tuple[float, float] | None:
    """Only accept a verifiable next-quarter GAAP revenue range. No text goes into the public cache."""
    end = next_end(anchor)
    if source == "micron_ir":
        guide, _ = earnings_outlook(body, url)
        quarter = {11: 1, 2: 2, 5: 3, 8: 4}.get(end.month)
        year = end.year + int(end.month == 11)
        if not guide or guide.period.upper() not in (f"FQ{quarter}-{year}", f"FQ{quarter}-{year%100:02}"):
            return None
        targets = [r for r in guide.ranges if r.label == "营业收入" and r.basis == "GAAP" and r.unit == "USD"
                   and not r.approximate and 0 < r.low <= r.high <= 1e16]
        if len(targets) == 1:
            return targets[0].low/1e6, targets[0].high/1e6
    elif source == "nvidia_ir":
        quarter = {4: "first", 7: "second", 10: "third", 1: "fourth"}.get(end.month)
        year = end.year + int(end.month != 1)
        lines = list(MaterialHTML(body.decode("utf-8", errors="replace")).lines())
        for i, line in enumerate(lines):
            if not re.fullmatch(rf"NVIDIA[’']s outlook for the {quarter} quarter of fiscal {year} is as follows:", line, re.I):
                continue
            for sentence in lines[i+1:i+4]:
                match = re.match(r"Revenue is expected to be \$(\d{1,4}(?:\.\d+)?) billion, plus or minus (\d{1,2}(?:\.\d+)?)%\.", sentence)
                if match:
                    value, width = float(match[1])*1000, float(match[2])/100
                    if 0 < width < 1 and value > 0:
                        return round(value*(1-width), 6), round(value*(1+width), 6)
    return None


def capture(store, instrument, forecasts):
    with store.connect() as db:
        db.executemany("INSERT OR IGNORE INTO company_forecast VALUES (?,?,?,?)",
                       [(instrument, row.source, row.period.isoformat(), row.model_dump_json())
                        for row in forecasts if row.dated < row.period and row.low <= row.high])


def from_releases(public, instrument: str, now: datetime):
    from .research_public import FeedBatch, quarter_key
    from .research_profit import ISSUERS
    from .research_quarters import quarter_series
    if instrument not in ("XNAS:NVDA", "XNAS:MU"):
        return []
    key = ISSUERS[instrument]
    result = []
    with public.connect() as db:
        db.execute("BEGIN")
        snapshot = FeedBatch(public, db, now)
        series = quarter_series(public, instrument, now, batch=snapshot)
        for row in series.rows:
            source = key if row.period == series.anchor else quarter_key(key, row.period)
            _, feed = snapshot.get(public, source, now)
            if (not row.filed or row.filed > now.date() or row.imported or row.extracted
                    or not feed.batch or not feed.batch.revenueRange):
                continue
            low, high = feed.batch.revenueRange
            if 0 < low <= high <= 1e10:
                result.append(Forecast(source="issuer", period=next_end(row.period), dated=row.filed,
                                       url=row.url, low=low, high=high))
    return result


def compare(target: Forecast, rows) -> RevenueComparison:
    choices = [r for r in rows if r.period == "quarter" and r.source == target.source
               and (r.source != "yahoo" or r.revenueBasis == "total")
               and abs((r.end-target.period).days) <= 7 and target.dated < r.end and r.filed > target.dated]
    # Use first observed annual-cycle release, not a later restatement.
    row = min(choices, key=lambda r: (r.filed, r.observed)) if len({r.end for r in choices}) == 1 else None
    actual = row.revenue if row else None
    outcome, gap = "pending", None
    if actual is not None:
        outcome = "above" if actual > target.high else "below" if actual < target.low else "within"
        gap = round((actual / ((target.low+target.high)/2) - 1)*100, 3)
    return RevenueComparison(**target.model_dump(), actual=actual, outcome=outcome, differencePct=gap,
                      actualEnd=row.end if row else None, actualUrl=row.url if row else None)


def comparisons(store, scope, rows, today: date) -> list[RevenueComparison]:
    demo, instrument = scope
    if demo:
        return [compare(Forecast(source="demo", period=r.end, dated=r.end-timedelta(days=45),
                                 url=None, low=round(r.revenue*.95), high=round(r.revenue*1.02)), rows)
                for r in rows if r.source == "demo" and r.period == "quarter"][:2]
    with store.connect() as db:
        targets = db.execute("SELECT data FROM company_forecast WHERE instrument=? ORDER BY period DESC LIMIT 36",
                             (instrument,)).fetchall()
    return [compare(target, rows) for raw, in targets if (target := Forecast.model_validate_json(raw)).dated <= today]


def citations(comparisons: list[RevenueComparison], source: str):
    result = []
    for c in [c for c in comparisons if c.source == source][:3]:
        title = "公司指引" if source == "issuer" else "市场预期"
        text = f"单季收入 {c.low:g} 至 {c.high:g} 百万美元" if source == "issuer" else f"单季收入均值 {c.low:g} 百万美元"
        if c.actual is not None:
            text += f"；{c.actualEnd} 实际 {c.actual:g} 百万美元，较中值 {c.differencePct:+.2f}%"
        else:
            text += "，尚无同期可比实际值"
        result.append(Citation(id="", title=f"{c.period} 附近财季 · {title}", date=c.dated, detail=text,
                               source=title, url=c.url))
    return result
