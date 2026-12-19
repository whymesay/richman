"""Fixed-origin Microsoft IR statements. Keep GAAP tables separate from adjusted figures."""

from dataclasses import dataclass
from datetime import date, timedelta
import re

from .research_share_rows import ShareRow, read_shares
from .research_statement_tables import MONTHS, StatementTables, dollars


INCOME = {
    "Total revenue": "营业收入",
    "Gross margin": "毛利润",
    "Operating income": "营业利润",
    "Net income": "净利润",
}
CASH = {
    "Net income": "净利润",
    "Net cash from operations": "经营现金流",
    "Additions to property and equipment": "购置固定资产支出",
}


@dataclass(frozen=True)
class Quarter:
    end: date

    @property
    def url(self):
        year = self.end.year + (self.end.month > 6)
        quarter = {9: 1, 12: 2, 3: 3, 6: 4}[self.end.month]
        return f"https://www.microsoft.com/en-us/investor/earnings/fy-{year}-q{quarter}/press-release-webcast"

    @property
    def title(self):
        return f"{MONTHS[self.end.month - 1]} {self.end.day},"

    @property
    def start(self):
        return self.end.replace(day=1, month=self.end.month - 2)


def latest_quarter(cutoff: date) -> Quarter:
    start = cutoff.replace(month=((cutoff.month - 1) // 3) * 3 + 1, day=1)
    return Quarter(start - timedelta(days=1))


def parse_statements(body: bytes, quarter: Quarter, cutoff: date, *,
                     shares: list[ShareRow] | None = None) -> tuple[date, list[dict[str, int]]]:
    doc = StatementTables()
    doc.feed(body.decode("utf-8-sig"))
    doc.close()
    text = " ".join(" ".join(doc.text).split())
    release = re.search(
        r"REDMOND, Wash\. [—–-] ([A-Za-z]+) ([0-9]{1,2}), ([0-9]{4}) [—–-] Microsoft Corp\. "
        r"today announced the following results for the quarter ended " + quarter.title + f" {quarter.end.year},", text,
    )
    if not release:
        raise ValueError("unexpected_release")
    month, day, year = release.groups()
    published = date(int(year), MONTHS.index(month) + 1, int(day))
    if not quarter.end < published <= cutoff:
        raise ValueError("unavailable_release")
    periods = [{}, {}]
    found = set()
    for offset, rows, first_row in doc.tables:
        rows = [row for row in rows if any(row)]
        if len(rows) < 3:
            continue
        # Archived releases sometimes put the title and units inside the
        # table. Strip just that prefix, never an arbitrary set of rows.
        prefix = ""
        if [v for v in rows[0] if v] == ["MICROSOFT CORPORATION"]:
            rows = rows[1:]
        if len(rows) >= 5 and rows[0][0] in ("INCOME STATEMENTS", "CASH FLOWS STATEMENTS"):
            prefix = " ".join(v for row in rows[:2] for v in row if v)
            rows = rows[2:]
        header = [v for v in rows[0] if v]
        if header[0] != f"Three Months Ended {quarter.title}":
            continue
        indices = [i for i, value in enumerate(rows[1]) if value]
        years = [rows[1][i] for i in indices]
        if indices == [0, 1] and len(rows[1]) == 2 and len(header) == 1:
            # In a single-quarter release the year header omits its stub cell.
            indices = [1, 2]
        pair = [str(quarter.end.year), str(quarter.end.year - 1)]
        if years not in (pair, pair * 2) or indices not in ([1, 2], [1, 2, 3, 4], [1, 3], [1, 3, 5, 7]):
            continue
        labels = {r[0] for r in rows}
        if INCOME.keys() <= labels:
            fields, name = INCOME, "INCOME STATEMENTS"
        elif CASH.keys() <= labels:
            fields, name = CASH, "CASH FLOWS STATEMENTS"
        else:
            continue
        context = prefix or " ".join(" ".join(doc.text[max(0, offset-60):first_row[0]]).split())
        if name in found or not re.search(name + r" \(In millions(?:, except per share amounts)?\) \(Unaudited\)", context):
            raise ValueError("ambiguous_statement")
        found.add(name)
        if (shares is not None and fields is INCOME
                and "INCOME STATEMENTS (In millions, except per share amounts) (Unaudited)" in context):
            shares.extend(read_shares("microsoft_ir", rows, len(years)))
        for label, metric in fields.items():
            matched = [row for row in rows if row[0] == label]
            if len(matched) != 1 or [i for i, value in enumerate(matched[0]) if value] != [0, *indices]:
                raise ValueError("ambiguous_row")
            for index, values in enumerate(periods):
                amount = dollars(matched[0][indices[index]])
                if label == "Additions to property and equipment":
                    if amount > 0:
                        raise ValueError("unexpected_capex_sign")
                    amount = -amount
                if metric in values and values[metric] != amount:
                    raise ValueError("inconsistent_income")
                values[metric] = amount
    if len(found) != 2:
        raise ValueError("incomplete_release")
    return published, periods
