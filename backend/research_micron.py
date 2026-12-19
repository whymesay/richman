"""Micron issuer releases on GlobeNewswire. No dynamic host or article text in evidence."""

from calendar import monthrange
from datetime import date
from html.parser import HTMLParser
import re
from typing import Annotated

from pydantic import BaseModel, Field, model_validator

from .research_share_rows import ShareRow, read_shares
from .research_statement_tables import MONTHS, StatementTables, dollars


_HOST = "https://rss.globenewswire.com"
DIRECTORY = _HOST + "/en/search/organization/Micron%2520Technologyδ%2520Inc§"
_RELEASE = re.compile(
    r"/news-release/([0-9]{4})/([0-9]{2})/([0-9]{2})/[0-9]{5,12}/14450/en/"
    r"micron-technology-inc-reports-(?:record-)?results-for-the-(first|second|third|fourth)-quarter-"
    r"(?:and-full-year-)?of-fiscal-([0-9]{4})\.html", re.IGNORECASE | re.ASCII,
)
_ANNUAL = re.compile(
    r"/news-release/([0-9]{4})/([0-9]{2})/([0-9]{2})/[0-9]{5,12}/14450/en/"
    r"micron-technology-inc-reports-(?:record-)?fiscal-(fourth)-quarter-and-full-year-([0-9]{4})-results\.html",
    re.IGNORECASE | re.ASCII,
)

# The current directory can rotate out the preceding quarter. Only pinned
# issuer releases can be requested separately. Never use a caller-supplied URL.
ARCHIVE = {
    date(2026, 2, 28): _HOST + "/news-release/2026/03/18/3258579/14450/en/"
        "micron-technology-inc-reports-results-for-the-second-quarter-of-fiscal-2026.html",
    date(2026, 5, 31): _HOST + "/news-release/2026/06/24/3317151/14450/en/"
        "micron-technology-inc-reports-record-results-for-the-third-quarter-of-fiscal-2026.html",
    date(2026, 8, 31): "https://www.globenewswire.com/news-release/2026/09/30/3372366/14450/en/"
        "micron-technology-inc-reports-record-fiscal-fourth-quarter-and-full-year-2026-results.html",
    date(2026, 11, 30): _HOST + "/news-release/2026/12/17/3424043/14450/en/"
        "micron-technology-inc-reports-record-results-for-the-first-quarter-of-fiscal-2027.html",
}


def _match(path: str):
    return _RELEASE.fullmatch(path) or _ANNUAL.fullmatch(path)


def release_period(url: str) -> tuple[date, date, int]:
    if url.startswith(_HOST + "/"):
        path = url.removeprefix(_HOST)
    elif url in ARCHIVE.values():
        path = url.removeprefix("https://www.globenewswire.com")
    else:
        raise ValueError("micron_origin")
    match = _match(path)
    if not match:
        raise ValueError("micron_origin")
    published = date(*map(int, match.groups()[:3]))
    quarter = ("first", "second", "third", "fourth").index(match.group(4).lower())
    year = int(match.group(5)) - (quarter == 0)
    month = (11, 2, 5, 8)[quarter]
    nominal = date(year, month, monthrange(year, month)[1])
    return published, nominal, quarter


class _Directory(HTMLParser):
    def __init__(self):
        super().__init__()
        self.releases = {}

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        path = dict(attrs).get("href") or ""
        match = _match(path)
        if match:
            day = date(*map(int, match.groups()[:3]))
            self.releases.setdefault(day, set()).add(_HOST + path)


def latest_release(body: bytes, cutoff: date) -> str:
    parser = _Directory()
    parser.feed(body.decode("utf-8-sig"))
    parser.close()
    days = [d for d in parser.releases if d <= cutoff]
    if not days or len(parser.releases[max(days)]) != 1:
        raise ValueError("micron_release_unavailable")
    return next(iter(parser.releases[max(days)]))


def _date(value: str):
    match = re.fullmatch(r"([A-Za-z]+) ([0-9]{1,2}), *([0-9]{4})", value)
    if not match:
        raise ValueError("micron_period")
    name, day, year = match.groups()
    return date(int(year), MONTHS.index(name) + 1, int(day))


