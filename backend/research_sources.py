from collections import deque
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from email.utils import parsedate_to_datetime
from hashlib import sha256
from io import StringIO
from ipaddress import ip_address
from itertools import islice
from threading import Lock
from time import monotonic
from typing import Annotated, Literal, Self
from urllib.parse import parse_qsl, urlsplit
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo
import csv
import json
import re
import zlib

import httpx
from icalendar import Calendar, Event
from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, HttpUrl, PrivateAttr, StringConstraints, field_validator

from .news_content import Story, feed_content, pending_stories
from .market import NEW_YORK
from .models import SourceMeta, UtcDatetime
from .provider_permissions import PermissionGate, response_retry_after
from .research_materials import (
    FinancialMetric, MaterialExcerpt, MaterialHTML, NoDoctype, ResearchMaterial, earnings_exhibit, earnings_outlook,
    filing_financials, memory_excerpts, prepared_remarks, remarks_pdf_url,
)
from .vendor_config import demo_data_enabled, vendor_order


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
    material: ResearchMaterial | None = None


class CalendarRelease(BaseModel):
    id: str
    title: str
    date: date
    scheduledAt: UtcDatetime | None = None
    url: HttpUrl
    source: str
    instruments: list[str] = Field(default_factory=list)


class FilingReference(BaseModel):
    field: str
    start: date | None
    end: date
    filed: date
    cik: str
    accession: str
    form: Literal["10-K", "10-Q", "10-K/A", "10-Q/A"]
    conceptUrl: HttpUrl


class FundamentalFact(FilingReference):
    title: str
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
        matches = [status for status in self.statuses if status.source in sources]
        for priority in ("fresh", "stale"):
            if selected := next((status for status in matches if status.status == priority), None):
                return selected
        return matches[0] if matches else None


_FRED_API = "https://api.stlouisfed.org/fred"
_FRED_WEB = "https://fred.stlouisfed.org"
_ALFRED_CSV = "https://alfred.stlouisfed.org/graph/alfredgraph.csv"
_FRED_TIMEZONE = ZoneInfo("America/Chicago")
_GDELT_API = "https://gdeltcloud.com/api/v2"
MACRO_VENDORS = ("fred", "gdelt_cloud")
FILING_VENDORS = ("sec_edgar", "gdelt_cloud")
GDELT_MACRO_SOURCE = "gdelt_cloud:macro:"
GDELT_FILINGS_SOURCE = "gdelt_cloud:filings:"
_MAX_GDELT_PAGES = 4
_DEFAULT_FRED_SERIES = {
    "CPIAUCSL": ("Consumer Price Index for All Urban Consumers", "Index 1982-1984=100"),
    "UNRATE": ("Unemployment Rate", "Percent"),
    "DGS10": ("10-Year Treasury Constant Maturity Rate", "Percent"),
    "DTWEXBGS": ("Nominal Broad U.S. Dollar Index", "Index Jan 2006=100"),
    "DGS2": ("2-Year Treasury Constant Maturity Rate", "Percent"),
    "T10Y2Y": ("10-Year Treasury Constant Maturity Minus 2-Year Treasury Constant Maturity", "Percentage Points"),
}
_FRED_SERIES = {
    **_DEFAULT_FRED_SERIES,
    "CPILFESL": ("CPI Less Food and Energy, Seasonally Adjusted", "Index 1982-1984=100"),
    "CPIAUCNS": ("CPI, Not Seasonally Adjusted", "Index 1982-1984=100"),
    "CPILFENS": ("CPI Less Food and Energy, Not Seasonally Adjusted", "Index 1982-1984=100"),
}
_CALENDAR_SOURCE = "fred:release-dates"
_PUBLIC_FRED_RELEASES = (
    (10, "Consumer Price Index"),
    (50, "Employment Situation"),
    (53, "Gross Domestic Product"),
    (54, "Personal Income and Outlays"),
    (180, "Unemployment Insurance Weekly Claims Report"),
)
_DEFAULT_CIKS = {"XNAS:AAPL": "320193", "XNAS:MU": "723125"}
_SEC_FORMS = {"10-K", "10-Q", "10-K/A", "10-Q/A", "8-K", "8-K/A"}
_MU_CIK = "0000723125"
_MU_IR = re.compile(r"/news/press-release/\d{4}/[A-Za-z0-9-]+/default\.aspx")
_MU_IR_TOPIC = re.compile(r"\b(memory|storage|capacity|production|fab|packaging|hbm\w*|dram|nand|ddr\w*|results for|reports? record|supply|customer\w*)\b", re.I)
_MU_RESULTS = "https://investors.micron.com/financials/quarterly-results/default.aspx"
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
_RSS_CONTENT = "{http://purl.org/rss/1.0/modules/content/}encoded"
_MAX_CONFIG_CHARS = 16_384
_MAX_RESPONSE_BYTES = 1_048_576
_MAX_FILING_BYTES = 4 * _MAX_RESPONSE_BYTES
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
_ALFRED_TIMEOUT = 18.0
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


