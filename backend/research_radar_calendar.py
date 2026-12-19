"""Earliest refresh windows in New York time, never evidence of publication."""
from datetime import UTC, date, datetime, time, timedelta

from pydantic import BaseModel

from .market import NEW_YORK
from .models import UtcDatetime

# https://home.treasury.gov/data/treasury-international-capital-tic-system/release-dates-of-tic-data
# The release month is two months after the observation month.
_TIC_DAYS = {
    2026: (15, 18, 18, 15, 18, 18, 14, 17, 16, 16, 18, 15),
    2027: (19, 18, 18, 15, 18, 16, 16, 18, 16, 20, 19, 16),
}
# https://www.federalreserve.gov/releases/z1/ (December 10, 2026 notice)
_Z1 = {date(2026, 9, 30): (date(2026, 12, 31), date(2027, 3, 11))}


# Official BLS calendars, 08:30 Eastern. FRED may mirror each release later.
# https://www.bls.gov/schedule/news_release/empsit.htm
# https://www.bls.gov/schedule/news_release/cpi.htm
_BLS = {
    "fred:UNRATE": ("就业报告", (8, 5, 5, 2, 7, 4, 2, 6, 3, 8, 5, 3)),
    "fred:CPIAUCSL": ("CPI", (13, 11, 10, 13, 12, 10, 14, 11, 14, 14, 10, 10)),
}


class Publication(BaseModel):
    series: str | None = None
    periodEnd: date
    plannedAt: UtcDatetime


def monthly_window(facts, checked):
    pending = []
    for source, (series, days) in _BLS.items():
        month = max((f.date for f in facts if f.source == source and f.start is None), default=None)
        if not month or month.day != 1:
            return None, None
        # After the latest observed month comes the pending month, then its release month.
        following = (month + timedelta(days=32)).replace(day=1)
        release_month = (following + timedelta(days=32)).replace(day=1)
        if release_month.year != 2027:
            if release_month.year < 2027:
                return None, None
            continue
        day = release_month.replace(day=days[release_month.month - 1])
        when = datetime.combine(day, time(8, 30), NEW_YORK).astimezone(UTC)
        pending.append(Publication(series=series, periodEnd=release_month - timedelta(days=1), plannedAt=when))
    if not pending:
        return None, None
    first = min(pending, key=lambda r: r.plannedAt)
    # A late jobs report must not postpone the following price release.
    def attempt(row):
        mirror = row.plannedAt + timedelta(hours=2)
        return max(mirror, checked + timedelta(hours=2)) if checked < mirror else checked + timedelta(days=2)

    return first, min(map(attempt, pending))


def publication(key, latest):
    if key == "tic" and latest and latest.day == 1:
        month = (latest + timedelta(days=32)).replace(day=1)
        after = (month + timedelta(days=32)).replace(day=1)
        issue = (after + timedelta(days=32)).replace(day=1)
        if issue.year not in _TIC_DAYS:
            return None
        release = issue.replace(day=_TIC_DAYS[issue.year][issue.month - 1])
        period, hour = after - timedelta(days=1), 16
    elif key == "etf" and latest in _Z1:
        period, release = _Z1[latest]
        hour = 12
    else:
        return None
    return Publication(periodEnd=period, plannedAt=datetime.combine(release, time(hour), NEW_YORK).astimezone(UTC))


# https://www.cftc.gov/MarketReports/CommitmentsofTraders/ReleaseSchedule/index.htm
# Calendar exceptions concern publication only. They do not define snapshot dates.
_COT_OMIT = {date.fromisoformat(value) for value in (
    "2026-12-25", "2027-01-01", "2027-06-18", "2027-11-12", "2027-11-26", "2027-12-24", "2027-12-31",
)}
_COT_EXTRA = {date.fromisoformat(value) for value in (
    "2027-01-04", "2027-06-21", "2027-11-15", "2027-11-29", "2027-12-27",
)}
_WINDOWS = {
    "cftc": (time(16, 30), timedelta(hours=24)),
    "h41": (time(18, 30), timedelta(hours=72)),
    "funding": (time(9, 30), timedelta(hours=12)),
    # The common Treasury client admits observations through yesterday in NY.
    "treasury": (time(0, 15), timedelta(hours=6)),
    "tips": (time(0, 15), timedelta(hours=6)),
}


def _scheduled(key, day):
    wd = day.weekday()
    if key == "cftc":
        if day < date(2026, 12, 16):
            return wd == 4
        return (wd in (2, 4) and day not in _COT_OMIT) or day in _COT_EXTRA
    if key == "h41":
        return wd == 3
    return wd < 5 if key == "funding" else 1 <= wd <= 5


def _expected(key, day):
    if key == "h41":
        return day - timedelta(days=1)
    if key == "cftc" and day >= date(2026, 12, 16) and day not in _COT_EXTRA:
        return day - timedelta(days=2)
    return None


def next_window(key: str, checked: datetime, latest: date | None = None) -> datetime | None:
    if release := publication(key, latest):
        due = release.plannedAt + timedelta(minutes=15)
        if checked < due:
            return max(due, checked + timedelta(hours=2))
        # A successful fetch can still show the old period. Never skip
        # directly to the following release or spin on an overdue date.
        return checked + timedelta(hours=72 if key == "tic" else 168)
    if key not in _WINDOWS:
        return None
    local = checked.astimezone(NEW_YORK)
    hour, gap = _WINDOWS[key]
    for offset in range(10):
        day = local.date() + timedelta(days=offset)
        if not _scheduled(key, day):
            continue
        planned = datetime.combine(day, hour, NEW_YORK).astimezone(UTC)
        if planned > checked:
            # A morning cache fill should not obscure the afternoon publication.
            # Never advance a failure or assume a release on a holiday exception.
            expected = _expected(key, day)
            if expected and latest and latest < expected and planned < checked + gap:
                return max(planned, checked + timedelta(hours=2))
            due = max(planned, checked + gap)
            break
    else:
        return None
    # A successful response just after a weekly release can still carry old
    # observations. Check once more after the shared cooldown, never in a loop.
    if latest and key in ("h41", "cftc") and local.time() >= hour and _scheduled(key, local.date()):
        expected = _expected(key, local.date())
        if expected and latest < expected:
            return min(due, checked + gap)
    return due


def cot_publication(observed: date) -> datetime | None:
    """Regular release slot only. Holiday shifts never establish availability."""
    modern = observed >= date(2026, 12, 14)
    if observed.weekday() not in ((0, 2) if modern else (1,)):
        return
    day = observed + timedelta(days=2 if modern else 3)
    if day in _COT_OMIT or not _scheduled("cftc", day):
        return
    return datetime.combine(day, time(15, 30), NEW_YORK).astimezone(UTC)
