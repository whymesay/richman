"""Bounded CPI adapters. Calendar dates discover documents, never actual releases."""

import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, date, datetime, time
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from time import monotonic
from urllib.parse import urljoin

import httpx

from . import research_sources as feeds
from .market import NEW_YORK
from .research_macro_events import Release, Value
from .research_materials import MaterialHTML

INDEX = "https://www.bls.gov/bls/news-release/cpi.htm"
CURRENT = "https://www.bls.gov/news.release/cpi.htm"
SCHEDULE = "https://www.bls.gov/schedule/news_release/cpi.htm"
ICS = "https://www.bls.gov/schedule/news_release/bls.ics"
_ARCHIVE = "https://www.bls.gov/news.release/archives/cpi_"
_MONTH_NAMES = "January February March April May June July August September October November December".split()
_MONTHS = {key.lower(): n for n, name in enumerate(_MONTH_NAMES, 1) for key in (name, name[:3])}
_MONTHS["sept"] = 9
_MONTH = r"([a-zA-Z]{3,9})\.?\s*(\d{4})"
_DAY = r"([a-zA-Z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})"
_CLOCK = r"(\d{1,2}):(\d{2})\s*([ap])\.?m\.?"
_ICS_TITLE = re.compile(r"(?:Consumer Price Index(?: \(CPI(?:-U)?\))?|CPI(?:-U)?)"
                        r"(?: news release)?(?: for| [-–—])? " + _MONTH, re.I)
_SERIES = {
    "headline_mom": "CPIAUCSL", "headline_yoy": "CPIAUCNS",
    "core_mom": "CPILFESL", "core_yoy": "CPILFENS",
}


_deadline: ContextVar[float | None] = ContextVar("cpi_request_deadline", default=None)


@contextmanager
def request_budget(seconds: float):
    """A slow provider cannot indefinitely postpone the other research tasks."""
    end = monotonic() + seconds
    token = _deadline.set(end)
    try:
        yield end
    finally:
        _deadline.reset(token)


def _fetch(*args, reserve: float = 0, **kwargs):
    end = _deadline.get()
    if end is not None and monotonic() + reserve >= end:
        return None
    return feeds._fetch(*args, **kwargs)


@dataclass(frozen=True)
class Discovery:
    plans: list[Release]
    urls: list[str]
    errors: list[str]


def _month(name: str, year: str) -> str:
    number = _MONTHS.get(name.lower())
    if not number or not 1900 <= int(year) <= 2200:
        raise ValueError("invalid_reference_month")
    return f"{year}-{number:02d}"


def _day(name: str, day: str, year: str) -> date:
    return date.fromisoformat(f"{_month(name, year)}-{int(day):02d}")


def _instant(day: date, hours: str, minutes: str, meridiem: str) -> datetime:
    if not 1 <= int(hours) <= 12:
        raise ValueError("invalid_announcement_time")
    hour = int(hours) % 12 + (12 if meridiem.lower() == "p" else 0)
    return datetime.combine(day, time(hour, int(minutes)), NEW_YORK).astimezone(UTC)


def archive_day(url: str) -> date | None:
    match = re.fullmatch(re.escape(_ARCHIVE) + r"(\d{8})\.(?:htm|pdf)", url)
    if match:
        try:
            return datetime.strptime(match[1], "%m%d%Y").date()
        except ValueError:
            pass
    return None


class _BlsHTML(MaterialHTML):
    """Keep hard breaks in Table A month/year headers and all archive links."""

    def __init__(self, body: bytes):
        self.links: list[str] = []
        super().__init__(body.decode("utf-8-sig", errors="replace"))
        self.text = " ".join(" ".join(self.parts).split())

    def handle_starttag(self, tag, attrs):
        super().handle_starttag(tag, attrs)
        if tag == "a" and (href := dict(attrs).get("href")) and not self.hidden:
            self.links.append(href)
        if tag == "br" and self.cell is not None:
            self.cell.append(" ")


def _index(body: bytes) -> tuple[set[date], list[Release]]:
    page = _BlsHTML(body)
    days = {day for link in page.links if (day := archive_day(urljoin(INDEX, link)))}
    plans = []
    for match in re.finditer(_MONTH + r" Consumer Price Index\s*[-–—]\s*Not published\b", page.text, re.I):
        plans.append(Release(reference_month=_month(*match.groups()), status="not_published", source_url=INDEX,
                             content_hash=sha256(match[0].encode()).hexdigest(), evidence=match[0]))
    if not days and not plans and "Consumer Price Index Archived News Releases" not in page.text:
        raise ValueError("invalid_index")
    return days, plans


