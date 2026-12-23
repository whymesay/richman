"""Strict, replayable observation extraction. A search hit alone has no evidentiary weight."""

import csv
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import io
import json
import math
import re
from urllib.parse import urlsplit

from .research_agent_web_fetch import public_url
from .research_models import AgentWebSource

SERIES = {
    "UNRATE": ("LNS14000000", "US unemployment rate seasonally adjusted", "%"),
    "CPIAUCSL": ("CUSR0000SA0", "US all items CPI-U seasonally adjusted", "指数点"),
    "CPILFESL": ("CUSR0000SA0L1E", "US core CPI-U seasonally adjusted", "指数点"),
    "CPIAUCNS": ("CUUR0000SA0", "US all items CPI-U unadjusted", "指数点"),
    "CPILFENS": ("CUUR0000SA0L1E", "US core CPI-U unadjusted", "指数点"),
    "DGS2": ("DGS2", "US Treasury 2 year constant maturity", "%"),
    "DGS10": ("DGS10", "US Treasury 10 year constant maturity", "%"),
    "T10Y2Y": ("T10Y2Y", "US Treasury 10 year 2 year spread", "个百分点"),
    "DTWEXBGS": ("DTWEXBGS", "US nominal broad dollar index", "指数点"),
}

# Exact host and mandate, not a TLD, popularity or search position.
PUBLISHERS = {
    "www.clevelandfed.org": {"CPIAUCSL", "CPILFESL"},
    "www.philadelphiafed.org": {"UNRATE", "CPIAUCSL", "CPILFESL"},
    "home.treasury.gov": {"DGS2", "DGS10", "T10Y2Y"},
    "www.federalreserve.gov": {"DGS2", "DGS10", "DTWEXBGS"},
}
ORIGINS = {
    "fred": ("stlouisfed.org",), "coinbase": ("coinbase.com",), "yfinance": ("yahoo.com",),
    "nasdaq": ("nasdaq.com",), "kraken": ("kraken.com",), "treasury": ("treasury.gov",),
    "gdelt_cloud": ("gdeltproject.org",),
}
CPI_FILE = "/-/media/files/webcharts/mediancpi/cpi.csv"


def trust_for(url, topic, primary):
    parts = urlsplit(public_url(url))
    host = parts.hostname
    if any(host == base or host.endswith("." + base) for base in ORIGINS.get(primary.split(":")[0], ())):
        return "same_origin"
    if topic in PUBLISHERS.get(host, ()):
        return "publisher"
    if host == "usafacts.org" and topic == "UNRATE" and parts.path.endswith("/country/united-states/"):
        return "curated"
    if ":" in topic:
        hosts = ({"www.coinbase.com", "www.kraken.com"} if topic.startswith("CRYPTO:")
                 else {"www.nasdaq.com", "www.nyse.com"})
        if host in hosts:
            return "publisher"
    return "unknown"


def _number(value):
    if isinstance(value, bool) or not re.fullmatch(r"-?\d{1,12}(?:\.\d{1,12})?", str(value)):
        raise ValueError("not_numeric")
    return float(value)


def _unique(pairs):
    if len(pairs) != len(dict(pairs)):
        raise ValueError("duplicate_key")
    return dict(pairs)


def _us_unemployment(body, day):
    text = body.decode("utf-8").replace('\\"', '"')
    if (day.day != 1 or "Bureau of Labor Statistics" not in text or "Current Population Survey" not in text
            or "Seasonally adjusted unemployment rate," not in text or "U-3" not in text):
        raise ValueError("wrong_measure")
    # Only the embedded national monthly chart, never prose, state-level rows or snippets.
    period = day.strftime("%b %Y")
    values = set()
    for row in re.findall(r'\{[^{}]{0,100}"Month year"[^{}]{0,100}\}', text):
        try:
            data = json.loads(row, object_pairs_hook=_unique)
        except json.JSONDecodeError:
            continue
        if len(data) == 2 and data.get("Month year") == period:
            for key in ("FACT__unemployment_rate", "Unemployment rate"):
                if key in data:
                    values.add(_number(data[key]))
    value, = values
    if not 0 <= value <= 100:
        raise ValueError("invalid_rate")
    return value


