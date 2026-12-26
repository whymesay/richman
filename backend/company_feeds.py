"""Public inputs only. No portfolio fields, personal sources, model text or arbitrary URLs."""

import re
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from math import isfinite
from uuid import uuid4

from yfinance.data import YfData

from . import company_forecast as forecast
from .company_financials import Filing, sec_identity, sync
from .company_records import Citation
from .market_vendors import EQUITY_VENDORS, NEWS_VENDORS
from .models import Instrument
from .quote_vendors import FEED_ERRORS, _yahoo_ticker, yahoo_news
from .research_profit import ISSUERS
from .research_public import _Meter, _QuotaReached, quarter_key, refresh_feed
from .research_quarters import quarter_series
from .research_radar_store import data_left, policy
from .research_sources import _iso_date
from .vendor_config import vendor_order

_TAGS = {
    "TotalRevenue": "revenue", "OperatingRevenue": "sales", "GrossProfit": "gross", "OperatingIncome": "operating",
    "NetIncome": "net", "DilutedEPS": "eps", "OperatingCashFlow": "cash",
    "CapitalExpenditure": "capex", "TotalAssets": "assets", "TotalLiabilitiesNetMinorityInterest": "liabilities",
}
_PERIODS = {"annual": ("12M", "annual"), "quarterly": ("3M", "quarter")}


def yahoo_statements(raw: dict, symbol: str, now: datetime) -> list[Filing]:
    series = raw.get("timeseries") if isinstance(raw, dict) else None
    if not isinstance(series, dict) or not isinstance(series.get("result"), list) or series.get("error"):
        return []
    groups = defaultdict(lambda: defaultdict(set))
    for record in series["result"][:60]:
        if not isinstance(record, dict) or not isinstance(record.get("meta"), dict):
            continue
        if record["meta"].get("symbol") != [symbol]:
            continue
        for prefix, (duration, period) in _PERIODS.items():
            for tag, key in _TAGS.items():
                data = record.get(prefix + tag)
                if not isinstance(data, list):
                    continue
                for item in data[:100]:
                    if (not isinstance(item, dict) or item.get("periodType") != duration
                            or item.get("currencyCode") != "USD" or not isinstance(item.get("reportedValue"), dict)):
                        continue
                    end = _iso_date(item.get("asOfDate"))
                    amount = item["reportedValue"].get("raw")
                    if (end is None or end >= now.date() or type(amount) not in (int, float)
                            or not abs(amount) < 1e16):
                        continue
                    if key == "capex":
                        amount = abs(amount)
                    groups[(period, end)][key].add(amount if key == "eps" else amount / 1e6)
    result = []
    for (period, end), row in groups.items():
        values = {k: next(iter(v)) for k, v in row.items() if len(v) == 1}
        sales = values.pop("sales", None)
        operating_only = "revenue" not in row and sales is not None
        if operating_only:
            values["revenue"] = sales
        if values.get("revenue", 0) <= 0:
            continue
        try:
            result.append(Filing(period=period, end=end, filed=now.date(), filedKnown=False, observed=now,
                                 source="yahoo", reference="Yahoo Finance · 标准化报表",
                                 revenueBasis="operating" if operating_only else "total",
                                 url=f"https://finance.yahoo.com/quote/{symbol}/financials/", **values))
        except ValueError:
            continue
    return result


def _financials(symbol: str, now: datetime):
    raw = YfData().get_raw_json(
        f"https://query2.finance.yahoo.com/ws/fundamentals-timeseries/v1/finance/timeseries/{symbol}",
        params={"symbol": symbol, "type": ",".join(p + tag for p in _PERIODS for tag in _TAGS),
                "period1": int((now - timedelta(days=365*6)).timestamp()), "period2": int(now.timestamp())},
        timeout=8,
    )
    return yahoo_statements(raw, symbol, now)


