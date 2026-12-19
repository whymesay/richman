"""SOFR and IORB are paired strictly by observation date. No forward fills on closures."""
import csv
import json
from datetime import date, timedelta
from io import StringIO
import re
from statistics import median
from typing import Literal

from pydantic import BaseModel, Field, FiniteFloat, model_validator

from .models import UtcDatetime

SOFR_URL = "https://markets.newyorkfed.org/api/rates/secured/sofr/last/30.json"
IORB_URL = ("https://www.federalreserve.gov/datadownload/Output.aspx?rel=PRATES"
            "&series=c27939ee810cb2e929a920a6bd77d9f6&lastobs=60&from=&to=&filetype=csv&label=include&layout=seriescolumn")
SOFR = "https://www.newyorkfed.org/markets/reference-rates/sofr"
IORB = "https://www.federalreserve.gov/monetarypolicy/reserve-balances.htm"
SUBJECT = "美国隔夜担保融资与准备金利率"
QUESTION = (
    "比较同日 SOFR 减 IORB 的利差和此前基准，区分基准调整与短期融资压力。"
    "主观察必须引用最新一期两项利率、利差和历史利差中位数。"
    "考虑月末或季末、抵押品供需和结算因素，不得将利差解释为银行信用风险、政策意图或股价方向。"
)


class RateBand(BaseModel):
    p1: FiniteFloat = Field(ge=-10, le=50)
    p25: FiniteFloat = Field(ge=-10, le=50)
    p75: FiniteFloat = Field(ge=-10, le=50)
    p99: FiniteFloat = Field(ge=-10, le=50)
    volumeBillions: FiniteFloat = Field(gt=0, le=100_000)

    def covers(self, sofr):
        return self.p1 <= self.p25 <= sofr <= self.p75 <= self.p99


class Pair(BaseModel):
    band: RateBand | None = None
    day: date
    sofr: FiniteFloat = Field(ge=-10, le=50)
    iorb: FiniteFloat = Field(ge=-10, le=50)
    spreadBp: FiniteFloat

    @model_validator(mode="after")
    def check(self):
        if self.band and not self.band.covers(self.sofr):
            raise ValueError("invalid_sofr_band")
        if self.day.weekday() >= 5 or self.spreadBp != round(100 * (self.sofr - self.iorb), 4):
            raise ValueError("invalid_spread")
        return self


class Funding(BaseModel):
    iorbCheckedAt: UtcDatetime | None = None
    points: list[Pair] = Field(min_length=25, max_length=25)
    baselineBp: FiniteFloat
    elevatedDays: int = Field(ge=0, le=5)
    state: Literal["normal", "watch", "persistent", "stale"]

    @model_validator(mode="after")
    def check(self):
        if any(not 1 <= (b.day - a.day).days <= 5 for a, b in zip(self.points, self.points[1:])):
            raise ValueError("inconsistent_window")
        baseline, count, state = grade(self.points)
        if (baseline != self.baselineBp or count != self.elevatedDays
                or (self.state != "stale" and self.state != state)):
            raise ValueError("inconsistent_grade")
        return self


def grade(points):
    baseline = median(x.spreadBp for x in points[:-5])
    threshold = max(baseline + 5, 10)
    elevated = sum(x.spreadBp >= threshold for x in points[-5:])
    state = "normal"
    if points[-1].spreadBp >= threshold:
        state = "persistent" if elevated >= 3 else "watch"
    return baseline, elevated, state


def sofr_observations(body: bytes, through: date) -> dict[date, float]:
    return sofr_export(body, through)[0]


def sofr_export(body: bytes, through: date) -> tuple[dict[date, float], dict[date, RateBand]]:
    payload = json.loads(body)
    rows = payload.get("refRates") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not 25 <= len(rows) <= 30:
        raise ValueError("sofr_history")
    series, bands = {}, {}
    older_than = through
    for row in rows:
        if not isinstance(row, dict) or row.get("type") != "SOFR":
            raise ValueError("sofr_type")
        day = _day(row.get("effectiveDate"))
        rate = row.get("percentRate")
        if (day >= older_than or day.weekday() > 4 or type(rate) not in (float, int)
                or not -10 <= rate <= 50):
            raise ValueError("sofr_observation")
        series[day] = rate
        older_than = day
        # Summary statistics may be withheld. Never impute them from another day.
        data = {f"p{k}": row.get(f"percentPercentile{k}") for k in (1, 25, 75, 99)}
        data["volumeBillions"] = row.get("volumeInBillions")
        if all(type(v) in (int, float) for v in data.values()):
            try:
                band = RateBand(**data)
                if band.covers(rate):
                    bands[day] = band
            except ValueError:
                pass
    return series, bands


def _day(value) -> date:
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d\d-\d\d", value):
        raise ValueError("rate_day")
    return date.fromisoformat(value)


