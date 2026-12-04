from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from email.utils import parsedate_to_datetime
from hashlib import sha256
from ipaddress import ip_address
from itertools import islice
from os import getenv
from time import monotonic
from typing import Annotated, Literal, Self
from urllib.parse import parse_qsl, urlsplit
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo
import json
import re

import httpx
from icalendar import Calendar
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, HttpUrl, PrivateAttr, StringConstraints, field_validator

from .market import NEW_YORK
from .models import SourceMeta, UtcDatetime
from .vendor_config import vendor_order


class MacroPoint(BaseModel):
    date: date
    value: FiniteFloat
    vintageDate: date = Field(description="ALFRED as-of snapshot date for the observation value.")


class MacroSeries(BaseModel):
    id: str
    title: str
    unit: str
    url: HttpUrl
    observations: list[MacroPoint]


class SourceDocument(BaseModel):
    id: str
    title: str
    publisher: str
    url: HttpUrl
    publishedAt: UtcDatetime
    kind: Literal["official", "report", "rumor"]
    source: str
    instruments: list[str] = Field(default_factory=list)


class CalendarRelease(BaseModel):
    id: str
    title: str
    date: date
    scheduledAt: UtcDatetime | None = None
    url: HttpUrl
    source: str
    instruments: list[str] = Field(default_factory=list)


class FundamentalFact(BaseModel):
    field: str
    title: str
    start: date | None
    end: date
    filed: date
    value: FiniteFloat
    unit: str
    url: HttpUrl

    _via_gdelt: bool = PrivateAttr(default=False)

    @property
    def via_gdelt(self) -> bool:
        return self._via_gdelt


class SourceBatch(BaseModel):
    macro: list[MacroSeries] = Field(default_factory=list)
    documents: list[SourceDocument] = Field(default_factory=list)
    calendar: list[CalendarRelease] = Field(default_factory=list)
    statuses: list[SourceMeta] = Field(default_factory=list)

    def macro_status(self, series_id: str) -> SourceMeta | None:
        sources = (f"fred:{series_id}", f"{GDELT_MACRO_SOURCE}{series_id}")
        first = None
        for status in self.statuses:
            if status.source in sources:
                if status.status in ("fresh", "stale"):
                    return status
                first = first or status
        return first


_FRED_API = "https://api.stlouisfed.org/fred"
_FRED_WEB = "https://fred.stlouisfed.org"
_FRED_TIMEZONE = ZoneInfo("America/Chicago")
_GDELT_API = "https://gdeltcloud.com/api/v2"
GDELT_MACRO_SOURCE = "gdelt_cloud:macro:"
GDELT_FILINGS_SOURCE = "gdelt_cloud:filings:"
_MAX_GDELT_PAGES = 4
_FRED_SERIES = {
    "CPIAUCSL": ("Consumer Price Index for All Urban Consumers", "Index 1982-1984=100"),
    "UNRATE": ("Unemployment Rate", "Percent"),
    "DGS10": ("10-Year Treasury Constant Maturity Rate", "Percent"),
    "DTWEXBGS": ("Nominal Broad U.S. Dollar Index", "Index Jan 2006=100"),
}
_CALENDAR_SOURCE = "fred:release-dates"
_DEFAULT_CIKS = {"XNAS:AAPL": "320193", "XNAS:MU": "723125"}
_SEC_FORMS = {"10-K", "10-Q", "8-K"}
_SEC_PERIODIC_FORMS = ("10-K", "10-Q", "10-K/A", "10-Q/A")
_SEC_ACCESSION = re.compile(r"[0-9]{10}-[0-9]{2}-[0-9]{6}")
_SEC_FILENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,199}")
_SEC_FACT_FIELDS = {
    "RevenueFromContractWithCustomerExcludingAssessedTax": "营业收入",
    "NetIncomeLoss": "净利润",
    "InventoryNet": "存货净额",
    "PaymentsToAcquirePropertyPlantAndEquipment": "购置固定资产支出",
}
_ATOM = "{http://www.w3.org/2005/Atom}"
_MAX_CONFIG_CHARS = 16_384
_MAX_RESPONSE_BYTES = 1_048_576
_MAX_MACRO_POINTS = 400
_MAX_RELEASES = 200
_MAX_SEC_COMPANIES = 6
_MAX_RSS_FEEDS = 6
_MAX_INSTRUMENTS = 32
_MAX_DOCUMENTS = 20
_MAX_FEED_ENTRIES = 100
_MAX_SEC_FILINGS = 1000
_REQUEST_TIMEOUT = 4.0
_RESPONSE_DEADLINE = 8.0
_INSTRUMENT_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9:._-]{0,79}$"
_CREDENTIAL_PARAMS = {"key", "api_key", "apikey", "token", "access_token", "auth", "password", "signature", "sig"}


