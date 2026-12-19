"""Pair AIHOT's official statement entry with completed, same-date Treasury observations."""
from datetime import date, timedelta

from pydantic import BaseModel

from .market import NEW_YORK
from .models import UtcDatetime
from .research_fomc import MeetingWindow, meeting_windows, statement_url
from .research_public import FeedBatch, tips_url, treasury_url
from .research_real_rates import paired_history


class PolicyPulse(BaseModel):
    publishedAt: UtcDatetime
    statementDate: date
    statementUrl: str
    treasuryUrl: str
    tipsUrl: str
    window: MeetingWindow | None
    intervals: int


def statement_day(item, now):
    day = item.at.astimezone(NEW_YORK).date()
    if (item.at <= now and not item.updatedOnly and item.url == statement_url(day)
            and item.title.strip().casefold() == "federal reserve issues fomc statement"):
        return day


def build(published, nominal, real, now):
    day = published.astimezone(NEW_YORK).date()
    cutoff = now.astimezone(NEW_YORK).date()
    rates = [p for p in nominal if p.sessionDate < cutoff]
    tips = [p for p in real if p.sessionDate < cutoff]
    report = PolicyPulse(publishedAt=published, statementDate=day, statementUrl=statement_url(day),
                         treasuryUrl=treasury_url(day.year), tipsUrl=tips_url(day.year), window=None, intervals=0)
    pairs = paired_history(rates, tips)
    index = next((i for i, p in enumerate(pairs) if p.sessionDate == day), None)
    if not index or not pairs[index].connected:
        return report
    base = pairs[index - 1]
    aligned = pairs[index - 1:index + 1]
    for p in pairs[index + 1:index + 6]:
        if not p.connected or (p.sessionDate - day).days > 12:
            break
        aligned.append(p)
    # Nonmatching dates break the sequence. Never skip a missing quote on one
    # curve to promote a later date to the fifth paired observation.
    if base.sessionDate >= day:
        return report
    aligned_days = {p.sessionDate for p in aligned}
    matching = [p for p in rates if p.sessionDate in aligned_days]
    windows = meeting_windows([day], matching, real={p.sessionDate: p.realPct for p in aligned})
    if windows:
        report.window = windows[0]
        report.intervals = len(aligned) - 2
    return report


def read_pulse(published, batch, now):
    def rows(key, attr):
        view = batch.get(batch.store, key, now)[1]
        if (not view.batch or view.state != "ok" or not view.fetchedAt or view.fetchedAt > now
                or view.batch.historicalImport or view.batch.historicalExtract):
            return []
        return getattr(view.batch, attr) or []
    return build(published, rows("treasury", "rates"), rows("tips", "tips"), now)


def latest(store, db, now, document):
    if not document:
        return
    published = max((h.at for h in document.headlines if statement_day(h, now)
                     and now - h.at <= timedelta(days=100)), default=None)
    if published:
        return read_pulse(published, FeedBatch(store, db, now), now)


def assessment(window):
    """Check persistence of a material two-year change. Does not infer a policy surprise."""
    first = window.sameDay.twoYearBp
    total = window.afterFive.twoYearBp
    if abs(first) < 3:
        return "mixed"
    return "support" if total / first >= 1 else "challenge" if total / first <= .5 else "mixed"
