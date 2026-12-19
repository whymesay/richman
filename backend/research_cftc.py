"""CFTC TFF futures only. Contract counts are not cash flows or notional amounts."""

from datetime import date
from itertools import pairwise
import json
import re

from pydantic import BaseModel, Field, FiniteFloat, model_validator, computed_field

from .research_rates import TreasuryDay
from .research_sources import _iso_date

CFTC_SOURCE = "https://publicreporting.cftc.gov/Commitments-of-Traders/TFF-Futures-Only/gpe5-46if"
CFTC_API = "https://publicreporting.cftc.gov/resource/gpe5-46if.json"
CONTRACTS = {
    "13874A": ("E-MINI S&P 500", "标普 500 E-mini"),
    "043602": ("UST 10Y NOTE", "美国 10 年期国债"),
    "133741": ("BITCOIN", "比特币"),
}
_COUNTS = (
    "open_interest_all", "asset_mgr_positions_long", "asset_mgr_positions_short",
    "lev_money_positions_long", "lev_money_positions_short",
)
CFTC_QUERY = {
    "$select": ",".join(("report_date_as_yyyy_mm_dd", "cftc_contract_market_code", "contract_market_name", *_COUNTS)),
    "$where": "cftc_contract_market_code in ('13874A','043602','133741')",
    "$order": "report_date_as_yyyy_mm_dd DESC,cftc_contract_market_code",
    "$limit": "60",
}


class ReportedSides(BaseModel):
    managersLong: int = Field(ge=0, strict=True)
    managersShort: int = Field(ge=0, strict=True)
    leveragedLong: int = Field(ge=0, strict=True)
    leveragedShort: int = Field(ge=0, strict=True)


class PositionPoint(BaseModel):
    date: date
    openInterest: int = Field(gt=0)
    managers: int
    leveraged: int
    sides: ReportedSides | None = None

    @model_validator(mode="after")
    def check_sides(self):
        row = self.sides
        if row and (self.managers != row.managersLong - row.managersShort
                    or self.leveraged != row.leveragedLong - row.leveragedShort
                    or row.managersLong + row.leveragedLong > self.openInterest
                    or row.managersShort + row.leveragedShort > self.openInterest):
            raise ValueError("inconsistent_reported_sides")
        return self


class FuturesSeries(BaseModel):
    contractCode: str
    name: str
    observations: list[PositionPoint]

    @computed_field
    @property
    def breaks(self) -> list[date]:
        return [b.date for a, b in pairwise(self.observations) if not adjacent_reports(a.date, b.date)]


def adjacent_reports(before: date, after: date) -> bool:
    """As-of dates, not publication dates. Omit changes around unverified holiday shifts."""
    # CFTC release 9336-26 changed the weekly Tuesday snapshot to Monday/Wednesday.
    switch = date(2026, 12, 14)
    gap = (after - before).days
    if after < switch:
        return 4 <= gap <= 10
    if after == switch:
        return before == date(2026, 12, 8)
    return (before >= switch and (before.weekday(), after.weekday(), gap) in {(0, 2, 2), (2, 0, 5)})


class PositionWindow(BaseModel):
    start: date
    end: date
    tenYearBp: FiniteFloat | None
    openInterestChange: int
    managersChange: int
    leveragedChange: int
    managersSharePp: FiniteFloat
    leveragedSharePp: FiniteFloat


def position_windows(series: list[FuturesSeries], rates: list[TreasuryDay]) -> list[PositionWindow]:
    """Match the two report endpoints exactly, retaining unpaired intervals locally."""
    bonds = [s for s in series if s.contractCode == "043602" and s.name == CONTRACTS["043602"][1]]
    by_day = {r.sessionDate: r.tenYearPct for r in rates}
    if len(bonds) != 1 or len(by_day) != len(rates):
        return []
    rows = bonds[0].observations
    if any(a.date >= b.date for a, b in pairwise(rows)):
        return []
    windows = []
    for a, b in pairwise(rows):
        if not adjacent_reports(a.date, b.date):
            continue
        move = None
        if a.date in by_day and b.date in by_day:
            move = round((by_day[b.date] - by_day[a.date]) * 100, 6)
        windows.append(PositionWindow(
            start=a.date, end=b.date, tenYearBp=move, openInterestChange=b.openInterest - a.openInterest,
            managersChange=b.managers - a.managers, leveragedChange=b.leveraged - a.leveraged,
            managersSharePp=round(100 * (b.managers / b.openInterest - a.managers / a.openInterest), 4),
            leveragedSharePp=round(100 * (b.leveraged / b.openInterest - a.leveraged / a.openInterest), 4),
        ))
    return windows[::-1]


def parse_positions(body: bytes, today: date) -> list[FuturesSeries]:
    rows = json.loads(body)
    if not isinstance(rows, list) or not 1 <= len(rows) <= 60:
        raise ValueError("unexpected_position_series")
    contracts = {code: {} for code in CONTRACTS}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid_position")
        code = row.get("cftc_contract_market_code")
        stamp = row.get("report_date_as_yyyy_mm_dd")
        if (not isinstance(code, str) or code not in CONTRACTS
                or row.get("contract_market_name") != CONTRACTS[code][0] or not isinstance(stamp, str)
                or stamp[10:] not in ("", "T00:00:00.000", "T00:00:00")):
            raise ValueError("unexpected_contract")
        day = _iso_date(stamp[:10])
        if not day or day > today or day in contracts[code]:
            raise ValueError("unexpected_date")
        cells = [row.get(k) for k in _COUNTS]
        if not all(isinstance(n, str) and re.fullmatch("[0-9]{1,10}", n) for n in cells):
            raise ValueError("invalid_count")
        interest, asset_long, asset_short, lev_long, lev_short = map(int, cells)
        if not interest or max(asset_long + lev_long, asset_short + lev_short) > interest:
            raise ValueError("invalid_interest")
        contracts[code][day] = PositionPoint(
            date=day, openInterest=interest, managers=asset_long - asset_short, leveraged=lev_long - lev_short,
            sides=ReportedSides(managersLong=asset_long, managersShort=asset_short,
                                leveragedLong=lev_long, leveragedShort=lev_short),
        )
    common = sorted(set.intersection(*(set(points) for points in contracts.values())))
    if len(common) < 2 or any(max(points) != common[-1] for points in contracts.values()):
        raise ValueError("incomplete_position_report")
    return [FuturesSeries(contractCode=code, name=CONTRACTS[code][1],
                          observations=[points[d] for d in common]) for code, points in contracts.items()]