def _overview(symbol: str, now: datetime) -> list[Citation | forecast.Forecast]:
    raw = YfData().get_raw_json(f"https://query2.finance.yahoo.com/v10/finance/quoteSummary/{symbol}",
                               params={"modules": "assetProfile,price,defaultKeyStatistics,financialData,earningsTrend", "formatted": "false"}, timeout=8)
    row = raw["quoteSummary"]["result"][0]
    price = row["price"]
    if price["symbol"] != symbol or price["quoteType"] != "EQUITY":
        return []
    url = f"https://finance.yahoo.com/quote/{symbol}/"
    usd = price.get("currency") == "USD" and (row.get("financialData") or {}).get("financialCurrency") == "USD"
    items = forecast.estimates(row, url + "analysis/", now.date()) if usd else []
    profile = row.get("assetProfile") or {}
    summary = profile.get("longBusinessSummary")
    if isinstance(summary, str) and summary.strip():
        items.append(Citation(id="profile", title=str(profile.get("industry") or "公司业务")[:100],
                              detail=summary[:1600], date=now.date(), url=url + "profile/", source="Yahoo Finance"))
    stamp, value = price.get("regularMarketTime"), price.get("regularMarketPrice")
    if (price.get("currency") == "USD" and type(stamp) is int and type(value) in (int, float)
            and 0 < value <= 1e7 and isfinite(value) and 0 < stamp <= now.timestamp()):
        items.append(Citation(id="quote", title="最近常规交易时段报价（美元）", detail=str(value),
                              date=datetime.fromtimestamp(stamp, UTC).date(), url=url, source="Yahoo Finance"))
    eps = (row.get("defaultKeyStatistics") or {}).get("trailingEps")
    if type(eps) in (int, float) and 0 < eps <= 1e6 and usd:
        items.append(Citation(id="eps", title="滚动十二个月 EPS（美元，采集日）", detail=str(eps),
                              date=now.date(), url=url + "key-statistics/", source="Yahoo Finance"))
    return items


# Keep linked stories in the timeline. Only business developments can trigger a model review.
_OPERATING_EVENT = re.compile(
    r"\b(earnings|revenue|sales|guidance|outlook|margins?|profit|demand|shipments?|suppl\w*|tariffs?|inventory|"
    r"factory|capacity|contracts?|customers?|lawsuit|antitrust|regulat\w+|ruling|investigat\w+|recall|partnership|"
    r"orders?|approv\w+|launch\w*|releas\w*|acqui\w+|merger|deal|layoffs?|restructur\w+|"
    r"resign\w*|appoint\w*|capex|cash flow|dividend|buyback)\b|财报|订单|供应|裁员|收购|监管|诉讼|业绩", re.IGNORECASE)


def relevant(item: Citation) -> bool:
    return not item.id.startswith("news-") or bool(_OPERATING_EVENT.search(item.title))


def _news(item: Instrument, now: datetime) -> list[Citation]:
    return [Citation(id="news-" + n.id, title=n.title[:240], detail=n.publisher[:100],
                     date=n.publishedAt.date(), source="Yahoo Finance · 媒体", url=str(n.url))
            for n in yahoo_news(item, now) if now - timedelta(days=30) <= n.publishedAt <= now][:12]


def _save(store, instrument: str, now: datetime, rows, *, replace_quote=False):
    forecast.capture(store, instrument, [r for r in rows if isinstance(r, forecast.Forecast)])
    with store.connect() as db:
        if replace_quote:
            db.execute("DELETE FROM company_source WHERE instrument=? AND id IN ('eps','quote')", (instrument,))
        for row in rows:
            if isinstance(row, forecast.Forecast):
                continue
            if isinstance(row, Filing):
                excluded = {"observed", "filed", "secCash", "secYtd", "cumulativeEps", "productivePurchases"}
                key = sha256(row.model_dump_json(exclude=excluded).encode()).hexdigest()
                db.execute("INSERT OR IGNORE INTO company_filing VALUES (?,'yahoo',?,?,?)",
                           (instrument, key, now.isoformat(), row.model_dump_json()))
            else:
                db.execute("""INSERT INTO company_source VALUES (?,?,?,?)
                    ON CONFLICT(instrument,id) DO UPDATE SET observed=excluded.observed,data=excluded.data""",
                           (instrument, row.id, now.isoformat(), row.model_dump_json()))
        db.execute("DELETE FROM company_source WHERE instrument=? AND observed<? AND id LIKE 'news-%'",
                   (instrument, (now-timedelta(days=365)).isoformat()))


def cached(store, instrument: str, limit=103) -> list[Citation]:
    with store.connect() as db:
        return [Citation.model_validate_json(raw) for raw, in db.execute("""
            SELECT data FROM company_source WHERE instrument=?
            ORDER BY (id IN ('profile','quote','eps')) DESC, json_extract(data,'$.date') DESC,id LIMIT ?
        """, (instrument, limit))]


