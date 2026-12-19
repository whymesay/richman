"""Federal Reserve Z.1 table S124.3.t. Only quarterly, seasonally adjusted annual rates."""

from calendar import monthrange
from datetime import date
from decimal import Decimal
from itertools import pairwise
import re

from pydantic import BaseModel, FiniteFloat

from .research_statement_tables import MONTHS, StatementTables


URL = "https://www.federalreserve.gov/releases/z1/current/html/S124_3_t.htm"
SUBJECT = "美国 ETF 净发行与资产流向"
SOURCE = "fed_z1_etf"
UNIT = "十亿美元"
BASIS = "美联储 Z.1 表 S124.3.t · 季调年率"
_UNITS = "Billions of dollars; quarterly figures are seasonally adjusted annual rates"
# Lines 1 and 9 are the same series. Lines 10+ are a separate memo classification.
_LINES = (
    ("FA564090005", "Net acquisition of financial assets", "total", ""),
    ("FA564022005", "Debt securities", "bonds", "债务证券净取得"),
    ("FA563061103", "Treasury securities", "treasuries", "其中美国国债净取得"),
    ("FA563062003", "Municipal securities", "municipals", "其中市政债净取得"),
    ("FA563063003", "Corporate and foreign bonds", "corporates", "其中公司债和外国债净取得"),
    ("FA563064100", "Corporate equities", "equities", "公司股票净取得"),
    ("FA563034003", "Money market funds", "moneyFunds", "货币市场基金净取得"),
    ("FA563093003", "Miscellaneous assets", "other", "其他资产净取得"),
    ("FA564090005", "Net share issues", "issued", "ETF 份额净发行"),
)
FIELDS = {key: label for _, _, key, label in (_LINES[-1], *_LINES[1:-1])}


class EtfQuarter(BaseModel):
    end: date
    issued: FiniteFloat
    bonds: FiniteFloat
    treasuries: FiniteFloat
    municipals: FiniteFloat
    corporates: FiniteFloat
    equities: FiniteFloat
    moneyFunds: FiniteFloat
    other: FiniteFloat


def _quarter(day: date) -> int:
    return day.year * 4 + (day.month - 1) // 3


def _start(day: date) -> date:
    return day.replace(month=day.month - 2, day=1)


def _valid(row: EtfQuarter) -> bool:
    # Rounding to 0.1 billion allows 0.05 per reported number, including the total.
    values = {k: Decimal(str(getattr(row, k))) for k in FIELDS}
    if any(abs(v) > 1_000_000 or v * 10 != int(v * 10) for v in values.values()):
        return False
    return (row.end.month % 3 == 0 and row.end.day == monthrange(row.end.year, row.end.month)[1]
            and abs(values["issued"] - sum(values[k] for k in ("bonds", "equities", "moneyFunds", "other"))) <= Decimal("0.25")
            and abs(values["bonds"] - sum(values[k] for k in ("treasuries", "municipals", "corporates"))) <= Decimal("0.20"))