def _source_url(value: object, *, original: bool = False) -> HttpUrl:
    if not isinstance(value, str) or len(value) > 2048:
        raise ValueError("Invalid source URL")
    value = value.strip()
    if "\\" in value or any(char.isspace() or not char.isprintable() for char in value):
        raise ValueError("Invalid source URL")
    parts = urlsplit(value)
    if parts.scheme not in {"http", "https"} or not parts.netloc or "@" in parts.netloc:
        raise ValueError("Invalid source URL")
    url = HttpUrl(value)
    host = (url.host or "").rstrip(".")
    try:
        address = ip_address(host.strip("[]"))
    except ValueError:
        if "." not in host or host.endswith((".localhost", ".local", ".internal", ".home.arpa")):
            raise ValueError("Invalid source host") from None
    else:
        if not address.is_global or address.is_multicast:
            raise ValueError("Invalid source host")
    if original:
        for component in (url.query, url.fragment):
            for key, _ in parse_qsl(component or "", keep_blank_values=True):
                key = key.lower().replace("-", "_")
                if key in _CREDENTIAL_PARAMS or key.startswith(("x_amz_", "x_goog_")):
                    raise ValueError("Source URL contains credentials")
    return url


class _FeedLocation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    url: HttpUrl
    name: str = Field(min_length=1, max_length=120)
    instruments: list[Annotated[str, StringConstraints(pattern=_INSTRUMENT_PATTERN)]] = Field(
        default_factory=list, max_length=_MAX_INSTRUMENTS,
    )

    @field_validator("url", mode="before")
    @classmethod
    def validate_url(cls, value: object) -> HttpUrl:
        return _source_url(value)

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str) -> str:
        if not value.isprintable():
            raise ValueError("Invalid feed name")
        return value


class _Feed(_FeedLocation):
    nature: Literal["official", "report", "rumor"]


def _config_json(raw: str) -> object:
    if len(raw) <= _MAX_CONFIG_CHARS:
        try:
            return json.loads(raw)
        except (ValueError, RecursionError):
            pass
    return None


def _sec_companies(raw_ciks: str) -> tuple[dict[str, list[str]], bool]:
    configured = _config_json(raw_ciks) if raw_ciks else _DEFAULT_CIKS
    if not isinstance(configured, dict):
        return {}, True
    configured = configured or _DEFAULT_CIKS
    companies: dict[str, list[str]] = {}
    invalid = len(configured) > _MAX_INSTRUMENTS
    for instrument, cik in islice(configured.items(), _MAX_INSTRUMENTS):
        if type(cik) is int:
            cik = str(cik)
        if not re.fullmatch(_INSTRUMENT_PATTERN, instrument) or not isinstance(cik, str):
            invalid = True
            continue
        cik = cik.strip()
        if not re.fullmatch(r"[0-9]{1,10}", cik) or not int(cik):
            invalid = True
            continue
        cik = cik.zfill(10)
        if cik not in companies and len(companies) == _MAX_SEC_COMPANIES:
            invalid = True
            continue
        companies.setdefault(cik, []).append(instrument)
    return companies, invalid


def _configured_feeds[T: _FeedLocation](raw: str, kind: str, model: type[T], limit: int) -> tuple[list[tuple[str, T]], list[str]]:
    if not raw:
        return [], []
    configured = _config_json(raw)
    if not isinstance(configured, list):
        return [], [f"{kind}:config"]
    errors = [f"{kind}:config"] if len(configured) > limit else []
    feeds = []
    for index, row in enumerate(configured[:limit], 1):
        source = f"{kind}:{index}"
        try:
            feeds.append((source, model.model_validate(row)))
        except ValueError:
            errors.append(source)
    return feeds, errors


def _client() -> httpx.Client:
    return httpx.Client(
        timeout=_REQUEST_TIMEOUT, follow_redirects=False, trust_env=False,
        headers={"Accept-Encoding": "identity"},
    )


