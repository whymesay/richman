import re
from datetime import UTC, date, datetime
from hashlib import sha256

from .market import NEW_YORK
from .models import Instrument
from .research_earnings_source import EarningsRecord
from .research_sources import SourceDocument, _Feed, _MU_IR, _client, _feed_documents, _fetch


_MICRON_ID = "XNAS:MU"
ISSUER_EARNINGS_INSTRUMENTS = frozenset({_MICRON_ID})
_MICRON_HOST = "investors.micron.com"
_MICRON_FEED = _Feed(url=f"https://{_MICRON_HOST}/rss/pressrelease.aspx", name="Micron Investor Relations",
                     nature="official", instruments=[_MICRON_ID])
_MONTHS = {name: number for number, name in enumerate((
    "january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december",
), 1)}
_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_QUARTERS = {"first": "Q1", "second": "Q2", "third": "Q3", "fourth": "Q4"}
_MICRON_TITLE = re.compile(
    r"Micron Technology(?:, Inc\.)? to (?:Report|Announce) (?:Fiscal )?"
    r"(?P<quarter>First|Second|Third|Fourth)[ -]Quarter(?: (?:Fiscal(?: Year)? )?(?P<fiscal_year>[0-9]{4}))?"
    r"(?: and (?:Fiscal|Full)[ -]Year(?: (?P<full_year>[0-9]{4}))?)?"
    r" (?:Financial )?Results on (?:(?P<weekday>Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday), )?"
    r"(?P<month>[A-Za-z]+) (?P<day>[0-9]{1,2}), (?P<year>[0-9]{4})",
    re.IGNORECASE,
)


def _micron_record(document: SourceDocument, instrument: Instrument) -> EarningsRecord | None:
    path = document.url.path or ""
    if (document.url.host != _MICRON_HOST or document.url.port not in (80, 443, None)
            or not _MU_IR.fullmatch(path) or not (match := _MICRON_TITLE.fullmatch(document.title))):
        return None
    month = _MONTHS.get(match["month"].lower())
    if month is None:
        return None
    try:
        day = date(int(match["year"]), month, int(match["day"]))
    except ValueError:
        return None
    weekday = match["weekday"]
    if day < document.publishedAt.astimezone(NEW_YORK).date() or (weekday and _WEEKDAYS[day.weekday()] != weekday.lower()):
        return None
    quarter_year, full_year = match["fiscal_year"], match["full_year"]
    if quarter_year and full_year and quarter_year != full_year:
        return None
    fiscal_year = int(quarter_year or full_year or "0") or None
    quarter = _QUARTERS[match["quarter"].lower()]
    canonical = f"https://{_MICRON_HOST}{path}"
    identity = f"{fiscal_year}-{quarter}" if fiscal_year is not None else sha256(path.encode()).hexdigest()
    return EarningsRecord(
        id=f"{instrument.id}/issuer/{identity}", instrumentId=instrument.id,
        symbol=instrument.symbol, date=day, confirmed=True, fiscalYear=fiscal_year,
        fiscalPeriod=quarter, currency=instrument.currency,
        source="issuer", sourceUrl=canonical, confirmationUrl=canonical,
    )


def collect_issuer_earnings(
    instruments: list[Instrument], start: date, end: date, now: datetime,
) -> tuple[list[EarningsRecord], set[str]]:
    instrument = next((item for item in instruments if item.id == _MICRON_ID and item.assetClass == "equity"), None)
    if instrument is None or start > end:
        return [], set()
    cutoff = now.replace(tzinfo=UTC) if now.utcoffset() is None else now
    with _client() as client:
        documents = _fetch(client, str(_MICRON_FEED.url), lambda body: _feed_documents(body, _MICRON_FEED, "issuer", cutoff))
    if documents is None:
        return [], set()

    records: list[EarningsRecord] = []
    for item in documents:
        row = _micron_record(item, instrument)
        if row is None:
            continue
        # A revised date can move a quarter outside the requested interval.
        if any(known.id == row.id or (known.fiscalPeriod == row.fiscalPeriod
                                     and (known.fiscalYear is None or row.fiscalYear is None)
                                     and abs((known.date - row.date).days) <= 60) for known in records):
            continue
        records.append(row)
    return sorted((row for row in records if start <= row.date <= end), key=lambda row: row.date), {_MICRON_ID}