class CalendarSubscription(_FeedLocation):
    @field_validator("url", mode="before")
    @classmethod
    def validate_url(cls, value: object) -> HttpUrl:
        return _source_url(value, original=True)

    @property
    def source(self) -> str:
        return f"calendar:{sha256(self.model_dump_json().encode()).hexdigest()}"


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


def _valid_sec_agent(agent: str) -> bool:
    return len(agent) <= 200 and agent.isascii() and agent.isprintable()


def validate_source_setting(variable: str, value: str) -> None:
    """Reject a partial or private source configuration before saving it in settings."""
    if variable == "RICHMAN_SEC_USER_AGENT":
        if _valid_sec_agent(value):
            return
    elif variable == "RICHMAN_SEC_CIKS":
        _, invalid = _sec_companies(value)
        if not invalid:
            return
    elif variable == "RICHMAN_RESEARCH_RSS":
        feeds, errors = _configured_feeds(value, "rss", _Feed, _MAX_RSS_FEEDS)
        if not errors:
            for _, feed in feeds:
                _source_url(str(feed.url), original=True)
            return
    raise ValueError("Invalid research source setting")


def _client() -> httpx.Client:
    return httpx.Client(
        timeout=_REQUEST_TIMEOUT, follow_redirects=False, trust_env=False,
        headers={"Accept-Encoding": "identity"},
    )


def _fetch[T](
    client: httpx.Client, url: str, parse: Callable[[bytes], T], *,
    params: dict[str, str] | None = None, headers: dict[str, str] | None = None,
    max_bytes: int = _MAX_RESPONSE_BYTES, timeout: float = _REQUEST_TIMEOUT, allow_gzip: bool = False,
    capability: str | None = None, permissions: PermissionGate | None = None,
) -> T | None:
    try:
        if permissions is not None and capability is not None and not permissions.allowed(capability):
            return None
        deadline = monotonic() + max(_RESPONSE_DEADLINE, timeout)
        if allow_gzip:
            headers = {**(headers or {}), "Accept-Encoding": "gzip"}
        with client.stream("GET", url, params=params, headers=headers, timeout=timeout) as response:
            if permissions is not None and capability is not None:
                if response.status_code in (401, 403, 451):
                    permissions.block(capability, response.status_code, retry_after=response_retry_after(response))
                    return None
                if response.status_code == 429:
                    permissions.block(capability, response.status_code, retry_after=response_retry_after(response))
                    return None
            response.raise_for_status()
            encoding = response.headers.get("Content-Encoding", "identity").strip().lower()
            if encoding != "identity" and not (allow_gzip and encoding == "gzip"):
                return None
            if not 0 <= int(response.headers.get("Content-Length", "0")) <= max_bytes:
                return None
            content = bytearray()
            # HTTPX's decoded iterator can allocate past the limit before it
            # yields. Bound compressed bytes and decompressed output separately.
            decoder = zlib.decompressobj(16 + zlib.MAX_WBITS) if encoding == "gzip" else None
            wire = 0
            for chunk in response.iter_raw() if decoder else response.iter_bytes():
                wire += len(chunk)
                if wire > max_bytes or monotonic() > deadline:
                    return None
                if decoder:
                    chunk = decoder.decompress(chunk, max_bytes - len(content) + 1)
                    if decoder.unconsumed_tail or decoder.unused_data:
                        return None
                if len(content) + len(chunk) > max_bytes or monotonic() > deadline:
                    return None
                content.extend(chunk)
            if decoder and not decoder.eof:
                return None
        parsed = parse(bytes(content))
        if permissions is not None and capability is not None:
            permissions.success(capability)
        return parsed
    except (httpx.HTTPError, httpx.InvalidURL, httpx.StreamError, csv.Error, ET.ParseError, ValueError, RecursionError, zlib.error):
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


def _fred_rows(body: bytes, as_of: date) -> Iterator[tuple[date, date, str]]:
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
        yield day, start, str(value)


def _macro_points(body: bytes, as_of: date) -> list[MacroPoint]:
    observations: dict[date, tuple[date, MacroPoint]] = {}
    for day, start, value in _fred_rows(body, as_of):
        try:
            point = MacroPoint(date=day, value=float(value), vintageDate=as_of)
        except (ValueError, OverflowError):
            continue
        previous = observations.get(day)
        if previous is None or start > previous[0]:
            observations[day] = (start, point)
    return [observations[day][1] for day in sorted(observations)]


