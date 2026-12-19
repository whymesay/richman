"""Dated FOMC statements matched to observed, completed Treasury yield curves."""

from datetime import date
from fractions import Fraction
from html.parser import HTMLParser
from itertools import pairwise
import re

from pydantic import BaseModel, Field, FiniteFloat, model_validator

from .research_rates import TreasuryDay
from .models import UtcDatetime
from .research_statement_tables import MONTHS


FED = "https://www.federalreserve.gov"
FOMC_URL = FED + "/monetarypolicy/fomccalendars.htm"
_STATEMENT = re.compile(r"/newsevents/pressreleases/monetary([0-9]{8})a\.htm")
_PDF = re.compile(r"/monetarypolicy/files/monetary([0-9]{8})a1\.pdf")


class _Meetings(HTMLParser):
    def __init__(self):
        super().__init__()
        self.depth = 0
        self.days = set()
        self.html = set()
        self.pdf = set()

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "div":
            if self.depth:
                self.depth += 1
            elif "fomc-meeting" in (fields.get("class") or "").split():
                self.depth = 1
                self.html.clear()
                self.pdf.clear()
        if not self.depth or tag != "a":
            return
        path = fields.get("href") or ""
        if match := _STATEMENT.fullmatch(path):
            self.html.add(match[1])
        if match := _PDF.fullmatch(path):
            self.pdf.add(match[1])

    def handle_endtag(self, tag):
        if tag != "div" or not self.depth:
            return
        self.depth -= 1
        if self.depth == 0 and self.html and self.html == self.pdf and len(self.html) == 1:
            self.days.add(date.fromisoformat(next(iter(self.html))))


def statement_days(body: bytes, cutoff: date) -> list[date]:
    parser = _Meetings()
    parser.feed(body.decode("utf-8-sig"))
    parser.close()
    days = sorted(day for day in parser.days if day <= cutoff)
    if not days or parser.depth:
        raise ValueError("incomplete_fomc_calendar")
    return days[-16:]


def statement_url(day: date) -> str:
    return f"{FED}/newsevents/pressreleases/monetary{day:%Y%m%d}a.htm"


class PolicyDecision(BaseModel):
    dateOfStatement: date
    lowerBp: int = Field(ge=0, le=2500)
    upperBp: int = Field(ge=0, le=2500)
    changeBp: int = Field(ge=-500, le=500)

    @model_validator(mode="after")
    def check_corridor(self):
        if self.upperBp - self.lowerBp != 25 or self.lowerBp - self.changeBp < 0:
            raise ValueError("unsupported_fed_range")
        return self


class _Statement(HTMLParser):
    def __init__(self):
        super().__init__()
        self.entries = []
        self.current = None
        self.hidden = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden = True
        if tag in ("p", "h3") and not self.hidden:
            self.current = (tag, dict(attrs).get("class"), [])

    def handle_data(self, data):
        if self.current and not self.hidden:
            self.current[2].append(data)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = False
        if self.current and tag == self.current[0]:
            _, name, text = self.current
            self.entries.append((name, " ".join("".join(text).split())))
            self.current = None


_NUMBER = r"(?:[0-9]{1,2}-[13]/4|[13]/4|1/2|[0-9]{1,2}-1/2|[0-9]{1,2}(?:\.[0-9]{1,2})?)"
_DECISION = re.compile(
    r"\bthe Committee decided to (maintain|raise|lower) the target range for the federal funds rate "
    rf"(?:at |by ({_NUMBER}) percentage points? to )({_NUMBER}) to ({_NUMBER}) percent(?=[,. ]|$)", re.I,
)


def _basis_points(text: str) -> int:
    value = 100 * sum(Fraction(part) for part in text.split("-"))
    if value.denominator != 1:
        raise ValueError("fractional_fed_basis_point")
    return int(value)


def parse_decision(body: bytes, expected: date) -> PolicyDecision:
    doc = _Statement()
    doc.feed(body.decode("utf-8-sig"))
    doc.close()
    dates = [text for name, text in doc.entries if name == "article__time"]
    titles = [text for name, text in doc.entries if name == "title"]
    stamp = f"{MONTHS[expected.month - 1]} {expected:%d, %Y}"
    if dates != [stamp] or titles != ["Federal Reserve issues FOMC statement"]:
        raise ValueError("unexpected_fed_release")
    matches = [match for _, text in doc.entries for match in _DECISION.finditer(text)]
    if len(matches) != 1:
        raise ValueError("ambiguous_fed_decision")
    action, amount, low, high = matches[0].groups()
    action = action.lower()
    change = _basis_points(amount) if amount else 0
    if (action == "maintain") != (amount is None) or amount and not change:
        raise ValueError("invalid_fed_action")
    return PolicyDecision(dateOfStatement=expected, lowerBp=_basis_points(low), upperBp=_basis_points(high),
                          changeBp=-change if action == "lower" else change)


class WindowMove(BaseModel):
    through: date
    twoYearBp: FiniteFloat
    tenYearBp: FiniteFloat
    spreadBp: FiniteFloat
    realTenYearBp: FiniteFloat | None = None
    compensationBp: FiniteFloat | None = None


class MeetingWindow(BaseModel):
    statementDate: date
    statementUrl: str
    baseDate: date
    sameDay: WindowMove
    afterFive: WindowMove | None
    followingFive: WindowMove | None = None
    decision: PolicyDecision | None = None
    decisionRefreshable: bool = False
    decisionRetryAt: UtcDatetime | None = None


def _move(base: TreasuryDay, last: TreasuryDay, real: dict[date, float]) -> WindowMove:
    short = round((last.twoYearPct - base.twoYearPct) * 100, 6)
    long = round((last.tenYearPct - base.tenYearPct) * 100, 6)
    move = WindowMove(through=last.sessionDate, twoYearBp=short, tenYearBp=long, spreadBp=round(long - short, 6))
    if base.sessionDate in real and last.sessionDate in real:
        move.realTenYearBp = round((real[last.sessionDate] - real[base.sessionDate]) * 100, 6)
        move.compensationBp = round(long - move.realTenYearBp, 6)
    return move


def meeting_windows(days: list[date], history: list[TreasuryDay], *,
                    real: dict[date, float] | None = None) -> list[MeetingWindow]:
    """No event-time assumptions. D+5 counts complete quotes, not calendar days."""
    output = []
    real = real or {}
    if not all(a.sessionDate < b.sessionDate for a, b in pairwise(history)):
        return []
    for i, row in enumerate(history):
        if not i or row.sessionDate not in days:
            continue
        base = history[i - 1]
        if not 1 <= (row.sessionDate - base.sessionDate).days <= 5:
            continue
        window = history[i:i + 6]
        complete = len(window) == 6 and all(1 <= (b.sessionDate - a.sessionDate).days <= 5 for a, b in pairwise(window))
        output.append(MeetingWindow(statementDate=row.sessionDate, statementUrl=statement_url(row.sessionDate),
                                    baseDate=base.sessionDate, sameDay=_move(base, row, real),
                                    afterFive=_move(base, window[-1], real) if complete else None,
                                    followingFive=_move(row, window[-1], real) if complete else None))
    return output[::-1]