def _fetch[T](
    client: httpx.Client, url: str, parse: Callable[[bytes], T], *,
    params: dict[str, str] | None = None, headers: dict[str, str] | None = None,
) -> T | None:
    try:
        deadline = monotonic() + _RESPONSE_DEADLINE
        with client.stream("GET", url, params=params, headers=headers) as response:
            response.raise_for_status()
            if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                return None
            if int(response.headers.get("Content-Length", "0")) > _MAX_RESPONSE_BYTES:
                return None
            content = bytearray()
            for chunk in response.iter_bytes():
                if len(content) + len(chunk) > _MAX_RESPONSE_BYTES or monotonic() > deadline:
                    return None
                content.extend(chunk)
        return parse(bytes(content))
    except (httpx.HTTPError, httpx.InvalidURL, ET.ParseError, ValueError, RecursionError):
        return None


def _iso_date(value: object) -> date | None:
    if not isinstance(value, str) or len(value) != 10:
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.isoformat() == value else None


def _published_at(value: object, *, rfc2822: bool = False) -> datetime | None:
    if not isinstance(value, str) or not 0 < len(value) <= 80:
        return None
    try:
        parsed = parsedate_to_datetime(value) if rfc2822 else datetime.fromisoformat(value)
        return parsed.astimezone(UTC) if parsed.utcoffset() is not None else None
    except (ValueError, OverflowError):
        return None


def _short_text(value: object, limit: int = 300) -> str:
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())[:limit]
    return "".join(char for char in text if char.isprintable()).strip()


def _json_rows(body: bytes, key: str) -> list:
    payload = json.loads(body)
    rows = payload.get(key) if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise ValueError("Missing source records")
    return rows


def _macro_points(body: bytes, as_of: date) -> list[MacroPoint]:
    observations: dict[date, tuple[date, MacroPoint]] = {}
    for row in _json_rows(body, "observations")[:_MAX_MACRO_POINTS]:
        if not isinstance(row, dict):
            continue
        day = _iso_date(row.get("date"))
        start = _iso_date(row.get("realtime_start"))
        end = _iso_date(row.get("realtime_end"))
        if day is None or start is None or end is None or not (day <= as_of and start <= as_of <= end):
            continue
        value = row.get("value")
        if isinstance(value, bool) or not isinstance(value, (int, float, str)):
            continue
        try:
            point = MacroPoint(date=day, value=float(value), vintageDate=as_of)
        except (ValueError, OverflowError):
            continue
        previous = observations.get(day)
        if previous is None or start > previous[0]:
            observations[day] = (start, point)
    return [observations[day][1] for day in sorted(observations)]


def _gdelt_macro_points(rows: list, as_of: date) -> list[MacroPoint]:
    observations: dict[date, MacroPoint] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        day = _iso_date(row.get("date"))
        vintage = _iso_date(row.get("vintage"))
        value = row.get("value")
        if day is None or day > as_of or vintage is None or vintage > as_of or type(value) not in (int, float):
            continue
        previous = observations.get(day)
        if previous and previous.vintageDate >= vintage:
            continue
        try:
            observations[day] = MacroPoint(date=day, value=value, vintageDate=vintage)
        except (ValueError, OverflowError):
            continue
    return sorted(observations.values(), key=lambda point: point.date)


def _calendar_releases(body: bytes, start: date, end: date) -> list[CalendarRelease]:
    releases: dict[str, CalendarRelease] = {}
    for row in _json_rows(body, "release_dates")[:_MAX_RELEASES]:
        if not isinstance(row, dict):
            continue
        day = _iso_date(row.get("date"))
        release_id = row.get("release_id")
        name = _short_text(row.get("release_name"))
        if day is None or not start <= day <= end or type(release_id) is not int:
            continue
        if not 0 < release_id <= 999_999 or not name:
            continue
        id_ = f"fred:release:{release_id}:{day}"
        releases[id_] = CalendarRelease(
            id=id_, title=name, date=day, url=HttpUrl(f"{_FRED_WEB}/release?rid={release_id}"),
            source=_CALENDAR_SOURCE,
        )
    return sorted(releases.values(), key=lambda release: (release.date, release.id))