def _alfred_rows(body: bytes, series_id: str, as_of: date) -> Iterator[tuple[date, date, str]]:
    rows = csv.reader(StringIO(body.decode("utf-8-sig")))
    if next(rows, None) != ["observation_date", f"{series_id}_{as_of:%Y%m%d}"]:
        raise ValueError("Unexpected ALFRED series or vintage")
    for row in deque(rows, maxlen=_MAX_MACRO_POINTS):
        if len(row) != 2 or (day := _iso_date(row[0])) is None or day > as_of:
            continue
        yield day, as_of, row[1]


def _alfred_csv_points(body: bytes, series_id: str, as_of: date) -> list[MacroPoint]:
    observations: dict[date, MacroPoint] = {}
    for day, _, value in _alfred_rows(body, series_id, as_of):
        try:
            observations[day] = MacroPoint(date=day, value=float(value), vintageDate=as_of)
        except (ValueError, OverflowError):
            continue
    return [observations[day] for day in sorted(observations)]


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


def _calendar_releases(
    rows: Iterable[object], start: date, end: date, *, source: str = _CALENDAR_SOURCE,
) -> list[CalendarRelease]:
    releases: dict[str, CalendarRelease] = {}
    for row in islice(rows, _MAX_RELEASES):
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
            source=source,
        )
    return sorted(releases.values(), key=lambda release: (release.date, release.id))