def _amounts(rows, title, count):
    matches = [row[1:] for row in rows if row[0] == title]
    if len(matches) != 1:
        raise ValueError("micron_missing_metric")
    cells = []
    for cell in matches[0]:
        if cell == "$":
            continue
        if cell == ")" and cells and cells[-1].startswith("("):
            cells[-1] += ")"
        else:
            cells.append(cell)
    if len(cells) != count:
        raise ValueError("micron_columns")
    return [dollars(cell) for cell in cells]


Dollars = Annotated[int, Field(strict=True, ge=-10**15, le=10**15, multiple_of=10**6)]


class CashColumn(BaseModel):
    end: date
    income: Dollars
    depreciation: Dollars
    compensation: Dollars
    equity: Dollars
    receivables: Dollars
    inventories: Dollars
    payables: Dollars
    current: Dollars
    noncurrent: Dollars
    other: Dollars
    operatingCash: Dollars

    @model_validator(mode="after")
    def reconcile(self):
        adjustments = sum(getattr(self, name) or 0 for name in _ADJUSTMENTS)
        if self.income + adjustments != self.operatingCash:
            raise ValueError("micron_cash_adjustments")
        return self


class HalfCash(CashColumn):
    # Some half-year releases have no separate equity investment adjustment.
    equity: Dollars | None = None


_ADJUSTMENTS = {
    "depreciation": "Depreciation expense and amortization of intangible assets",
    "compensation": "Stock-based compensation",
    "equity": "(Gain) loss on equity investments, net",
    "receivables": "Receivables",
    "inventories": "Inventories",
    "payables": "Accounts payable and accrued expenses",
    "current": "Other current liabilities",
    "noncurrent": "Other noncurrent liabilities",
    "other": "Other",
}


def _cash_columns(rows, ends, income, operating, *, half=False):
    adjustments = tuple(_ADJUSTMENTS.values())
    total = "Net cash provided by operating activities"
    expected = ["Cash flows from operating activities", "Net income",
                "Adjustments to reconcile net income to net cash provided by operating activities:",
                *adjustments[:3], "Change in operating assets and liabilities:", *adjustments[3:], total,
                "Cash flows from investing activities"]
    fields = dict(_ADJUSTMENTS)
    header = "six months ended" if half else "three months ended"
    if half and len(rows) > 7 and rows[7][0] == "Change in operating assets and liabilities:":
        expected.remove(fields.pop("equity"))
    stop = len(expected) + 2
    if (len(rows) < stop or len(rows[1]) != 3 or rows[1][0].lower() != header
            or [r[0] for r in rows[2:stop]] != expected):
        return ()
    values = {key: _amounts(rows[:stop-1], label, 2) for key, label in {
        "income": "Net income", **fields, "operatingCash": total}.items()}
    column_type = HalfCash if half else CashColumn
    columns = []
    for i, end in enumerate(ends):
        if (_date(rows[1][i + 1]) != end or values["income"][i] != income[i]
                or (operating[i] is not None and values["operatingCash"][i] != operating[i])):
            return ()
        columns.append(column_type(end=end, **{k: v[i] for k, v in values.items()}))
    return columns


class PriorQuarter(BaseModel):
    end: date
    sales: int = Field(gt=0, le=10**15, multiple_of=10**6)
    income: int = Field(ge=-10**15, le=10**15, multiple_of=10**6)
    operatingCash: int = Field(ge=-10**15, le=10**15, multiple_of=10**6)


def parse_micron(body: bytes, url: str, cutoff: date, *, shares: list[ShareRow] | None = None,
                 comparison: list[PriorQuarter] | None = None, bridge: list[CashColumn] | None = None,
                 half: list[HalfCash] | None = None):
    parser = StatementTables()
    parser.feed(body.decode("utf-8-sig"))
    parser.close()
    return parse_tables([table for _, table, _ in parser.tables], url, cutoff, shares=shares, comparison=comparison,
                        bridge=bridge, half=half)