def _newest_documents(documents: list[SourceDocument]) -> list[SourceDocument]:
    unique: dict[str, SourceDocument] = {}
    for document in sorted(documents, key=lambda item: item.publishedAt, reverse=True):
        unique.setdefault(document.id, document)
        if len(unique) == _MAX_DOCUMENTS:
            break
    return list(unique.values())


def _sec_archive(cik: str, accession: str) -> str:
    return f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession.replace('-', '')}/"


def filing_available_at(day: date) -> datetime:
    # The filing date has no acceptance time, so the next New York midnight is the availability bound.
    return datetime.combine(day + timedelta(days=1), time.min, NEW_YORK).astimezone(UTC)


def _sec_documents(body: bytes, cik: str, instruments: list[str], now: datetime) -> list[SourceDocument]:
    payload = json.loads(body)
    filings = payload.get("filings") if isinstance(payload, dict) else None
    recent = filings.get("recent") if isinstance(filings, dict) else None
    if not isinstance(recent, dict):
        raise ValueError("Missing SEC recent filings")
    forms, accessions, timestamps = (recent.get(key) for key in ("form", "accessionNumber", "acceptanceDateTime"))
    if not all(isinstance(column, list) for column in (forms, accessions, timestamps)):
        raise ValueError("Missing SEC filing columns")
    primary = recent.get("primaryDocument")
    primary = primary if isinstance(primary, list) else []
    publisher = _short_text(payload.get("name"), 120) or "SEC EDGAR"
    source = f"sec:{cik}"
    documents = []
    for index, (form, accession, timestamp) in enumerate(islice(zip(forms, accessions, timestamps), _MAX_SEC_FILINGS)):
        if not isinstance(form, str) or form not in _SEC_FORMS:
            continue
        if not isinstance(accession, str) or not _SEC_ACCESSION.fullmatch(accession):
            continue
        published = _published_at(timestamp)
        if published is None or published > now:
            continue
        filename = primary[index] if index < len(primary) else None
        if not isinstance(filename, str) or not _SEC_FILENAME.fullmatch(filename):
            filename = f"{accession}-index.html"
        documents.append(SourceDocument(
            id=f"{source}:{accession}", title=f"{publisher} {form}", publisher=publisher,
            url=HttpUrl(f"{_sec_archive(cik, accession)}{filename}"), publishedAt=published,
            kind="official", source=source, instruments=instruments,
        ))
    return _newest_documents(documents)


def _gdelt_documents(rows: list, cik: str, instruments: list[str], cutoff: date) -> list[SourceDocument]:
    documents = []
    company = int(cik)
    for row in rows:
        if not isinstance(row, dict) or type(row.get("cik")) is not int or row["cik"] != company:
            continue
        form = row.get("form_type")
        accession = row.get("accession_no")
        day = _iso_date(row.get("file_date"))
        if (not isinstance(form, str) or form not in _SEC_FORMS or day is None or day > cutoff
                or not isinstance(accession, str) or not _SEC_ACCESSION.fullmatch(accession)):
            continue
        publisher = _short_text(row.get("company_name"), 120) or "SEC EDGAR"
        archive = _sec_archive(cik, accession)
        original_url = row.get("primary_doc_url")
        filename = original_url[len(archive):] if isinstance(original_url, str) and original_url.startswith(archive) else ""
        if not _SEC_FILENAME.fullmatch(filename):
            filename = f"{accession}-index.html"
        documents.append(SourceDocument(
            id=f"sec:{cik}:{accession}", title=f"{publisher} {form}", publisher=publisher,
            url=HttpUrl(f"{archive}{filename}"), publishedAt=filing_available_at(day),
            kind="official", source=f"{GDELT_FILINGS_SOURCE}{cik}", instruments=instruments,
        ))
    return _newest_documents(documents)


class _FeedTreeBuilder(ET.TreeBuilder):
    def doctype(self, name: str, pubid: str | None, system: str | None) -> None:
        raise ValueError("Feed contains a DTD")


def _atom_link(entry: ET.Element) -> str | None:
    for link in entry.iterfind(f"{_ATOM}link"):
        if link.get("rel", "alternate") == "alternate" and link.get("type", "text/html") in {
            "text/html", "application/xhtml+xml",
        }:
            return link.get("href")
    return None