def _newest_documents(documents: list[SourceDocument]) -> list[SourceDocument]:
    if (pending := pending_stories.get()) is not None:
        pending.extend(Story(str(doc.url), doc.title, doc.publisher, doc.source, doc.publishedAt, tuple(doc.instruments),
                             nature=doc.kind) for doc in documents if doc.id.startswith("sec:"))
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
    primary, dates, filed_dates, items = (recent.get(key) for key in ("primaryDocument", "reportDate", "filingDate", "items"))

    def at(column, index):
        return column[index] if isinstance(column, list) and index < len(column) else None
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
        filename = at(primary, index)
        if not isinstance(filename, str) or not _SEC_FILENAME.fullmatch(filename):
            filename = f"{accession}-index.html"
        report_date = _iso_date(at(dates, index))
        title = f"{publisher} {report_date} {form}" if report_date else f"{publisher} {form}"
        if form in ("8-K", "8-K/A") and "2.02" in str(at(items, index)).split(","):
            title += " 业绩公告"
        material = ResearchMaterial(accession=accession, form=form, filed=_iso_date(at(filed_dates, index)), reportDate=report_date)
        documents.append(SourceDocument(
            id=f"{source}:{accession}", title=title, publisher=publisher, material=material,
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
        items = row.get("items")
        title = f"{publisher} {form}"
        if form in ("8-K", "8-K/A") and isinstance(items, list) and "2.02" in items:
            title += " 业绩公告"
        documents.append(SourceDocument(
            id=f"sec:{cik}:{accession}", title=title, publisher=publisher,
            url=HttpUrl(f"{archive}{filename}"), publishedAt=filing_available_at(day),
            kind="official", source=f"{GDELT_FILINGS_SOURCE}{cik}", instruments=instruments,
            material=ResearchMaterial(accession=accession, form=form, filed=day),
        ))
    return _newest_documents(documents)



@dataclass
class _FilingMetrics:
    lock: Lock = field(default_factory=Lock)
    identity: tuple[str, date, str] | None = None
    checked: datetime | None = None
    metrics: list[FinancialMetric] = field(default_factory=list)


def _read_statement(client: httpx.Client, documents: list[SourceDocument], headers: dict[str, str],
                    cik: str, now: datetime, cache: _FilingMetrics, permissions: PermissionGate) -> None:
    # Only use primary documents built from validated SEC submission metadata.
    # Keep the original MU refresh cadence, including same-URL corrections.
    legacy = cik == _MU_CIK
    report = next((doc for doc in documents if (meta := doc.material) and meta.reportDate
                   and meta.form in ("10-Q", "10-K", "10-Q/A", "10-K/A")
                   and (legacy or now - timedelta(days=7) <= doc.publishedAt <= now
                        and meta.filed and meta.reportDate <= meta.filed <= now.date())
                   and not str(doc.url).endswith("-index.html")), None)
    if not report:
        return
    url, material = str(report.url), report.material
    identity = (url, material.reportDate, material.form)
    with cache.lock:
        interval = timedelta(hours=6) if cache.metrics else timedelta(minutes=10)
        if (not legacy and cache.identity == identity and cache.checked is not None
                and timedelta(0) <= now - cache.checked < interval):
            material.financials = [metric.model_copy() for metric in cache.metrics]
            return
        metrics = _fetch(
            client, url, lambda body: filing_financials(body, url, material.reportDate,
                annual=material.form in ("10-K", "10-K/A"), expected_cik=None if legacy else cik),
            headers=headers, max_bytes=_MAX_FILING_BYTES, capability="sec_statement", permissions=permissions,
        )
        cache.identity, cache.checked, cache.metrics = identity, now, metrics or []
        material.financials = [metric.model_copy() for metric in cache.metrics]


def _collect_mu_outlook(client: httpx.Client, documents: list[SourceDocument], headers: dict[str, str]) -> None:
    release = next((doc for doc in documents if doc.title.endswith(" 业绩公告")), None)
    if release is not None and release.material is not None:
        directory = str(release.url).rsplit("/", 1)[0]
        index = f"{directory}/{release.material.accession}-index.htm"
        exhibit = _fetch(client, index, lambda body: earnings_exhibit(body, directory), headers=headers)
        if exhibit:
            result = _fetch(client, exhibit, lambda body: earnings_outlook(body, exhibit), headers=headers)
            if result:
                release.material.outlook, release.material.excerpts = result
                if result[0] is not None and (quarter := result[0].comparisonPeriod):
                    pdf = _fetch(client, _MU_RESULTS, lambda body: remarks_pdf_url(body, quarter))
                    if pdf and (reasons := _fetch(client, pdf, lambda body: prepared_remarks(body, pdf))):
                        release.material.excerpts.extend(reasons)


def _atom_link(entry: ET.Element) -> str | None:
    for link in entry.iterfind(f"{_ATOM}link"):
        if link.get("rel", "alternate") == "alternate" and link.get("type", "text/html") in {
            "text/html", "application/xhtml+xml",
        }:
            return link.get("href")
    return None


def _feed_material(entry: ET.Element, feed: _Feed, *, atom: bool) -> ResearchMaterial | None:
    tags = (f"{_ATOM}content", f"{_ATOM}summary") if atom else (_RSS_CONTENT, "description")
    excerpts = []
    for tag in tags:
        element = entry.find(tag)
        if element is None or element.get("src"):
            continue
        html = ET.tostring(element, encoding="unicode", method="html") if len(element) else element.text or ""
        lines = MaterialHTML(html).lines()
        if lines:
            excerpts.append(MaterialExcerpt(label="订阅摘录", text=" ".join(lines)[:850]))
            if feed.nature == "official" and "XNAS:MU" in feed.instruments:
                excerpts.extend(memory_excerpts(lines))
            break
    source = entry.find(f"{_ATOM}source" if atom else "source")
    name, url = None, None
    if source is not None:
        name = _short_text(source.findtext(f"{_ATOM}title") if atom else source.text, 120) or None
        link = _atom_link(source) if atom else source.get("url")
        if link:
            try:
                url = _source_url(link, original=True)
            except ValueError:
                pass
    if not (excerpts or name or url) and feed.nature == "official":
        return None
    return ResearchMaterial(excerpts=excerpts, reportedFrom=name, reportedFromUrl=url)


def _collect_mu_ir(client: httpx.Client, documents: list[SourceDocument]) -> None:
    relevant = (document for document in documents if document.kind == "official" and "XNAS:MU" in document.instruments
                and document.url.host == "investors.micron.com" and document.url.port in (80, 443, None)
                and _MU_IR.fullmatch(document.url.path or "") and _MU_IR_TOPIC.search(document.title))
    for document in islice(relevant, 4):
        url = f"https://investors.micron.com{document.url.path}"
        excerpts = _fetch(client, url, lambda body: memory_excerpts(MaterialHTML(body.decode("utf-8", errors="replace"),
                                                                                 body_class="evergreen-news-body").lines()))
        if excerpts:
            material = document.material or ResearchMaterial()
            material.excerpts = [*material.excerpts[:1], *(item.model_copy(update={"url": HttpUrl(url)}) for item in excerpts)]
            document.material = material


def _feed_documents(body: bytes, feed: _Feed, source: str, now: datetime) -> list[SourceDocument]:
    try:
        root = ET.fromstring(body, parser=ET.XMLParser(target=NoDoctype()))
    except LookupError:
        raise ValueError("Unsupported feed encoding") from None
    if root.tag == "rss" and (channel := root.find("channel")) is not None:
        entries, atom = channel.iterfind("item"), False
    elif root.tag == f"{_ATOM}feed":
        entries, atom = root.iterfind(f"{_ATOM}entry"), True
    else:
        raise ValueError("Unsupported feed format")

    documents = []
    for entry in islice(entries, _MAX_FEED_ENTRIES):
        title = _short_text(entry.findtext(f"{_ATOM}title" if atom else "title"))
        raw_link = _atom_link(entry) if atom else entry.findtext("link")
        timestamp = entry.findtext(f"{_ATOM}published" if atom else "pubDate")
        published = _published_at(timestamp, rfc2822=not atom)
        if not title or published is None or published > now:
            continue
        try:
            url = _source_url(raw_link, original=True)
        except ValueError:
            continue
        if (pending := pending_stories.get()) is not None:
            pending.append(Story(str(url), title, feed.name, source, published, tuple(feed.instruments),
                                 feed_content(entry, atom), feed.nature))
        digest = sha256(f"{feed.name}\0{feed.url}\0{url}".encode()).hexdigest()
        documents.append(SourceDocument(
            id=f"rss:{digest}", title=title, publisher=feed.name, url=url, publishedAt=published,
            kind=feed.nature, source=source, instruments=feed.instruments,
            material=_feed_material(entry, feed, atom=atom),
        ))
    return _newest_documents(documents)


def _sec_concept_url(field: str, cik: str) -> str:
    return f"https://data.sec.gov/api/xbrl/companyconcept/CIK{cik}/us-gaap/{field}.json"


def _fundamentals(
    body: bytes, field: str, cik: str, cutoff: date, *, period_start: date | None = None, period_end: date | None = None,
) -> list[FundamentalFact]:
    payload = json.loads(body)
    if not isinstance(payload, dict) or not isinstance((units := payload.get("units")), dict):
        raise ValueError("Invalid SEC concept")
    reported = {}
    rows = units.get("USD", [])
    if not isinstance(rows, list):
        return []
    concept_url = _sec_concept_url(field, cik)
    for item in rows[:20_000]:
        if not isinstance(item, dict) or (form := item.get("form")) not in _SEC_PERIODIC_FORMS:
            continue
        start, end, filed = (_iso_date(item.get(key)) for key in ("start", "end", "filed"))
        accession = item.get("accn")
        if (end is None or filed is None or not end <= filed <= cutoff or not isinstance(accession, str)
                or not _SEC_ACCESSION.fullmatch(accession)):
            continue
        if item.get("start") is not None and (start is None or start > end):
            continue
        if (period_start is not None and period_start != start) or (period_end is not None and period_end != end):
            continue
        pair = start, end
        if pair in reported and reported[pair].filed >= filed:
            continue
        try:
            url = f"{_sec_archive(cik, accession)}{accession}-index.htm"
            reported[pair] = FundamentalFact(
                field=field, title=_SEC_FACT_FIELDS[field], start=start, end=end, filed=filed,
                cik=cik, accession=accession, form=form, conceptUrl=concept_url, value=item.get("val"), unit="USD", url=url,
            )
        except ValueError:
            continue
    return sorted(reported.values(), key=lambda item: (item.end, item.filed), reverse=True)[:4]


def _gdelt_fundamentals(
    rows: list, field: str, cik: str, cutoff: date, *, period_end: date | None = None,
) -> list[FundamentalFact]:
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
        if period_end is not None and period_end != end:
            continue
        previous = reported.get(end)
        if previous and previous[0] > filed:
            continue
        try:
            fact = FundamentalFact(
                field=field, title=_SEC_FACT_FIELDS[field], start=None, end=end, filed=filed,
                cik=cik, accession=accession, form=row["form_type"], conceptUrl=_sec_concept_url(field, cik),
                value=value, unit="USD", url=f"{_sec_archive(cik, accession)}{accession}-index.htm",
            )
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


def _ics_events(
    body: bytes, first: date, last: date, *, limit: int = 300,
) -> Iterator[tuple[Event, date, datetime | None, str]]:
    for event in islice(Calendar.from_ical(body).walk("VEVENT"), limit):
        start = getattr(event.get("DTSTART"), "dt", None)
        day = start.date() if isinstance(start, datetime) else start
        title = _short_text(str(event.get("SUMMARY", "")))
        if not isinstance(day, date) or not first <= day <= last or not title:
            continue
        when = start if isinstance(start, datetime) and start.utcoffset() is not None else None
        yield event, day, when, title


def _ics_releases(body: bytes, feed: _FeedLocation, source: str, now: datetime) -> list[CalendarRelease]:
    releases = {}
    today = now.astimezone(_FRED_TIMEZONE).date()
    for event, day, when, title in _ics_events(body, today, today + timedelta(days=45)):
        if str(event.get("STATUS", "")).upper() == "CANCELLED":
            continue
        uid = str(event.get("UID", ""))[:200]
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


@dataclass
class _ReportSeries:
    # One slot per catalog series and configured sources instance, bounded even under concurrent tasks.
    lock: Lock = field(default_factory=Lock)
    as_of: date | None = None
    collected: datetime | None = None
    series: MacroSeries | None = None
    status: SourceMeta | None = None


@dataclass(frozen=True, repr=False)
class ResearchSources:
    _fred_key: str
    _sec_user_agent: str
    _companies: dict[str, list[str]]
    _feeds: list[tuple[str, _Feed]]
    _config_errors: list[str]
    _calendars: Callable[[], Sequence[CalendarSubscription]] | None
    _gdelt_key: str
    macro_vendors: tuple[str, ...]
    filing_vendors: tuple[str, ...]
    # A catalog lookup is permitted only for a user-initiated company sync
    # when no explicit CIK map was supplied. Keep scheduled downloads unchanged.
    _default_sec_map: bool = False
    _report_cache: dict[str, _ReportSeries] = field(
        default_factory=lambda: {key: _ReportSeries() for key in _DEFAULT_FRED_SERIES}, init=False, compare=False,
    )
    _filing_cache: dict[str, _FilingMetrics] = field(default_factory=dict, init=False, compare=False)
    _permissions: PermissionGate = field(default_factory=PermissionGate, init=False, compare=False, repr=False)

    @property
    def has_rss_feeds(self) -> bool:
        return bool(self._feeds)

    @classmethod
    def from_settings(
        cls, *, fred_key: str = "", gdelt_key: str = "",
        calendars: Callable[[], Sequence[CalendarSubscription]] | None = None,
        macro_order: tuple[str, ...] = (), filing_order: tuple[str, ...] = (),
        config: Mapping[str, str],
    ) -> Self:
        macro_order = macro_order or vendor_order("RICHMAN_MACRO_VENDORS", MACRO_VENDORS)
        public_fred = not demo_data_enabled()
        filing_order = filing_order or vendor_order("RICHMAN_FILINGS_VENDORS", FILING_VENDORS)
        fred_key = fred_key.strip()
        sec_agent = config.get("RICHMAN_SEC_USER_AGENT", "").strip()
        raw_ciks = config.get("RICHMAN_SEC_CIKS", "").strip()
        gdelt_key = gdelt_key.strip()
        feeds, errors = _configured_feeds(config.get("RICHMAN_RESEARCH_RSS", "").strip(), "rss", _Feed, _MAX_RSS_FEEDS)
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", fred_key):
            if ("fred" in macro_order and (fred_key or not public_fred)) or (not macro_order and fred_key):
                errors.append("fred:config")
            fred_key = ""
        use_sec = not filing_order or "sec_edgar" in filing_order
        sec_invalid = bool(sec_agent) and not _valid_sec_agent(sec_agent)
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
        macro_enabled = {"fred": bool(fred_key) or public_fred, "gdelt_cloud": bool(gdelt_key)}
        filing_credentials = {"sec_edgar": sec_agent, "gdelt_cloud": gdelt_key}
        macro_vendors = tuple(vendor for vendor in macro_order or ("fred",) if macro_enabled[vendor])
        filing_vendors = tuple(vendor for vendor in filing_order or ("sec_edgar",) if companies and filing_credentials[vendor])
        return cls(fred_key, sec_agent, companies, feeds, errors, calendars, gdelt_key, macro_vendors, filing_vendors,
                   _default_sec_map=not raw_ciks)

    def _gdelt_rows(
        self, client: httpx.Client, path: str, params: dict[str, str], *,
        limit: int = 100, identity: tuple[str, str | int] | None = None,
    ) -> tuple[list, bool] | None:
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
            if cursor is not None and (not isinstance(cursor, str) or not 0 < len(cursor) <= 512):
                raise ValueError("Invalid GDELT Cloud cursor")
            return data, cursor

        rows = []
        cursors = set()
        params = {**params, "limit": str(limit)}
        headers = {"Authorization": f"Bearer {self._gdelt_key}"}
        for _ in range(_MAX_GDELT_PAGES):
            capability_id = params.get("series_id") or params.get("cik") or "default"
            page = _fetch(client, f"{_GDELT_API}/{path}", parse, params=params, headers=headers,
                          capability=f"gdelt:{path.split('/', 1)[0]}:{capability_id}", permissions=self._permissions)
            if page is None:
                return (rows, False) if rows else None
            data, cursor = page
            rows.extend(islice(data, limit))
            if cursor is None:
                break
            if cursor in cursors:
                return rows, False
            cursors.add(cursor)
            params["cursor"] = cursor
        return rows, True

    def _fred_snapshot[T](
        self, client: httpx.Client, series_id: str, as_of: date, parse: Callable[[bytes], T],
    ) -> T | None:
        cutoff = as_of.isoformat()
        if not self._fred_key:
            return _fetch(client, _ALFRED_CSV, parse, params={
                "id": series_id, "vintage_date": cutoff, "coed": cutoff,
            }, timeout=_ALFRED_TIMEOUT)
        return _fetch(client, f"{_FRED_API}/series/observations", parse, params={
            "api_key": self._fred_key, "file_type": "json", "series_id": series_id,
            "realtime_start": cutoff, "realtime_end": cutoff, "observation_end": cutoff,
            "output_type": "1", "sort_order": "desc", "limit": str(_MAX_MACRO_POINTS),
        }, capability=f"fred:observations:{series_id}", permissions=self._permissions)

    def _get_fred(self, client: httpx.Client, series_id: str, as_of: date) -> list[MacroPoint] | None:
        return self._fred_snapshot(client, series_id, as_of, lambda body: (
            _macro_points(body, as_of) if self._fred_key else _alfred_csv_points(body, series_id, as_of)
        ))

    def cpi_vintage_at(
        self, client: httpx.Client, series_id: str, as_of: date,
    ) -> tuple[dict[date, Decimal], str] | None:
        """Exact levels and response fingerprint from a single day-level vintage, never latest."""
        if series_id not in {"CPIAUCSL", "CPILFESL", "CPIAUCNS", "CPILFENS"}:
            raise ValueError("Unsupported CPI series")

        def parse(body: bytes):
            levels = {}
            rows = _fred_rows(body, as_of) if self._fred_key else _alfred_rows(body, series_id, as_of)
            for day, _, raw in rows:
                if not re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]{1,15})?", raw) or Decimal(raw) <= 0:
                    continue
                if day in levels and levels[day] != Decimal(raw):
                    raise ValueError("Conflicting vintage")
                levels[day] = Decimal(raw)
            return levels, sha256(body).hexdigest()

        return self._fred_snapshot(client, series_id, as_of, parse)

    def _get_macro(
        self, client: httpx.Client, series_id: str, as_of: date, statuses: list[SourceMeta] | None = None,
    ) -> list[MacroPoint]:
        partial: tuple[str, list[MacroPoint]] | None = None
        for vendor in self.macro_vendors:
            complete = True
            if vendor == "fred":
                source = f"fred:{series_id}"
                points = self._get_fred(client, series_id, as_of)
            else:
                source = f"{GDELT_MACRO_SOURCE}{series_id}"
                cutoff = as_of.isoformat()
                result = self._gdelt_rows(client, "macro/observations", {
                    "series_id": series_id, "as_of": cutoff, "date_end": cutoff,
                }, identity=("series_id", series_id))
                points = None
                if result is not None:
                    rows, complete = result
                    points = _gdelt_macro_points(rows, as_of)
            status = _status(source, points)
            if not complete:
                if points:
                    partial = source, points
                status = status.model_copy(update={"status": "unavailable"})
            if statuses is not None:
                statuses.append(status)
            if complete and points:
                return points
        if partial:
            source, points = partial
            if statuses is not None:
                index = next(index for index, status in enumerate(statuses) if status.source == source)
                statuses[index] = statuses[index].model_copy(update={"status": "stale"})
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

    def fundamentals_at(
        self, instrument_id: str, as_of: date, *, period_start: date | None = None, period_end: date | None = None,
    ) -> list[FundamentalFact]:
        cik = next((cik for cik, instruments in self._companies.items() if instrument_id in instruments), None)
        if not cik or not self.filing_vendors:
            return []
        company = int(cik)
        with _client() as client:
            for vendor in self.filing_vendors:
                facts = []
                for concept in _SEC_FACT_FIELDS:
                    if vendor == "sec_edgar":
                        url = _sec_concept_url(concept, cik)
                        rows = _fetch(client, url, lambda body: _fundamentals(
                            body, concept, cik, as_of, period_start=period_start, period_end=period_end),
                                      headers={"User-Agent": self._sec_user_agent})
                    elif period_start is None:
                        result = self._gdelt_rows(client, f"filings/{company}/facts", {"concept": concept, "taxonomy": "us-gaap"},
                                                  limit=500, identity=("cik", company))
                        rows = _gdelt_fundamentals(result[0], concept, cik, as_of, period_end=period_end) if result and result[1] else None
                    else:
                        continue
                    if rows:
                        facts.extend(rows)
                if facts:
                    return facts
        return []

    def _collect_fred_calendar(self, client: httpx.Client, batch: SourceBatch, today: date) -> None:
        end = today + timedelta(days=30)
        releases = _fetch(
            client, f"{_FRED_API}/releases/dates",
            lambda body: _calendar_releases(_json_rows(body, "release_dates"), today, end),
            params={
                "api_key": self._fred_key, "file_type": "json", "realtime_start": today.isoformat(),
                "realtime_end": end.isoformat(), "include_release_dates_with_no_data": "true",
                "order_by": "release_date", "sort_order": "asc", "limit": str(_MAX_RELEASES),
            }, capability="fred:release_dates", permissions=self._permissions,
        )
        batch.statuses.append(_status(_CALENDAR_SOURCE, releases))
        if releases:
            batch.calendar.extend(releases)

    def _collect_public_fred_calendar(self, client: httpx.Client, batch: SourceBatch, today: date) -> None:
        end = today + timedelta(days=45)
        for release_id, title in _PUBLIC_FRED_RELEASES:
            source = f"calendar:fred:{release_id}"
            events = _fetch(client, f"{_FRED_WEB}/releases/calendar", lambda body: _json_rows(body, "events"), params={
                "rdc": "1", "rid": str(release_id), "vs": today.isoformat(), "ve": end.isoformat(),
            })
            releases = None
            if events is not None:
                releases = _calendar_releases(
                    ({"release_id": release_id, "release_name": title, "date": event.get("start")}
                     for event in events if isinstance(event, dict)), today, end, source=source,
                )
            batch.statuses.append(_status(source, releases).model_copy(update={"venue": f"FRED · {title}"}))
            if releases:
                batch.calendar.extend(releases)

    def _collect_filings(self, client: httpx.Client, batch: SourceBatch, now: datetime, *, statements: bool) -> None:
        cutoff = now.astimezone(NEW_YORK).date() - timedelta(days=1)
        for cik, instruments in self._companies.items():
            partial = []
            for vendor in self.filing_vendors:
                if vendor == "sec_edgar":
                    source = f"sec:{cik}"
                    headers = {"User-Agent": self._sec_user_agent}
                    documents = _fetch(
                        client, f"https://data.sec.gov/submissions/CIK{cik}.json",
                        lambda body: _sec_documents(body, cik, instruments, now), headers=headers,
                    )
                    if documents and (cik == _MU_CIK or statements):
                        cache = self._filing_cache.setdefault(cik, _FilingMetrics())
                        _read_statement(client, documents, headers, cik, now, cache, self._permissions)
                        if cik == _MU_CIK:
                            _collect_mu_outlook(client, documents, headers)
                else:
                    source = f"{GDELT_FILINGS_SOURCE}{cik}"
                    result = self._gdelt_rows(client, "filings", {
                        "cik": str(int(cik)), "form_type": "10-K,10-K/A,10-Q,10-Q/A,8-K,8-K/A",
                        "date_end": cutoff.isoformat(), "sort": "recent",
                    }, limit=25)
                    documents = _gdelt_documents(result[0], cik, instruments, cutoff) if result is not None else None
                    if result is not None and not result[1]:
                        partial = documents or []
                        documents = None
                _record_documents(batch, source, documents)
                if documents:
                    break
            else:
                if partial:
                    index = next(index for index, status in enumerate(batch.statuses) if status.source == partial[0].source)
                    batch.statuses[index] = _status(partial[0].source, partial, partial[0].publishedAt).model_copy(update={"status": "stale"})
                    batch.documents.extend(partial)

    def _report_series(self, client: httpx.Client, series_id: str, as_of: date,
                       now: datetime) -> tuple[MacroSeries | None, list[SourceMeta]]:
        slot = self._report_cache[series_id]
        with slot.lock:
            if (slot.as_of == as_of and slot.collected is not None and slot.series and slot.status
                    and timedelta(0) <= now - slot.collected < timedelta(hours=6)):
                return slot.series.model_copy(deep=True), [slot.status.model_copy()]
            statuses = []
            points = self._get_macro(client, series_id, as_of, statuses)
            series = _series(series_id, points) if points else None
            # Recheck failovers and partial results on the next collection. Explicit historical
            # lookups and event verification have their own cutoffs and bypass this cache.
            if series and len(self.macro_vendors) == 1 and len(statuses) == 1 and statuses[0].status == "fresh":
                slot.as_of, slot.collected = as_of, now
                slot.series, slot.status = series.model_copy(deep=True), statuses[0].model_copy()
            return series, statuses

    def collect(self, now: datetime, *, statements: bool = False) -> SourceBatch:
        """Collect bounded official and configured sources, treating a naive cutoff as UTC."""
        batch = SourceBatch(statuses=[_status(source, None) for source in self._config_errors])
        calendars = self._calendars() if self._calendars else ()
        if not (self.macro_vendors or self._fred_key or self.filing_vendors or self._feeds or calendars):
            return batch
        now = now.replace(tzinfo=UTC) if now.utcoffset() is None else now.astimezone(UTC)
        with _client() as client:
            today = now.astimezone(_FRED_TIMEZONE).date()
            # Only completed FRED calendar days are safe for a day-granular vintage at an instant cutoff.
            as_of = today - timedelta(days=1)
            def collect_series(key):
                return self._report_series(client, key, as_of, now)

            if self.macro_vendors == ("fred",) and not self._fred_key:
                # Public exports may be slow. Bound the fan-out and preserve catalog order.
                with ThreadPoolExecutor(max_workers=3) as pool:
                    results = list(pool.map(collect_series, _DEFAULT_FRED_SERIES))
            else:
                results = map(collect_series, _DEFAULT_FRED_SERIES)
            for series, statuses in results:
                batch.statuses.extend(statuses)
                if series:
                    batch.macro.append(series)
            if self._fred_key:
                self._collect_fred_calendar(client, batch, today)
            elif "fred" in self.macro_vendors:
                self._collect_public_fred_calendar(client, batch, today)
            if self.filing_vendors:
                self._collect_filings(client, batch, now, statements=statements)
            for source, feed in self._feeds:
                documents = _fetch(client, str(feed.url), lambda body: _feed_documents(body, feed, source, now))
                if documents:
                    _collect_mu_ir(client, documents)
                _record_documents(batch, source, documents)
            for feed in calendars:
                source = feed.source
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