def _allowed(engine):
    equity, news, _ = engine.feed_preferences.market_orders() if engine.feed_preferences else ((), (), ())
    return (equity or vendor_order("RICHMAN_EQUITY_VENDORS", EQUITY_VENDORS),
            news or vendor_order("RICHMAN_NEWS_VENDORS", NEWS_VENDORS))


def _guard(engine, now):
    def debit(db):
        if engine.now().astimezone(UTC).date() != now.date() or policy(db).paused or not data_left(db, now):
            raise _QuotaReached
        with engine.store.connect() as private:
            row = private.execute("SELECT paused FROM company_agent_settings WHERE id=1").fetchone()
            if row and row[0]:
                raise _QuotaReached
        db.execute("INSERT INTO radar_debit(id,day,kind,source) VALUES(?,?,'data','company')",
                   (uuid4().hex, now.date().isoformat()))
    return debit


def refresh_peer(engine, peer: Instrument, now: datetime):
    """One catalog symbol, financial statements only. Never recursively schedule model work."""
    symbol = _yahoo_ticker(peer)
    if not re.fullmatch(r"[A-Z][A-Z0-9-]{0,15}", symbol) or "yfinance" not in _allowed(engine)[0]:
        return
    with engine.store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        cutoff = (now-timedelta(days=3)).isoformat()
        prior = db.execute("SELECT checked FROM company_peer_check WHERE instrument=?", (peer.id,)).fetchone()
        if prior and prior[0] > cutoff:
            return
        if db.execute("SELECT 1 FROM company_filing WHERE instrument=? AND cik='yahoo' AND observed>?",
                      (peer.id, cutoff)).fetchone():
            return
        db.execute("INSERT OR REPLACE INTO company_peer_check VALUES (?,?)", (peer.id, now.isoformat()))
    try:
        _Meter(engine.public_store, "company:yahoo", now, on_request=_guard(engine, now)).before_request(None)
        rows = _financials(symbol, now)
        if rows:
            _save(engine.store, peer.id, now, rows)
            return
    except (_QuotaReached, *FEED_ERRORS, IndexError, RuntimeError):
        pass
    with engine.store.connect() as db:
        db.execute("DELETE FROM company_peer_check WHERE instrument=? AND checked=?", (peer.id, now.isoformat()))


def refresh(engine, item: Instrument, now: datetime) -> list[str]:
    """Debits public downloads before starting I/O. A bad feed never erases a prior version."""
    errors = []
    instrument = item.id
    public = engine.public_store

    guard = _guard(engine, now)

    def debit(key):
        _Meter(public, key, now, on_request=guard).before_request(None)

    cik = sec_identity(engine.sources, instrument)
    if cik:
        try:
            meter = _Meter(public, "sec:company", now, single_document=True, on_request=guard)
            sync(engine.store, engine.sources, instrument, now, meter=meter)
        except (ValueError, _QuotaReached):
            errors.append("sec")
    if instrument in ISSUERS:
        key = ISSUERS[instrument]
        receipt = refresh_feed(public, key, now, on_request=guard)
        if receipt and receipt.outcome == "failed":
            errors.append("issuer")
        series = quarter_series(public, instrument, now)
        gap = next((g for g in series.gaps if g.status == "ready"), None)
        if series.anchor and gap:
            refresh_feed(public, quarter_key(key, gap.period), now, anchor=series.anchor, on_request=guard)
        forecast.capture(engine.store, instrument, forecast.from_releases(public, instrument, now))
    symbol = _yahoo_ticker(item)
    if not re.fullmatch(r"[A-Z][A-Z0-9-]{0,15}", symbol):
        return errors
    equity, news = _allowed(engine)
    loaders = []
    if "yfinance" in equity:
        loaders.append(("profile", lambda: _overview(symbol, now)))
        loaders.append(("financials", lambda: _financials(symbol, now)))
    if "yfinance" in news:
        loaders.append(("news", lambda: _news(item, now)))
    for name, load in loaders:
        try:
            debit("company:yahoo")
            with engine.news_archive.collecting():
                rows = load()
            if not rows and name != "news":
                errors.append(name)
            _save(engine.store, instrument, now, rows, replace_quote=name == "profile" and bool(rows))
        except _QuotaReached:
            errors.append("quota")
            break
        except (*FEED_ERRORS, IndexError, RuntimeError):
            errors.append(name)
    return errors