def _schedule(body: bytes) -> list[Release]:
    page = _BlsHTML(body)
    plans = []
    for table in page.tables:
        for cells, _ in table:
            if len(cells) < 2 or not (month := re.fullmatch(_MONTH, cells[0])):
                continue
            if not (date_str := re.fullmatch(_DAY, cells[1])):
                continue
            day = _day(*date_str.groups())
            clock = re.fullmatch(_CLOCK, cells[2], re.I) if len(cells) > 2 else None
            evidence = " | ".join(cells)
            plans.append(Release(
                reference_month=_month(*month.groups()), status="scheduled", event_date=day,
                scheduled_at=_instant(day, *clock.groups()) if clock else None,
                time_precision="instant" if clock else "date", source_url=SCHEDULE,
                content_hash=sha256(evidence.encode()).hexdigest(), evidence=evidence,
            ))
    if not plans and "Reference Month" not in page.text:
        raise ValueError("invalid_schedule")
    return plans


def _ics_plans(body: bytes, start: date, end: date) -> list[Release]:
    plans = []
    for event, day, when, title in feeds._ics_events(body, start, end, limit=1500):
        if title in {"Consumer Price Index", "Consumer Price Index (CPI)", "CPI", "CPI-U"}:
            title = feeds._short_text(str(event.get("DESCRIPTION", "")))
        if not (month := _ICS_TITLE.fullmatch(title)):
            continue
        info = {name: str(event.get(name, ""))[:300] for name in
                ("UID", "SEQUENCE", "STATUS", "SUMMARY")}
        modified = getattr(event.get("LAST-MODIFIED"), "dt", None)
        info["LAST-MODIFIED"] = modified.isoformat() if isinstance(modified, datetime) else None
        info["DTSTART"] = (when or day).isoformat()
        evidence = json.dumps(info, sort_keys=True)
        plan = Release(
            reference_month=_month(*month.groups()),
            status="cancelled" if info["STATUS"].upper() == "CANCELLED" else "scheduled",
            scheduled_at=when.astimezone(UTC) if when else None, event_date=day,
            time_precision="instant" if when else "date", source_url=ICS,
            content_hash=sha256(evidence.encode()).hexdigest(), evidence=evidence,
        )
        plans.append((int(info["SEQUENCE"] or 0), info["LAST-MODIFIED"] or "", plan))
    # Retain every version. Apply the highest sequence last even for unsorted feeds.
    return [row for _, _, row in sorted(plans, key=lambda item: item[:2])]


def _fred_days(
    sources: feeds.ResearchSources, client: httpx.Client, start: date, end: date,
) -> set[date] | None:
    # The single-release endpoint has no release_name. Neither endpoint proves a release time.
    if not sources._fred_key:
        rows = _fetch(client, f"{feeds._FRED_WEB}/releases/calendar", lambda b: feeds._json_rows(b, "events"), reserve=6,
                            params={"rdc": "1", "rid": "10", "vs": str(start), "ve": str(end)})
        if rows is None:
            return None
        return {day for row in rows[:500] if isinstance(row, dict) and
                (day := feeds._iso_date(row.get("start"))) and start <= day <= end}

    days = set()
    offset = 0
    for _ in range(10):
        page = _fetch(client, f"{feeds._FRED_API}/release/dates", json.loads, reserve=6, params={
            "api_key": sources._fred_key, "release_id": "10", "file_type": "json",
            "realtime_start": str(start), "realtime_end": str(end), "order_by": "release_date",
            "include_release_dates_with_no_data": "true", "sort_order": "asc", "limit": "100", "offset": str(offset),
        })
        if not isinstance(page, dict) or not isinstance(rows := page.get("release_dates"), list):
            return None
        if page.get("offset", offset) != offset or len(rows) > 100:
            return None
        for row in rows:
            if not isinstance(row, dict) or row.get("release_id", 10) != 10:
                continue
            if (day := feeds._iso_date(row.get("date"))) and start <= day <= end:
                days.add(day)
        offset += len(rows)
        count = page.get("count", offset)
        if type(count) is not int or count < offset:
            return None
        if offset == count:
            return days
        if not rows:
            return None
    return None


