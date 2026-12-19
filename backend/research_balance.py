"""Two point-in-time balance sheets from the same verified issuer release."""

from datetime import date
from io import BytesIO
import re

from pydantic import BaseModel, Field, model_validator
from pypdf import PdfReader
from pypdf.errors import PyPdfError

from .research_statement_tables import MONTHS, StatementTables, dollars


class Balance(BaseModel):
    asOf: date
    includesSecurities: bool = False
    cash: int = Field(ge=0)
    receivables: int = Field(ge=0)
    inventories: int = Field(ge=0)
    currentAssets: int = Field(gt=0)
    currentLiabilities: int = Field(gt=0)
    assets: int = Field(gt=0, le=10**15)
    liabilities: int = Field(ge=0, le=10**15)
    equity: int

    @model_validator(mode="after")
    def reconcile(self):
        if (self.cash + self.receivables + self.inventories > self.currentAssets
                or self.currentAssets > self.assets or self.currentLiabilities > self.liabilities
                or self.assets != self.liabilities + self.equity):
            raise ValueError("unreconciled_balance")
        return self


Pair = tuple[Balance, Balance]
LAYOUTS = {
    "apple_ir": ("Cash and cash equivalents", "Accounts receivable, net", "Total shareholders’ equity",
                 "Total liabilities and shareholders’ equity"),
    "micron_ir": ("Cash and equivalents", "Receivables", "Total equity", "Total liabilities and equity"),
    "nvidia_ir": ("Cash and cash equivalents", "Accounts receivable, net", "Shareholders' equity",
                  "Total liabilities and shareholders' equity"),
    "microsoft_ir": ("Cash and cash equivalents", "Accounts receivable, net", "Total stockholders' equity",
                     "Total liabilities and stockholders' equity"),
}


def _stamp(text: str) -> date:
    match = re.fullmatch(r"([A-Za-z]+) ([0-9]{1,2}), *([0-9]{4})", text)
    if not match:
        raise ValueError("invalid_balance_date")
    month, day, year = match.groups()
    return date(int(year), MONTHS.index(month) + 1, int(day))


def _dates(names, years):
    if len(names) != 2 or len(years) != 2:
        raise ValueError("invalid_balance_headers")
    return [_stamp(name + " " + year) for name, year in zip(names, years)]


def _apple_rows(text: str):
    lines = [" ".join(s.split()) for s in text.splitlines() if s.strip()]
    if (len(lines) < 6 or lines[0] != "Apple Inc."
            or lines[1] != "CONDENSED CONSOLIDATED BALANCE SHEETS (Unaudited)"
            or not lines[2].startswith("(In millions,")):
        raise ValueError("invalid_apple_balance")
    dates = _dates(re.findall(r"[A-Za-z]+ [0-9]{1,2},", lines[3]), lines[4].split())
    rows = []
    totals = ("Total current assets", "Total assets", "Total current liabilities", "Total liabilities",
              *LAYOUTS["apple_ir"][2:])
    tracked = {"To " + " ".join(name[2:].replace(" ", "")): name for name in totals}
    for line in lines[5:]:
        match = re.fullmatch(r"(.+?) (?:\$ )?([0-9,]+) (?:\$ )?([0-9,]+)", line)
        if match:
            label, current, prior = match.groups()
            rows.append([tracked.get(label, label), current, prior])
    return dates, rows