def extract(url, body, fmt, topic, day, unit):
    parts = urlsplit(url)
    series = SERIES.get(topic)
    if series and unit != series[2]:
        raise ValueError("wrong_unit")
    if (fmt == "html" and parts.hostname == "usafacts.org" and topic == "UNRATE"
            and parts.path.endswith("/country/united-states/")):
        return _us_unemployment(body, day)
    if fmt == "csv":
        reader = csv.DictReader(io.StringIO(body.decode("utf-8-sig")), strict=True)
        names = reader.fieldnames
        if not names or len(set(names)) != len(names):
            raise ValueError("invalid_header")
        if parts.hostname == "www.clevelandfed.org" and parts.path == CPI_FILE and topic == "CPIAUCSL":
            if names != ["date", "cpi_index", "ann_monthly_chg"] or day.day != 1:
                raise ValueError("wrong_series")
            raw, = [row["cpi_index"] for row in reader if row["date"] == day.strftime("%m/%d/%Y")]
            if not re.fullmatch(r"\d{1,5}(?:\.\d)?", raw):
                raise ValueError("precision_changed")
            return _number(raw)
        rows = reader
    elif fmt == "json":
        data = json.loads(body.decode("utf-8-sig"), object_pairs_hook=_unique)
        rows = data.get("observations") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            raise ValueError("wrong_schema")
    else:
        raise ValueError("unsupported_format")
    values = []
    for row in rows:
        if not isinstance(row, dict) or row.get("date") != day.isoformat():
            continue
        if series and row.get("series_id") == series[0] and row.get("unit") == unit:
            values.append(_number(row["value"]))
        if (not series and row.get("instrument_id") == topic and row.get("currency") == unit
                and row.get("session") == ("utc" if topic.startswith("CRYPTO:") else "regular")
                and row.get("adjustment") == "split"):
            values.append(_number(row["close"]))
    value, = values
    return value


def judgment(url, level, value, check):
    if level not in ("publisher", "curated"):
        return "unverified"
    if not math.isfinite(value):
        raise ValueError("invalid_value")
    parts = urlsplit(url)
    if (parts.hostname == "www.clevelandfed.org" and parts.path == CPI_FILE
            and check.topic == "CPIAUCSL"):
        rounded = Decimal(str(check.primaryValue)).quantize(Decimal(".1"), rounding=ROUND_HALF_UP)
        return "rounded" if rounded == Decimal(str(value)) else "conflict"
    return "matched" if abs(value - check.primaryValue) <= check.tolerance else "conflict"


def assess(url, via, document, check):
    level = trust_for(url, check.topic, check.primary)
    fmt = {"text/csv": "csv", "application/csv": "csv", "application/json": "json",
           "text/html": "html", "application/xhtml+xml": "html"}.get(document.mime)
    if not fmt and document.mime == "text/plain":
        fmt = {"json": "json", "csv": "csv"}.get(urlsplit(url).path.rpartition(".")[2].lower())
    try:
        value = extract(url, document.body, fmt, check.topic, check.sessionDate, check.unit)
        result = judgment(url, level, value, check)
    except (UnicodeError, TypeError, ValueError, KeyError, csv.Error, RecursionError):
        return AgentWebSource(url=url, via=via, trust=level, result="no_data")
    return AgentWebSource(url=url, via=via, trust=level, result=result, format=fmt, value=value,
                          digest=sha256(document.body).hexdigest())


def decision(search):
    # A credible contradiction always takes precedence over any number of matches.
    return next((item for outcome in ("conflict", "matched")
                 for item in search.candidates if item.result == outcome), None)


def valid_search(search, check):
    if len({c.url for c in search.candidates}) != len(search.candidates):
        return False
    for c in search.candidates:
        if public_url(c.url) != c.url or trust_for(c.url, check.topic, check.primary) != c.trust:
            return False
        if c.result in ("unavailable", "no_data", "blocked"):
            if c.digest or c.value is not None or c.format:
                return False
        elif (not c.digest or not c.format or c.value is None
              or judgment(c.url, c.trust, c.value, check) != c.result):
            return False
    return True


def audit_raw(db, search, check):
    if not valid_search(search, check):
        raise ValueError("web_verification")
    for source in search.candidates:
        if source.digest:
            row = db.execute("SELECT body FROM research_agent_web_raw WHERE digest=?", (source.digest,)).fetchone()
            if (not row or sha256(row[0]).hexdigest() != source.digest or
                    extract(source.url, row[0], source.format, check.topic, check.sessionDate, check.unit) != source.value):
                raise ValueError("web_observation")
