"""NVIDIA Newsroom. Pair GAAP quarter columns with the non-GAAP cash reconciliation."""

from calendar import monthrange
from dataclasses import dataclass
from datetime import date, timedelta
import re

from .research_share_rows import ShareRow, read_shares
from .research_statement_tables import MONTHS, StatementTables, dollars


_NAMES = ("First", "Second", "Third", "Fourth")
_INCOME = "CONDENSED CONSOLIDATED STATEMENTS OF INCOME"
_CASH = "CONDENSED CONSOLIDATED STATEMENTS OF CASH FLOWS"
_BRIDGE = "RECONCILIATION OF GAAP TO NON-GAAP FINANCIAL MEASURES"
_PURCHASES = "Purchases related to property and equipment and intangible assets"
_PRINCIPAL = "Principal payments on property and equipment and intangible assets"
_OPERATING = "Net cash provided by operating activities"
_DATE = r"([A-Z][a-z]+) (\d{1,2}), (\d{4})"
PURCHASES = "购置固定资产和无形资产支出"
PRINCIPAL = "固定资产和无形资产本金偿付"
FREE = "公司披露自由现金流"
GAAP = "英伟达公告 · 单季 · 未审计"
NON_GAAP = "英伟达公告 · 单季 · 非 GAAP · 扣除购置与本金偿付"


@dataclass(frozen=True)
class NvidiaQuarter:
    nominal_end: date

    @property
    def number(self):
        return {1: 4, 4: 1, 7: 2, 10: 3}[self.nominal_end.month]

    @property
    def title(self):
        quarter = _NAMES[self.number - 1]
        fiscal_year = self.nominal_end.year + (self.number != 4)
        return f"NVIDIA Announces Financial Results for {quarter} Quarter{' and' if self.number == 4 else ''} Fiscal {fiscal_year}"

    @property
    def url(self):
        return "https://nvidianews.nvidia.com/news/" + self.title.lower().replace(" ", "-") + "/"


def latest_nvidia_quarter(cutoff: date) -> NvidiaQuarter:
    # The month only selects a candidate release. Use the reported Sunday, never this estimate, for facts.
    for year in (cutoff.year, cutoff.year - 1):
        for month in (10, 7, 4, 1):
            end = date(year, month, monthrange(year, month)[1])
            if end <= cutoff:
                return NvidiaQuarter(end)
    raise ValueError("invalid_period")


def _date(month: str, day: str, year: str) -> date:
    return date(int(year), MONTHS.index(month) + 1, int(day))


def _values(table, label, bridge=False):
    rows, dates = table
    matches = [row[1:] for row in rows if row[0] == label]
    if len(matches) != 1:
        raise ValueError("missing_or_ambiguous_nvidia_row")
    cells = []
    for item in matches[0]:
        if item == "$":
            continue
        if item == ")" and cells and cells[-1].startswith("("):
            cells[-1] += item
        else:
            cells.append(item)
    if len(cells) != len(dates):
        raise ValueError("unexpected_nvidia_columns")
    return dollars(cells[0]), dollars(cells[2 if bridge else 1])


def parse_nvidia(body: bytes, quarter: NvidiaQuarter, cutoff: date, *,
                 shares: list[ShareRow] | None = None) -> tuple[date, list[tuple[date, dict, int]]]:
    parser = StatementTables()
    parser.feed(body.decode("utf-8-sig"))
    parser.close()
    text = " ".join(" ".join(parser.text).split())
    release = re.search(
        re.escape(quarter.title) + r" .{0,460}?" + _DATE
        + r" .{0,460}?NVIDIA \(NASDAQ: NVDA\) today reported (?:record )?revenue for the "
        + _NAMES[quarter.number - 1].lower() + " quarter ended " + _DATE, text,
    )
    if not release:
        raise ValueError("unexpected_nvidia_release")
    published, actual = _date(*release.groups()[:3]), _date(*release.groups()[3:])
    if abs(actual - quarter.nominal_end) > timedelta(days=10) or not actual < published <= cutoff:
        raise ValueError("unavailable_nvidia_release")

    tables = {}
    heading = ["Three Months Ended"]
    if quarter.number > 1:
        heading.append(("Six", "Nine", "Twelve")[quarter.number - 2] + " Months Ended")
    for _, matrix, _ in parser.tables:
        rows = [list(filter(None, row)) for row in matrix if any(row)]
        if len(rows) < 7 or rows[0] != ["NVIDIA CORPORATION"] or len(rows[1]) != 1:
            continue
        name = rows[1][0]
        if name not in (_INCOME, _CASH, _BRIDGE):
            continue
        units = (["(In millions)"] if name == _CASH else
                 ["(In millions, except per share data)", "($ in millions, except per share data)"])
        if (name in tables or len(rows[2]) != 1 or rows[2][0] not in units or rows[3] != ["(Unaudited)"]
                or rows[4] != heading or len(rows[5]) != len(rows[6])):
            raise ValueError("invalid_nvidia_header")
        dates = []
        for part, year in zip(rows[5], rows[6]):
            stamp = re.fullmatch(_DATE, part + " " + year)
            if not stamp:
                raise ValueError("invalid_nvidia_dates")
            dates.append(_date(*stamp.groups()))
        tables[name] = rows[7:], dates

    if len(tables) != 3:
        raise ValueError("incomplete_nvidia_release")
    income, cash, bridge = tables[_INCOME], tables[_CASH], tables[_BRIDGE]
    dates = income[1]
    if (len(dates) != (2 if quarter.number == 1 else 4) or dates[0] != actual
            or (actual - dates[1]).days not in (364, 371) or dates != dates[:2] * len(heading)
            or cash[1] != dates or len(bridge[1]) != len(dates) + 1
            or bridge[1][:1] + bridge[1][2:] != dates or (actual - bridge[1][1]).days not in (91, 98)):
        raise ValueError("mismatched_nvidia_quarters")

    if shares is not None:
        shares.extend(read_shares("nvidia_ir", income[0], len(dates)))
    amounts = {label: _values(income, row) for row, label in (
        ("Revenue", "营业收入"), ("Gross profit", "毛利润"), ("Operating income", "营业利润"), ("Net income", "净利润")
    )}
    if _values(cash, "Net income") != amounts["净利润"]:
        raise ValueError("mismatched_nvidia_net_income")
    for row, label in (("GAAP gross profit", "毛利润"), ("GAAP operating income", "营业利润"), ("GAAP net income", "净利润")):
        if _values(bridge, row, True) != amounts[label]:
            raise ValueError("mismatched_nvidia_profit")
    for row, label in ((_OPERATING, "经营现金流"), (_PURCHASES, PURCHASES), (_PRINCIPAL, PRINCIPAL)):
        values = _values(cash, row)
        if values != _values(bridge, "GAAP " + row.lower() if row == _OPERATING else row, True):
            raise ValueError("mismatched_nvidia_cash")
        amounts[label] = values if row == _OPERATING else tuple(-n for n in values)
    free = _values(bridge, "Free cash flow", True)
    periods = []
    for i, end in enumerate(dates[:2]):
        values = {label: nums[i] for label, nums in amounts.items()}
        if (values["营业收入"] <= 0 or min(values[PURCHASES], values[PRINCIPAL]) < 0
                or values["经营现金流"] - values[PURCHASES] - values[PRINCIPAL] != free[i]):
            raise ValueError("unreconciled_nvidia_cash")
        periods.append((end, values, free[i]))
    return published, periods