def _feed_documents(body: bytes, feed: _Feed, source: str, now: datetime) -> list[SourceDocument]:
    try:
        root = ET.fromstring(body, parser=ET.XMLParser(target=_FeedTreeBuilder()))
    except LookupError:
        raise ValueError("Unsupported feed encoding") from None
    if root.tag == "rss" and (channel := root.find("channel")) is not None:
        entries = (
            (item.findtext("title"), item.findtext("link"), item.findtext("pubDate"), True)
            for item in channel.iterfind("item")
        )
    elif root.tag == f"{_ATOM}feed":
        entries = (
            (entry.findtext(f"{_ATOM}title"), _atom_link(entry), entry.findtext(f"{_ATOM}published"), False)
            for entry in root.iterfind(f"{_ATOM}entry")
        )
    else:
        raise ValueError("Unsupported feed format")

    documents = []
    for raw_title, raw_link, timestamp, rfc2822 in islice(entries, _MAX_FEED_ENTRIES):
        title = _short_text(raw_title)
        published = _published_at(timestamp, rfc2822=rfc2822)
        if not title or published is None or published > now:
            continue
        try:
            url = _source_url(raw_link, original=True)
        except ValueError:
            continue
        digest = sha256(f"{feed.name}\0{feed.url}\0{url}".encode()).hexdigest()
        documents.append(SourceDocument(
            id=f"rss:{digest}", title=title, publisher=feed.name, url=url, publishedAt=published,
            kind=feed.nature, source=source, instruments=feed.instruments,
        ))
    return _newest_documents(documents)


def _fundamentals(body: bytes, field: str, cik: str, cutoff: date) -> list[FundamentalFact]:
    payload = json.loads(body)
    if not isinstance(payload, dict) or not isinstance((units := payload.get("units")), dict):
        raise ValueError("Invalid SEC concept")
    reported = {}
    rows = units.get("USD", [])
    if not isinstance(rows, list):
        return []
    for item in rows[:20_000]:
        if not isinstance(item, dict) or item.get("form") not in _SEC_PERIODIC_FORMS:
            continue
        start, end, filed = (_iso_date(item.get(key)) for key in ("start", "end", "filed"))
        accession = item.get("accn")
        if (end is None or filed is None or not end <= filed <= cutoff or not isinstance(accession, str)
                or not _SEC_ACCESSION.fullmatch(accession)):
            continue
        pair = start, end
        if pair in reported and reported[pair].filed >= filed:
            continue
        try:
            url = f"{_sec_archive(cik, accession)}{accession}-index.htm"
            reported[pair] = FundamentalFact(field=field, title=_SEC_FACT_FIELDS[field], start=start, end=end, filed=filed,
                                             value=item.get("val"), unit="USD", url=url)
        except ValueError:
            continue
    return sorted(reported.values(), key=lambda item: (item.end, item.filed), reverse=True)[:4]


def _gdelt_fundamentals(rows: list, field: str, cik: str, cutoff: date) -> list[FundamentalFact]:
    reported: dict[date, tuple[date, FundamentalFact | None]] = {}
    for row in rows:
        if (not isinstance(row, dict) or row.get("concept") != field or row.get("taxonomy") != "us-gaap"
                or row.get("unit") != "USD" or row.get("form_type") not in _SEC_PERIODIC_FORMS):
            continue
        end = _iso_date(row.get("period_end"))
        filed = _iso_date(row.get("filed_date"))
        accession = row.get("accession_no")
        value = row.get("value")
        if (end is None or filed is None or not end <= filed <= cutoff or type(value) not in (int, float)
                or not isinstance(accession, str) or not _SEC_ACCESSION.fullmatch(accession)):
            continue
        previous = reported.get(end)
        if previous and previous[0] > filed:
            continue
        try:
            fact = FundamentalFact(field=field, title=_SEC_FACT_FIELDS[field], start=None, end=end, filed=filed,
                                   value=value, unit="USD", url=f"{_sec_archive(cik, accession)}{accession}-index.htm")
        except (ValueError, OverflowError):
            continue
        fact._via_gdelt = True
        if previous and previous[0] == filed:
            # Without period starts, conflicting same-day values for one end date cannot be disambiguated.
            if previous[1] is None or previous[1].value != fact.value:
                reported[end] = (filed, None)
        else:
            reported[end] = (filed, fact)
    return sorted((fact for _, fact in reported.values() if fact is not None), key=lambda item: item.end, reverse=True)[:4]