def parse_etf(body: bytes, cutoff: date) -> tuple[date, list[EtfQuarter]]:
    parser = StatementTables()
    parser.feed(body.decode("utf-8"))
    parser.close()
    text = " ".join(" ".join(parser.text).split())
    stamps = re.findall(r"Last Update: ([A-Z][a-z]+) (\d{1,2}), (\d{4})", text)
    tables = [(idx, rows) for idx, rows, _ in parser.tables if rows and rows[0][:3] == ["Line", "Description", "Series"]]
    if len(stamps) != 1 or len(tables) != 1:
        raise ValueError("invalid_etf_table")
    idx, rows = tables[0]
    title = " ".join(" ".join(parser.text[max(0, idx - 14):idx]).split())
    if "S124.3.t Exchange-traded funds" not in title or not title.endswith(_UNITS):
        raise ValueError("invalid_etf_units")
    month, day, year = stamps[0]
    updated = date(int(year), MONTHS.index(month) + 1, int(day))
    if updated > cutoff:
        raise ValueError("future_etf_release")
    header = rows[0]
    periods = []
    for column, label in enumerate(header[3:], 3):
        if not periods and re.fullmatch(r"\d{4}", label):
            continue
        m = re.fullmatch(r"(\d{4}):Q([1-4])", label)
        if not m:
            raise ValueError("invalid_etf_column")
        y, mon = int(m[1]), 3 * int(m[2])
        periods.append((column, date(y, mon, monthrange(y, mon)[1])))
    if (not 5 <= len(periods) <= 12 or periods[-1][1] >= updated
            or any(_quarter(b[1]) - _quarter(a[1]) != 1 for a, b in pairwise(periods))):
        raise ValueError("invalid_etf_dates")
    values = {end: {} for _, end in periods}
    for i, (code, label, key, _) in enumerate(_LINES, 1):
        matches = [row for row in rows if row and row[0] == f"Line {i}"]
        if len(matches) != 1 or len(matches[0]) != len(header):
            raise ValueError("invalid_etf_row")
        row = matches[0]
        if row[1].removesuffix("(1)") != label or row[2] != code:
            raise ValueError("invalid_etf_series")
        for column, end in periods:
            if not re.fullmatch(r"-?\d{1,7}\.\d", row[column]):
                raise ValueError("invalid_etf_value")
            values[end][key] = float(row[column])
    history = []
    for end, amounts in values.items():
        if amounts.pop("total") != amounts["issued"]:
            raise ValueError("unbalanced_etf_issuance")
        row = EtfQuarter(end=end, **amounts)
        if not _valid(row):
            raise ValueError("unbalanced_etf_assets")
        history.append(row)
    return updated, history


def etf_rows(updated: date, history: list[EtfQuarter]) -> list[dict]:
    return [dict(label=label, value=getattr(row, key), date=row.end, start=_start(row.end),
                 filed=updated, source=SOURCE, url=URL, unit=UNIT, basis=BASIS)
            for row in (history[-1], history[-2], history[-5]) for key, label in FIELDS.items()]


def valid_etf(facts) -> bool:
    if len(facts) != 3 * len(FIELDS) or not facts[0].filed:
        return False
    dates = sorted({f.date for f in facts}, reverse=True)
    if len(dates) != 3 or [_quarter(dates[0]) - _quarter(d) for d in dates] != [0, 1, 4]:
        return False
    for index, end in enumerate(dates):
        block = facts[index * len(FIELDS):(index + 1) * len(FIELDS)]
        row = EtfQuarter(end=end, **{key: fact.value for key, fact in zip(FIELDS, block)})
        if not _valid(row):
            return False
        for label, f in zip(FIELDS.values(), block):
            if (f.source != SOURCE or f.label != label or f.unit != UNIT or f.url != URL or f.basis != BASIS
                    or f.filed != facts[0].filed or f.date != end or f.start != _start(end) or f.filed <= end):
                return False
    return True


class DebtMix(BaseModel):
    previous: date
    current: date
    filed: date
    debtChange: float
    treasuryChange: float
    exTreasuryChange: float
    municipalChange: float
    corporateForeignChange: float
    reversal: bool


def debt_mix(facts):
    """Remove Treasury transactions from debt. Keep annual rates throughout."""
    if not valid_etf(facts):
        return None
    # One integer tick = $100 million. Compare residual with the independent
    # sum of two published components before using it as a trigger.
    n = len(FIELDS)
    current, prior = [{k: round(r.value * 10) for k, r in zip(FIELDS, facts[i:i+n])} for i in (0, n)]
    delta = {k: current[k] - prior[k] for k in FIELDS}
    debt = delta["bonds"]
    other = debt - delta["treasuries"]
    detail = delta["corporates"] + delta["municipals"]
    # Avoid marginal sign changes, including those explained by rounding.
    reversal = (debt * other < 0 and other * detail > 0 and min(abs(debt), abs(other), abs(detail)) > 2
                and 20 * abs(debt) >= abs(prior["bonds"])
                and 20 * abs(other) >= abs(prior["bonds"] - prior["treasuries"]))
    return DebtMix(previous=facts[n].date, current=facts[0].date, filed=facts[0].filed,
                   debtChange=debt / 10, treasuryChange=delta["treasuries"] / 10,
                   exTreasuryChange=other / 10, municipalChange=delta["municipals"] / 10,
                   corporateForeignChange=delta["corporates"] / 10, reversal=reversal)
