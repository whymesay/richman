"""Supplemental per-share rows from an already verified GAAP income statement."""

from decimal import Decimal
import re

from pydantic import BaseModel, Field


class ShareRow(BaseModel):
    basicCents: int = Field(gt=0)
    dilutedCents: int = Field(gt=0)
    basicShares: int = Field(gt=0)
    dilutedShares: int = Field(gt=0)


_HEADERS = {
    "apple_ir": ("Earnings per share:", "Shares used in computing earnings per share:"),
    "microsoft_ir": ("Earnings per share:", "Weighted average shares outstanding:"),
    "micron_ir": ("Earnings per share", "Number of shares used in per share calculations"),
    "nvidia_ir": ("Net income per share:", "Weighted average shares used in per share computation:"),
}


def read_shares(source: str, rows: list[list[str]], columns: int) -> list[ShareRow]:
    """Fail independently when a supplemental table is absent or its units are ambiguous."""
    earnings, shares = _HEADERS[source]
    wanted = [earnings, "Basic", "Diluted", shares, "Basic", "Diluted"]
    lines = [[v for v in row if v and v != "$"] for row in rows]
    selected = [row for row in lines if row and row[0] in wanted]
    if ([r[0] for r in selected] != wanted or selected[0] != [earnings] or selected[3] != [shares]
            or any(len(selected[k]) != columns + 1 for k in (1, 2, 4, 5))):
        return []
    scale = 1000 if source == "apple_ir" else 1_000_000
    values = []
    for i in (1, 3 if source == "micron_ir" else 2):
        if i > columns:
            return []
        amounts = [selected[k][i].removeprefix("$") for k in (1, 2)]
        counts = [selected[k][i] for k in (4, 5)]
        if (not all(re.fullmatch(r"[0-9]{1,6}\.[0-9]{2}", value) for value in amounts)
                or not all(re.fullmatch(r"(?:[1-9][0-9]{0,2}(?:,[0-9]{3}){1,2}|[1-9][0-9]{0,8})", value)
                           for value in counts)):
            return []
        basic, diluted = (int(Decimal(value) * 100) for value in amounts)
        first, second = (int(value.replace(",", "")) * scale for value in counts)
        if not 0 < diluted <= basic or first > second:
            return []
        values.append(ShareRow(basicCents=basic, dilutedCents=diluted, basicShares=first, dilutedShares=second))
    return values


def apple_shares(income: list[str], columns: int) -> list[ShareRow]:
    if income[2] != "(In millions, except number of shares, which are reflected in thousands, and per-share amounts)":
        return []
    rows = [[line] if line in _HEADERS["apple_ir"] else line.split() for line in income]
    return read_shares("apple_ir", rows, columns)