def _ics_releases(body: bytes, feed: _FeedLocation, source: str, now: datetime) -> list[CalendarRelease]:
    releases = {}
    today = now.astimezone(_FRED_TIMEZONE).date()
    for event in islice(Calendar.from_ical(body).walk("VEVENT"), 300):
        if str(event.get("STATUS", "")).upper() == "CANCELLED":
            continue
        start = getattr(event.get("DTSTART"), "dt", None)
        day = start.date() if isinstance(start, datetime) else start
        title = _short_text(str(event.get("SUMMARY", "")))
        uid = str(event.get("UID", ""))[:200]
        if not isinstance(day, date) or not today <= day <= today + timedelta(days=45) or not title:
            continue
        when = start if isinstance(start, datetime) and start.utcoffset() is not None else None
        try:
            url = _source_url(str(event.get("URL", "")), original=True)
        except ValueError:
            url = feed.url
        release_id = sha256(f"{source}/{uid or title}/{day}".encode()).hexdigest()
        releases[release_id] = CalendarRelease(id=release_id, title=title, date=day, scheduledAt=when,
                                               url=url, source=source, instruments=feed.instruments)
    return sorted(releases.values(), key=lambda item: (item.date, item.title))[:_MAX_RELEASES]


def _status(source: str, items: Sequence[object] | None, through: datetime | None = None) -> SourceMeta:
    if items is None:
        return SourceMeta(source=source, status="unavailable", fetchedAt=None, through=None)
    return SourceMeta(source=source, status="fresh" if items else "empty", fetchedAt=datetime.now(UTC), through=through)


def _record_documents(batch: SourceBatch, source: str, documents: list[SourceDocument] | None) -> None:
    batch.statuses.append(_status(source, documents, documents[0].publishedAt if documents else None))
    if documents:
        batch.documents.extend(documents)