def parse_tables(tables: list[list[list[str]]], url: str, cutoff: date, *, shares: list[ShareRow] | None = None,
                 comparison: list[PriorQuarter] | None = None, bridge: list[CashColumn] | None = None,
                 half: list[HalfCash] | None = None):
    published, nominal, quarter = release_period(url)
    if published > cutoff:
        raise ValueError("micron_future_release")
    income = cash = None
    statements = []
    for table in tables:
        rows = [[cell for cell in row if cell] for row in table if any(row)]
        if len(rows) < 5:
            continue
        title = rows[0][0]
        if title == "MICRON TECHNOLOGY, INC.CONSOLIDATED STATEMENTS OF CASH FLOWS(In millions)(Unaudited)":
            statements.append(rows)
        if title == "MICRON TECHNOLOGY, INC.CONSOLIDATED STATEMENTS OF OPERATIONS(In millions, except per share amounts)(Unaudited)":
            if income:
                raise ValueError("duplicate_income")
            income = rows
        if (title == "RECONCILIATION OF GAAP TO NON-GAAP MEASURES, Continued"
                and any(r[0] == "GAAP net cash provided by operating activities" for r in rows)):
            if cash:
                raise ValueError("duplicate_cash")
            cash = rows
    if (not income or not cash or income[1][:3] != cash[1][:3] or income[2][:3] != cash[2][:3]
            or len(income[2]) not in (3, 5) or len(cash[2]) not in (3, 5)):
        raise ValueError("micron_header")
    labels = ("1st Qtr.", "2nd Qtr.", "3rd Qtr.", "4th Qtr.")
    if income[1][:3] != [labels[quarter], labels[quarter-1], labels[quarter]]:
        raise ValueError("micron_quarter")
    for rows in (income, cash):
        if len(rows[2]) == 5 and (quarter == 0 or rows[2][3:] != rows[2][:3:2]
                or rows[1][3:] != [("", "Six Months Ended", "Nine Months Ended", "Year Ended")[quarter]]):
            raise ValueError("micron_cumulative")
    ends = [_date(v) for v in income[2][:3]]
    if (len(ends) != 3 or abs((ends[0] - nominal).days) > 10 or not 0 < (published - ends[0]).days <= 90
            or not 350 <= (ends[0] - ends[2]).days <= 380 or not 77 <= (ends[0] - ends[1]).days <= 105):
        raise ValueError("micron_interval")
    metrics = {}
    for field, key in (("Revenue", "营业收入"), ("Gross margin", "毛利润"),
                       ("Operating income", "营业利润"), ("Net income", "净利润")):
        metrics[key] = _amounts(income, field, len(income[2]))
    count = len(cash[2])
    metrics["经营现金流"] = _amounts(cash, "GAAP net cash provided by operating activities", count)
    metrics["购置固定资产支出"] = [-v for v in _amounts(cash, "Expenditures for property, plant, and equipment", count)]
    net = _amounts(cash, "Investments in capital expenditures, net", count)
    adjusted = _amounts(cash, "Adjusted free cash flow", count)
    for i in range(count):
        if (metrics["购置固定资产支出"][i] < 0 or metrics["经营现金流"][i] + net[i] != adjusted[i]):
            raise ValueError("micron_cash_mismatch")
    results = []
    for i in (0, 2):
        results.append((ends[i], {label: values[i] for label, values in metrics.items()}, adjusted[i]))
    if shares is not None:
        shares.extend(read_shares("micron_ir", income, len(income[2])))
    if comparison is not None and metrics["营业收入"][1] > 0:
        comparison.append(PriorQuarter(end=ends[1], sales=metrics["营业收入"][1], income=metrics["净利润"][1],
                                       operatingCash=metrics["经营现金流"][1]))
    if len(statements) == 1:
        try:
            profit, flow = metrics["净利润"], metrics["经营现金流"]
            if bridge is not None and quarter == 0:
                bridge.extend(_cash_columns(statements[0], ends[::2], profit[::2], flow[::2]))
            if half is not None and quarter == 1 and len(profit) == 5:
                # Older releases have no cumulative cash in the non-GAAP reconciliation.
                # The archived Q1 pair must separately match both dates before use.
                cash_totals = flow[3:] if count == 5 else [flow[0] + flow[1], None]
                if profit[3] == profit[0] + profit[1] and cash_totals[0] == flow[0] + flow[1]:
                    half.extend(_cash_columns(statements[0], ends[::2], profit[3:], cash_totals, half=True))
        except ValueError:
            pass  # Optional detail must not suppress the independently reconciled primary results.
    return published, results
