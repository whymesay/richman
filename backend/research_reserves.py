"""H.4.1 Wednesday balances published by the Board of Governors via FRED."""

import csv
from datetime import date, timedelta
from io import StringIO
import re

from pydantic import BaseModel, ConfigDict, Field, model_validator


SUBJECT = "美联储资产负债与银行准备金"
SERIES = {
    "WALCL": ("assets", "联储总资产"),
    "WRBWFRBL": ("reserves", "银行准备金"),
    "WDTGAL": ("treasury", "财政部一般账户"),
    "WLRRAL": ("repos", "逆回购协议总额"),
    "WLFN": ("notes", "联储券净额"),
}
URL = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=" + ",".join(SERIES) + "&cosd=2024-01-01"
HORIZONS = (1, 4, 13)


class ReserveWeek(BaseModel):
    model_config = ConfigDict(extra="forbid")
    asOf: date
    assets: int = Field(gt=0, le=100_000_000)
    reserves: int = Field(gt=0, le=100_000_000)
    treasury: int = Field(ge=0, le=100_000_000)
    repos: int = Field(ge=0, le=100_000_000)
    notes: int = Field(gt=0, le=100_000_000)

    @property
    def remainder(self):
        return self.assets - self.reserves - self.treasury - self.repos - self.notes

    @model_validator(mode="after")
    def check(self):
        # H.4.1 table 5 can have negative "other liabilities and accrued
        # dividends" (e.g. 2025-02-12). The unlisted net balance can be negative.
        if self.asOf.weekday() != 2 or max(self.reserves, self.treasury, self.repos, self.notes) > self.assets:
            raise ValueError("invalid_h41_balance")
        return self


def parse_weeks(body: bytes, through: date) -> list[ReserveWeek]:
    """Keep an uninterrupted suffix only. Never select an older convenient cut."""
    rows = csv.reader(StringIO(body.decode("utf-8-sig")))
    if next(rows, None) != ["observation_date", *SERIES]:
        raise ValueError("unexpected_h41_series")
    history = []
    previous = None
    for row in rows:
        if len(row) != len(SERIES) + 1 or not re.fullmatch(r"\d{4}-\d\d-\d\d", row[0]):
            raise ValueError("invalid_h41_row")
        stamp = date.fromisoformat(row[0])
        if stamp > through:
            continue
        if stamp.weekday() != 2 or previous and stamp <= previous:
            raise ValueError("invalid_h41_week")
        if previous and stamp - previous != timedelta(days=7):
            history.clear()
        previous = stamp
        if any(cell in ("", ".") for cell in row[1:]):
            history.clear()
            continue
        if not all(re.fullmatch(r"[0-9]{1,9}(?:\.0+)?", cell) for cell in row[1:]):
            raise ValueError("invalid_h41_number")
        values = {name: int(cell.partition(".")[0]) for (name, _), cell in zip(SERIES.values(), row[1:])}
        history.append(ReserveWeek(asOf=stamp, **values))
    if len(history) < 5:
        raise ValueError("short_h41_history")
    return history[-53:]


def reserve_rows(rows: list[ReserveWeek]) -> list[dict]:
    return _rows({i: rows[-i - 1] for i in (0, *HORIZONS) if i < len(rows)})


def _rows(weeks: dict[int, ReserveWeek]) -> list[dict]:
    """Emit raw levels and signed changes. The remainder is not a separate source."""
    last = weeks[0]
    result = []

    def add(week: ReserveWeek, interval=0):
        basis = "H.4.1 · 周三余额 · 未季调"
        if interval:
            basis = f"H.4.1 · {interval} 周变化 · 周三余额 · 未季调"
        for symbol, (name, label) in SERIES.items():
            value = getattr(week, name)
            result.append(dict(
                label=label + ("变化" if interval else ""), unit="百万美元",
                value=getattr(last, name) - value if interval else value, date=last.asOf if interval else week.asOf,
                start=week.asOf if interval else None, basis=basis, source="fred:" + symbol,
                url=f"https://fred.stlouisfed.org/series/{symbol}",
            ))
        if interval:
            result.append(dict(
                label="其余负债及资本变化", unit="百万美元", value=last.remainder - week.remainder,
                date=last.asOf, start=week.asOf, basis=basis + " · 按余额差额计算", source="h41_residual", url=None,
            ))

    add(last)
    for interval in HORIZONS:
        if interval in weeks:
            earlier = weeks[interval]
            add(earlier)
            add(earlier, interval)
    return result


def valid_reserves(facts) -> bool:
    if len(facts) not in (27, 38):
        return False
    try:
        weeks = {}
        for offset, interval in ((0, 0), (5, 1), (16, 4), (27, 13)):
            if offset >= len(facts):
                break
            values = {name: f.value for (name, _), f in zip(SERIES.values(), facts[offset:])}
            day = facts[0].date - timedelta(weeks=interval)
            weeks[interval] = ReserveWeek(asOf=day, **values)
        # Rebuild every row, including the identity, from the dated endpoints.
        expected = _rows(weeks)
        return all(f.model_dump(exclude={"filed"}) == row and f.filed is None
                   for f, row in zip(facts, expected, strict=True))
    except (ValueError, OverflowError):
        return False