@dataclass(frozen=True, repr=False)
class ResearchSources:
    _fred_key: str
    _sec_user_agent: str
    _companies: dict[str, list[str]]
    _feeds: list[tuple[str, _Feed]]
    _config_errors: list[str]
    _calendars: list[tuple[str, _FeedLocation]]
    _gdelt_key: str
    macro_vendors: tuple[str, ...]
    filing_vendors: tuple[str, ...]

    @classmethod
    def from_env(cls) -> Self:
        macro_order = vendor_order("RICHMAN_MACRO_VENDORS", ("fred", "gdelt_cloud"))
        filing_order = vendor_order("RICHMAN_FILINGS_VENDORS", ("sec_edgar", "gdelt_cloud"))
        fred_key = getenv("FRED_API_KEY", "").strip()
        sec_agent = getenv("RICHMAN_SEC_USER_AGENT", "").strip()
        raw_ciks = getenv("RICHMAN_SEC_CIKS", "").strip()
        gdelt_key = getenv("GDELT_CLOUD_API_KEY", "").strip()
        feeds, errors = _configured_feeds(getenv("RICHMAN_RESEARCH_RSS", "").strip(), "rss", _Feed, _MAX_RSS_FEEDS)
        calendars, calendar_errors = _configured_feeds(getenv("RICHMAN_RESEARCH_CALENDARS", "").strip(), "calendar", _FeedLocation, 4)
        errors.extend(calendar_errors)
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", fred_key):
            if "fred" in macro_order or (not macro_order and fred_key):
                errors.append("fred:config")
            fred_key = ""
        use_sec = not filing_order or "sec_edgar" in filing_order
        sec_invalid = bool(sec_agent) and (len(sec_agent) > 200 or not sec_agent.isascii() or not sec_agent.isprintable())
        if sec_invalid:
            sec_agent = ""
        if (use_sec and sec_agent) or "gdelt_cloud" in filing_order:
            companies, ciks_invalid = _sec_companies(raw_ciks)
        else:
            companies, ciks_invalid = {}, bool(raw_ciks) and not filing_order
        if ciks_invalid or (use_sec and sec_invalid) or ("sec_edgar" in filing_order and not sec_agent):
            errors.append("sec:config")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", gdelt_key):
            gdelt_key = ""
            if "gdelt_cloud" in macro_order:
                errors.append(f"{GDELT_MACRO_SOURCE}config")
            if "gdelt_cloud" in filing_order:
                errors.append(f"{GDELT_FILINGS_SOURCE}config")
        macro_credentials = {"fred": fred_key, "gdelt_cloud": gdelt_key}
        filing_credentials = {"sec_edgar": sec_agent, "gdelt_cloud": gdelt_key}
        macro_vendors = tuple(vendor for vendor in macro_order or ("fred",) if macro_credentials[vendor])
        filing_vendors = tuple(vendor for vendor in filing_order or ("sec_edgar",) if companies and filing_credentials[vendor])
        return cls(fred_key, sec_agent, companies, feeds, errors, calendars, gdelt_key, macro_vendors, filing_vendors)

    def _gdelt_rows(
        self, client: httpx.Client, path: str, params: dict[str, str], *,
        limit: int = 100, identity: tuple[str, str | int] | None = None,
    ) -> list | None:
        def parse(body: bytes) -> tuple[list, str | None]:
            payload = json.loads(body)
            if (not isinstance(payload, dict) or payload.get("success") is not True
                    or not isinstance((data := payload.get("data")), list)):
                raise ValueError("Invalid GDELT Cloud response")
            if identity:
                name, expected = identity
                actual = payload.get(name)
                if type(actual) is not type(expected) or actual != expected:
                    raise ValueError("Unexpected GDELT Cloud record identity")
            pagination = payload.get("pagination")
            cursor = pagination.get("next_cursor") if isinstance(pagination, dict) else None
            return data, cursor if isinstance(cursor, str) and 0 < len(cursor) <= 512 else None

        rows = []
        cursors = set()
        params = {**params, "limit": str(limit)}
        headers = {"Authorization": f"Bearer {self._gdelt_key}"}
        for _ in range(_MAX_GDELT_PAGES):
            page = _fetch(client, f"{_GDELT_API}/{path}", parse, params=params, headers=headers)
            if page is None:
                return rows or None
            data, cursor = page
            rows.extend(islice(data, limit))
            if cursor is None or cursor in cursors:
                break
            cursors.add(cursor)
            params["cursor"] = cursor
        return rows

    def _get_fred(self, client: httpx.Client, series_id: str, as_of: date) -> list[MacroPoint] | None:
        cutoff = as_of.isoformat()
        return _fetch(client, f"{_FRED_API}/series/observations", lambda body: _macro_points(body, as_of), params={
            "api_key": self._fred_key, "file_type": "json", "series_id": series_id,
            "realtime_start": cutoff, "realtime_end": cutoff, "observation_end": cutoff,
            "output_type": "1", "sort_order": "desc", "limit": str(_MAX_MACRO_POINTS),
        })

    def _get_macro(
        self, client: httpx.Client, series_id: str, as_of: date, statuses: list[SourceMeta] | None = None,
    ) -> list[MacroPoint]:
        for vendor in self.macro_vendors:
            if vendor == "fred":
                source = f"fred:{series_id}"
                points = self._get_fred(client, series_id, as_of)
            else:
                source = f"{GDELT_MACRO_SOURCE}{series_id}"
                cutoff = as_of.isoformat()
                rows = self._gdelt_rows(client, "macro/observations", {
                    "series_id": series_id, "as_of": cutoff, "date_end": cutoff,
                }, identity=("series_id", series_id))
                points = _gdelt_macro_points(rows, as_of) if rows is not None else None
            if statuses is not None:
                statuses.append(_status(source, points))
            if points:
                return points
        return []

    def macro_at(self, series_id: str, as_of: date) -> MacroSeries:
        """Read the inclusive date snapshot. Disabled or failed reads return an empty series."""
        if series_id not in _FRED_SERIES:
            raise ValueError("Unsupported macro series")
        points = None
        if self.macro_vendors:
            with _client() as client:
                points = self._get_macro(client, series_id, as_of)
        return _series(series_id, points or [])

    def fundamentals_at(self, instrument_id: str, as_of: date) -> list[FundamentalFact]:
        cik = next((cik for cik, instruments in self._companies.items() if instrument_id in instruments), None)
        if not cik or not self.filing_vendors:
            return []
        company = int(cik)
        with _client() as client:
            for vendor in self.filing_vendors:
                facts = []
                for field in _SEC_FACT_FIELDS:
                    if vendor == "sec_edgar":
                        url = f"https://data.sec.gov/api/xbrl/companyconcept/CIK{cik}/us-gaap/{field}.json"
                        rows = _fetch(client, url, lambda body: _fundamentals(body, field, cik, as_of),
                                      headers={"User-Agent": self._sec_user_agent})
                    else:
                        data = self._gdelt_rows(client, f"filings/{company}/facts", {"concept": field, "taxonomy": "us-gaap"},
                                                limit=500, identity=("cik", company))
                        rows = _gdelt_fundamentals(data, field, cik, as_of) if data else None
                    if rows:
                        facts.extend(rows)
                if facts:
                    return facts
        return []

    def _collect_fred_calendar(self, client: httpx.Client, batch: SourceBatch, today: date) -> None:
        end = today + timedelta(days=30)
        releases = _fetch(
            client, f"{_FRED_API}/releases/dates", lambda body: _calendar_releases(body, today, end), params={
                "api_key": self._fred_key, "file_type": "json", "realtime_start": today.isoformat(),
                "realtime_end": end.isoformat(), "include_release_dates_with_no_data": "true",
                "order_by": "release_date", "sort_order": "asc", "limit": str(_MAX_RELEASES),
            },
        )
        batch.statuses.append(_status(_CALENDAR_SOURCE, releases))
        if releases:
            batch.calendar.extend(releases)

    def _collect_filings(self, client: httpx.Client, batch: SourceBatch, now: datetime) -> None:
        cutoff = now.astimezone(NEW_YORK).date() - timedelta(days=1)
        for cik, instruments in self._companies.items():
            for vendor in self.filing_vendors:
                if vendor == "sec_edgar":
                    source = f"sec:{cik}"
                    documents = _fetch(
                        client, f"https://data.sec.gov/submissions/CIK{cik}.json",
                        lambda body: _sec_documents(body, cik, instruments, now),
                        headers={"User-Agent": self._sec_user_agent},
                    )
                else:
                    source = f"{GDELT_FILINGS_SOURCE}{cik}"
                    rows = self._gdelt_rows(client, "filings", {
                        "cik": str(int(cik)), "form_type": "10-K,10-Q,8-K", "date_end": cutoff.isoformat(),
                        "sort": "recent",
                    }, limit=25)
                    documents = _gdelt_documents(rows, cik, instruments, cutoff) if rows is not None else None
                _record_documents(batch, source, documents)
                if documents:
                    break

    def collect(self, now: datetime) -> SourceBatch:
        """Collect bounded official and configured sources, treating a naive cutoff as UTC."""
        batch = SourceBatch(statuses=[_status(source, None) for source in self._config_errors])
        if not (self.macro_vendors or self.filing_vendors or self._feeds or self._calendars):
            return batch
        now = now.replace(tzinfo=UTC) if now.utcoffset() is None else now.astimezone(UTC)
        with _client() as client:
            today = now.astimezone(_FRED_TIMEZONE).date()
            # Only completed FRED calendar days are safe for a day-granular vintage at an instant cutoff.
            as_of = today - timedelta(days=1)
            for series_id in _FRED_SERIES:
                if points := self._get_macro(client, series_id, as_of, batch.statuses):
                    batch.macro.append(_series(series_id, points))
            if "fred" in self.macro_vendors:
                self._collect_fred_calendar(client, batch, today)
            if self.filing_vendors:
                self._collect_filings(client, batch, now)
            for source, feed in self._feeds:
                documents = _fetch(client, str(feed.url), lambda body: _feed_documents(body, feed, source, now))
                _record_documents(batch, source, documents)
            for source, feed in self._calendars:
                releases = _fetch(client, str(feed.url), lambda body: _ics_releases(body, feed, source, now))
                batch.statuses.append(_status(source, releases).model_copy(update={"venue": feed.name}))
                if releases:
                    batch.calendar.extend(releases)
        batch.calendar.sort(key=lambda item: (item.date, item.title))
        batch.documents.sort(key=lambda item: item.publishedAt, reverse=True)
        return batch


def _series(series_id: str, observations: list[MacroPoint]) -> MacroSeries:
    title, unit = _FRED_SERIES[series_id]
    return MacroSeries(
        id=series_id, title=title, unit=unit, url=HttpUrl(f"{_FRED_WEB}/series/{series_id}"), observations=observations,
    )