def discover(sources: feeds.ResearchSources, start: date, end: date) -> Discovery:
    # User calendars can suggest archive dates, never override or cancel a BLS event.
    extra_days = set()
    subscriptions = sources._calendars() if sources._calendars else ()
    with feeds._client() as client:
        index = _fetch(client, INDEX, _index)
        # Leave time for the evidence-bearing release when optional calendars are slow.
        schedule = _fetch(client, SCHEDULE, _schedule, reserve=6)
        events = _fetch(client, ICS, lambda body: _ics_plans(body, start, end), reserve=6)
        fred = _fred_days(sources, client, start, end)
        for feed in subscriptions:
            if str(feed.url) != ICS:
                candidates = _fetch(client, str(feed.url), lambda body: _ics_plans(body, start, end), reserve=6)
                extra_days.update(row.event_date for row in candidates or [] if row.status == "scheduled")
    errors = [f"{name}_unavailable" for name, result in (
        ("bls_index", index), ("bls_schedule", schedule), ("bls_ics", events), ("fred_calendar", fred),
    ) if result is None]
    days, gaps = index or (set(), [])
    plans = [row for row in schedule or [] if start <= row.event_date <= end]
    plans.extend(events or [])
    days |= fred or set()
    days |= extra_days
    days.update(row.event_date for row in plans if row.status == "scheduled")
    for row in gaps:
        if str(start)[:7] <= row.reference_month <= str(end)[:7]:
            plans.append(row)
    urls = [f"{_ARCHIVE}{day:%m%d%Y}.htm" for day in sorted(days, reverse=True) if start <= day <= end]
    return Discovery(plans, [*urls, CURRENT], errors)


def _percent(raw: str) -> Decimal | None:
    raw = re.sub(r"\s*\(\d+\)$", "", raw.replace("−", "-")).strip()
    if raw in {"-", "—", "–", "N/A"}:
        return None
    if not re.fullmatch(r"[+-]?[0-9]{1,3}(?:\.[0-9]{1,4})?", raw):
        raise ValueError("invalid_bls_percent")
    return Decimal(raw)


def _table_a(page: _BlsHTML, month: str) -> tuple[list[str], dict[str, list[Decimal | None]]]:
    if not re.search(r"Table A\.\s*Percent changes in CPI for All Urban Consumers \(CPI-U\)", page.text, re.I):
        raise ValueError("missing_cpi_u_table")
    for table in page.tables:
        rows = [cells for cells, _ in table if cells]
        header = next((i for i, row in enumerate(rows)
                       if any("seasonally adjusted changes from preceding month" in c.lower() for c in row)), None)
        if header is None or len(rows) - header < 4:
            continue
        rows = rows[header:]
        annual = " ".join(rows[0]).lower().replace(" ", "").replace("-", "")
        if "unadjusted12mos" not in annual:
            raise ValueError("invalid_annual_column")
        columns = [_month(*m.groups()) for c in rows[1] if (m := re.fullmatch(_MONTH, c))]
        annual_month = re.search(_MONTH + "$", rows[0][-1])
        if (not columns or columns != sorted(set(columns)) or columns[-1] != month
                or not annual_month or _month(*annual_month.groups()) != month):
            raise ValueError("wrong_table_period")
        found = {}
        for row in rows[2:]:
            key = {"all items": "headline", "all items less food and energy": "core"}.get(row[0].lower())
            if key:
                if len(row) != len(columns) + 2 or key in found:
                    raise ValueError("ambiguous_cpi_row")
                found[key] = [_percent(cell) for cell in row[1:]]
        if len(found) == 2:
            return columns, found
    raise ValueError("missing_cpi_rows")