def _html_rows(body: bytes, source: str):
    table = StatementTables()
    table.feed(body.decode("utf-8-sig"))
    table.close()
    candidates = []
    for offset, raw, first in table.tables:
        rows = [[s for s in row if s and s != "$"] for row in raw if any(row)]
        if not any(row and row[0] == "Total current assets" for row in rows):
            continue
        if source == "microsoft_ir":
            header = " ".join(" ".join(table.text[max(0, offset - 60):first[0]]).split())
            if rows[:2] == [["BALANCE SHEETS"], ["(In millions) (Unaudited)"]]:
                header = "BALANCE SHEETS (In millions) (Unaudited)"
                rows = rows[2:]
            if not rows or not header.endswith("BALANCE SHEETS (In millions) (Unaudited)"):
                continue
            dates = [_stamp(text) for text in rows[0]]
            for row in rows:
                if row and re.fullmatch(r"Accounts receivable, net of allowance for doubtful accounts of \$[0-9,]+ and \$[0-9,]+", row[0]):
                    row[0] = "Accounts receivable, net"
        elif source == "nvidia_ir":
            if rows[:4] != [["NVIDIA CORPORATION"], ["CONDENSED CONSOLIDATED BALANCE SHEETS"],
                            ["(In millions)"], ["(Unaudited)"]] or len(rows) < 7:
                continue
            dates = _dates(rows[4], rows[5])
        elif source == "micron_ir":
            if (rows[0] != ["MICRON TECHNOLOGY, INC.CONSOLIDATED BALANCE SHEETS(In millions)(Unaudited)"]
                    or rows[1][:1] != ["As of"]):
                continue
            dates = [_stamp(text) for text in rows[1][1:]]
        else:
            raise ValueError("unsupported_issuer")
        candidates.append((dates, rows))
    if len(candidates) != 1:
        raise ValueError("ambiguous_balance")
    return candidates[0]


def valid_periods(current: date, prior: date) -> bool:
    delta = (current - prior).days
    return any(abs(delta - expected) <= 10 for expected in (91, 182, 273, 365))


def parse_balance(body: bytes, source: str, current: date) -> Pair:
    if source == "apple_ir":
        pdf = PdfReader(BytesIO(body))
        if pdf.is_encrypted or len(pdf.pages) != 3:
            raise ValueError("invalid_balance_pdf")
        dates, rows = _apple_rows(pdf.pages[1].extract_text(extraction_mode="layout"))
    else:
        dates, rows = _html_rows(body, source)
    # Some Micron releases show current, prior quarter and fiscal year-end together.
    # Validate all columns, then retain the adjacent quarter in the public pair.
    three = (source == "micron_ir" and len(dates) == 3 and dates[0] == current
             and valid_periods(dates[0], dates[2]) and 77 <= (dates[0] - dates[1]).days <= 105
             and dates[1] > dates[2] and valid_periods(dates[1], dates[2]))
    if not three and (len(dates) != 2 or dates[0] != current or not valid_periods(*dates)):
        raise ValueError("mismatched_balance_dates")
    cash, receivables, equity, total = LAYOUTS[source]
    combined = "Cash, cash equivalents and marketable securities"
    includes_securities = source == "nvidia_ir" and any(row and row[0] == combined for row in rows)
    if includes_securities:
        if any(row and row[0] == cash for row in rows):
            raise ValueError("ambiguous_cash")
        cash = combined
    labels = {
        "cash": cash, "receivables": receivables, "inventories": "Inventories",
        "currentAssets": "Total current assets", "currentLiabilities": "Total current liabilities",
        "assets": "Total assets", "liabilities": "Total liabilities", "equity": equity,
        "total": total,
    }
    records = [{"includesSecurities": includes_securities} for _ in dates]
    for field, label in labels.items():
        matching = [row[1:] for row in rows if row and row[0] == label]
        if len(matching) != 1 or len(matching[0]) != len(dates):
            raise ValueError("ambiguous_balance_field")
        for record, cell in zip(records, matching[0]):
            record[field] = dollars(cell)
    for record in records:
        if record.pop("total") != record["assets"]:
            raise ValueError("mismatched_balance_total")
    validated = [Balance(asOf=day, **record) for day, record in zip(dates, records, strict=True)]
    return validated[0], validated[1]


def optional_balance(body: bytes, source: str, current: date) -> Pair | None:
    # An unsupported supplemental table cannot invalidate the independently
    # reconciled income and cash-flow statements in the same release.
    try:
        return parse_balance(body, source, current)
    except (ValueError, PyPdfError, KeyError, IndexError, TypeError, AttributeError, OverflowError, OSError):
        return None
