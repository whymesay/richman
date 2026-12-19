"""US Treasury SLT Table 1. Keep monthly net sales separate from stock and valuation changes."""

from collections.abc import Iterator
import csv
from datetime import date, timedelta
from io import StringIO
import re

from pydantic import BaseModel, Field

from .research_sources import _iso_date


TIC_URL = "https://ticdata.treasury.gov/resource-center/data-chart-center/tic/Documents/slt_table1.txt"
CATEGORIES = {
    "total": "美国长期证券合计",
    "treas": "美国中长期国债",
    "agcy": "美国机构债",
    "corp": "美国公司及其他债券",
    "eqty": "美国股票",
}
# Selected geographic rows and a separate official-sector memorandum row.
# They overlap and are deliberately never summed to reproduce the global total.
SEGMENTS = {
    "99990": ("Of Which: Foreign Official", "境外官方机构"),
    "41408": ("China, Mainland", "中国大陆"),
    "42005": ("Hong Kong", "中国香港"),
    "46302": ("Taiwan", "中国台湾"),
    "42609": ("Japan", "日本"),
    "43001": ("Korea, South", "韩国"),
    "46019": ("Singapore", "新加坡"),
    "13005": ("United Kingdom", "英国"),
    "29998": ("Canada", "加拿大"),
    "11703": ("Luxembourg", "卢森堡"),
    "36137": ("Cayman Islands", "开曼群岛"),
}


class SecurityFlow(BaseModel):
    name: str
    holdings: int
    netPurchases: int
    valuationChange: int


class TicSegment(BaseModel):
    code: str
    name: str
    categories: list[SecurityFlow]


class TicMonth(BaseModel):
    month: date
    categories: list[SecurityFlow]
    segments: list[TicSegment] = Field(default_factory=list)


def _counts(row: dict[str, str]) -> Iterator[SecurityFlow]:
    for code, name in CATEGORIES.items():
        cells = [row[f"for_lt_{code}_{measure}"] for measure in ("pos", "net", "valchg")]
        if not all(isinstance(cell, str) and re.fullmatch(r"-?[0-9]{1,12}", cell) for cell in cells):
            raise ValueError("invalid_tic_observation")
        stock, net, change = map(int, cells)
        if stock < 0:
            raise ValueError("negative_holdings")
        yield SecurityFlow(name=name, holdings=stock, netPurchases=net, valuationChange=change)


def _reconciled(row: dict[str, str]) -> list[SecurityFlow]:
    amounts = list(_counts(row))
    if not _balanced(amounts):
        raise ValueError("inconsistent_tic_total")
    return amounts


def _balanced(amounts: list[SecurityFlow]) -> bool:
    if [row.name for row in amounts] != list(CATEGORIES.values()) or any(row.holdings < 0 for row in amounts):
        return False
    for field in ("netPurchases", "holdings", "valuationChange"):
        # Components and totals are rounded to whole millions.
        if abs(getattr(amounts[0], field) - sum(getattr(item, field) for item in amounts[1:])) > 2:
            return False
    return True


def valid_history(history: list[TicMonth], cutoff: date) -> bool:
    if not history or len(history) > 12 or history[0].month >= cutoff.replace(day=1):
        return False
    for i, row in enumerate(history):
        if (row.month.day != 1 or row.month < date(2023, 2, 1) or not _balanced(row.categories)
                or i and (history[i - 1].month - timedelta(days=1)).replace(day=1) != row.month):
            return False
        if len({s.code for s in row.segments}) != len(row.segments):
            return False
        if any(s.code not in SEGMENTS or SEGMENTS[s.code][1] != s.name or not _balanced(s.categories)
               for s in row.segments):
            return False
    return True


def parse_tic(body: bytes, today: date) -> list[TicMonth]:
    lines = StringIO(body.decode("utf-8-sig"))
    preamble = []
    for _ in range(20):
        pos = lines.tell()
        line = lines.readline()
        if line.startswith("country\tcountry_code\tdate\t"):
            lines.seek(pos)
            break
        preamble.append(line.strip())
    if ("Table 1: U.S. Long-Term Securities Held by Foreign Residents" not in preamble
            or "Millions of dollars" not in preamble
            or "A positive number for net U.S. sales to foreigners denotes an increase in a foreign position" not in preamble):
        raise ValueError("unexpected_tic_basis")
    rows = csv.DictReader(lines, delimiter="\t")
    required = {f"for_lt_{code}_{measure}" for code in CATEGORIES for measure in ("pos", "net", "valchg")}
    headers = rows.fieldnames or []
    if not required <= set(headers) or len(set(headers)) != len(headers):
        raise ValueError("unexpected_tic_columns")
    totals = {}
    breakdown = {}
    for row in rows:
        code = row["country_code"]
        if code not in SEGMENTS and code != "99996":
            continue
        month = _iso_date((row["date"] or "") + "-01")
        if not month:
            raise ValueError("unexpected_tic_month")
        # Do not bridge the Treasury's February 2023 reporting break.
        if month < date(2023, 2, 1) or month >= today.replace(day=1):
            continue
        if code == "99996":
            if month in totals or row["country"] != "Grand Total":
                raise ValueError("unexpected_tic_month")
            totals[month] = row
        elif row["country"] == SEGMENTS[code][0]:
            if (month, code) in breakdown:
                raise ValueError("duplicate_tic_segment")
            breakdown[month, code] = row
    if not totals:
        raise ValueError("missing_tic_total")
    result = []
    for month in sorted(totals, reverse=True)[:12]:
        if result and (result[-1].month - timedelta(days=1)).replace(day=1) != month:
            break
        segments = []
        for code, (_, label) in SEGMENTS.items():
            if row := breakdown.get((month, code)):
                try:
                    amounts = _reconciled(row)
                except ValueError:
                    # Suppressed or incomplete rows cannot be interpreted as zero.
                    continue
                segments.append(TicSegment(code=code, name=label, categories=amounts))
        result.append(TicMonth(month=month, categories=_reconciled(totals[month]), segments=segments))
    return result