def parse_release(body: bytes, url: str) -> Release:
    page = _BlsHTML(body)
    title = re.search(r"\bCONSUMER PRICE INDEX\s*[-–—]\s*" + _MONTH + r"\b", page.text, re.I)
    if not title:
        raise ValueError("missing_cpi_title")
    month = _month(*title.groups())
    header = page.text[max(0, title.start() - 1200):title.start()]
    embargo = re.search(r"embargoed until\s+(?:" + _CLOCK + r"\s*\(ET\)\s*)?"
                        r"(?:[a-z]+day,?\s+)?" + _DAY, header, re.I)
    if not embargo:
        raise ValueError("missing_embargo")
    day = _day(*embargo.groups()[3:])
    if day.strftime("%Y-%m") <= month or (archive_day(url) and archive_day(url) != day):
        raise ValueError("unexpected_release_date")
    instant = _instant(day, *embargo.groups()[:3]) if embargo[1] else None
    number = re.search(r"\bUSDL-\d{2}-\d{4}\b", header)
    if "USDL" in header and not number:
        raise ValueError("invalid_usdl")
    cols, rows = _table_a(page, month)
    # A corrected page without an independently timestamped original cannot prove a first print.
    corrected = re.search(r"\b(?:corrected|reissued|correction notice)\b", page.text[:title.end() + 1200], re.I)
    digest = sha256(body).hexdigest()
    values = []
    for prefix, cells in rows.items():
        for index, (period, value) in enumerate(zip([*cols, month], cells, strict=True)):
            historical = period != month
            if historical and value is None:
                continue
            annual = index == len(cols)
            missing = None
            if value is None:
                missing = "bls_not_reported"
                if not annual and "2 months from" in page.text:
                    missing = "non_comparable_two_month_change"
            values.append(Value(
                metric=f"{prefix}_{'yoy' if annual else 'mom'}", value_pp=value, reference_month=period,
                value_kind="revised" if historical or corrected else "initial",
                source_url=url, content_hash=digest, known_at=None if corrected else instant,
                missing_reason=missing, evidence=f"Table A · {prefix} · {period} · {'12m NSA' if annual else '1m SA'}",
            ))
    return Release(
        reference_month=month, status="released", event_date=day, released_at=instant, known_at=instant,
        time_precision="instant" if instant else "date", release_number=number[0] if number else None,
        source_url=url, content_hash=digest, values=values, document=body,
        evidence=json.dumps({"title": title[0], "embargo": embargo[0], "corrected": bool(corrected),
                             "tableA": {"saMonths": cols, "nsaYearEnding": month, **rows}}, default=str),
    )


def fetch_release(sources: feeds.ResearchSources, url: str) -> Release:
    if url != CURRENT and (not archive_day(url) or not url.endswith(".htm")):
        raise ValueError("invalid_bls_url")
    with feeds._client() as client:
        release = _fetch(client, url, lambda body: parse_release(body, url), max_bytes=feeds._MAX_FILING_BYTES)
    if release is None:
        raise ValueError("bls_release_unavailable")
    return release


def verify_vintage(sources: feeds.ResearchSources, release: Release) -> list[Value]:
    """Retain daily cross-checks as estimates only. A vintage cannot prove intraday availability."""
    if release.status != "released" or not release.released_at:
        return []
    day = release.released_at.astimezone(NEW_YORK).date()
    current = date.fromisoformat(f"{release.reference_month}-01")
    initial = {item.metric: item.value_pp for item in release.values if item.value_kind == "initial"}
    result = []
    with feeds._client() as client:
        for metric, series in _SERIES.items():
            if (end := _deadline.get()) is not None and monotonic() >= end:
                break
            snapshot = sources.cpi_vintage_at(client, series, day)
            if snapshot is None:
                continue
            levels, digest = snapshot
            months = 1 if metric.endswith("_mom") else 12
            year, month = divmod(current.year * 12 + current.month - 1 - months, 12)
            base = date(year, month + 1, 1)
            x, y = levels.get(current), levels.get(base)
            value = Decimal(100) * (x / y - 1) if x is not None and y is not None else None
            matches = None
            if value is not None and initial.get(metric) is not None:
                matches = value.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP) == initial[metric]
            result.append(Value(
                metric=metric, value_pp=value, value_kind="vintage_derived", vintage_date=day,
                source=f"fred:{series}", source_url=f"https://alfred.stlouisfed.org/series?seid={series}",
                content_hash=digest, missing_reason="missing_vintage_level" if value is None else None,
                evidence=json.dumps({"method": "100*(x/y-1)", "x": x, "y": y, "base": base,
                                     "reference": current, "matchesBlsAtOneDecimal": matches}, default=str),
            ))
    return result