def iorb_observations(body: bytes) -> dict[date, float]:
    rows = csv.reader(StringIO(body.decode("utf-8-sig")), strict=True)
    header = [next(rows, []) for _ in range(6)]
    # IOER and IORR are different, discontinued series in the same Fed download.
    columns = header[-1]
    if not columns or columns[0] != "Time Period" or columns.count("RESBM_N.D") != 1:
        raise ValueError("iorb_column")
    index = columns.index("RESBM_N.D")
    if (any(len(row) != len(columns) for row in header)
            or [row[index] for row in header[1:5]] !=
            ["Percent", "1", "NA", "PRATES/PRATES_POLICY_RATES/RESBM_N.D"]):
        raise ValueError("iorb_units")
    series = {}
    previous = None
    for row in rows:
        if len(row) != len(columns) or not re.fullmatch(r"-?\d{1,2}(?:\.\d{1,4})?", row[index]):
            raise ValueError("iorb_row")
        day = _day(row[0])
        if previous and day <= previous:
            raise ValueError("iorb_order")
        previous = day
        series[day] = float(row[index])
    if len(series) > 60:
        raise ValueError("iorb_size")
    return series


def parse_funding(sofr: dict[date, float], iorb: dict[date, float], through: date,
                  *, bands: dict[date, RateBand] | None = None) -> Funding:
    days = sorted(sofr)[-25:]
    if len(days) != 25 or days[-1] >= through or any(day not in iorb for day in days):
        raise ValueError("funding_history")
    points = [Pair(day=day, sofr=sofr[day], iorb=iorb[day], band=bands.get(day) if bands else None,
                   spreadBp=round(100 * (sofr[day] - iorb[day]), 4)) for day in days]
    baseline, count, state = grade(points)
    if through - points[-1].day > timedelta(days=5):
        state = "stale"
    return Funding(points=points, baselineBp=baseline, elevatedDays=count, state=state)


def distribution(study, now):
    """Supplementary series for the Agent. Preserve the original E-numbering of the funding packet."""
    from .research_claude import Packet
    from .research_public import PublicFact

    last = study.points[-1]
    if study.state == "stale" or last.day >= now.date() or not last.band:
        return None
    facts = []
    for point in reversed(study.points[-10:]):
        band = point.band
        if not band:
            break
        for label, value, unit in (
            ("高利率端与 SOFR 之差", (band.p99 - point.sofr) * 100, "bp"),
            ("SOFR 与低利率端之差", (point.sofr - band.p1) * 100, "bp"),
            ("利率四分位距", (band.p75 - band.p25) * 100, "bp"),
            ("SOFR 样本成交量", band.volumeBillions, "十亿美元"),
        ):
            facts.append(PublicFact(label=label, value=round(value, 4), unit=unit, date=point.day,
                                    source="SOFR", url=SOFR, basis="同日成交量加权分布 · 两端取第 99 和第 1 百分位"))
    return Packet(subject="纽约联储 · SOFR 分布与成交量", focus="funding", facts=facts, demo=False)


def rows_for(points):
    for index, row in enumerate(reversed(points)):
        for key, label, value, unit, url in (
            ("SOFR", "担保隔夜融资利率", row.sofr, "%", SOFR),
            ("IORB", "准备金余额利率", row.iorb, "%", IORB),
            ("SOFR-IORB", "隔夜融资利差", row.spreadBp, "bp", SOFR),
        ):
            if index >= 5 and key == 'SOFR-IORB':
                continue
            yield dict(label=label, unit=unit, value=value, date=row.day, basis="同日观测 · 未季调",
                       url=url, source={"SOFR": "nyfed:SOFR", "IORB": "board:IORB", "SOFR-IORB": "spread:SOFR-IORB"}[key], filed=None, start=None)
    yield dict(label="历史隔夜融资利差中位数", unit="bp", value=median(x.spreadBp for x in points[:-5]),
               date=points[-6].day, basis="此前 20 次配对观测", url=SOFR, source="spread:SOFR-IORB",
               start=points[0].day, filed=None)


def valid_funding(facts):
    if len(facts) != 56:
        return False
    try:
        points = [Pair(day=facts[i].date, sofr=facts[i].value, iorb=facts[i+1].value, spreadBp=facts[i+2].value)
                  for i in range(0, 15, 3)]
        for i in range(15, 55, 2):
            a, b = facts[i:i+2]
            points.append(Pair(day=a.date, sofr=a.value, iorb=b.value, spreadBp=round((a.value-b.value)*100, 4)))
        points.reverse()
        return (all(1 <= (b.day - a.day).days <= 5 for a, b in zip(points, points[1:]))
                and all(f.model_dump() == row for f, row in zip(facts, rows_for(points), strict=True)))
    except (TypeError, ValueError):
        return False
