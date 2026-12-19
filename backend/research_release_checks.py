"""Join official AIHOT publication batches to cached observations, without sending headlines to a model."""
from dataclasses import dataclass
from datetime import datetime, timedelta
import re
from typing import Literal

from pydantic import BaseModel

from .market import NEW_YORK
from .models import UtcDatetime
from .research_chip_market import DELAY, NDX, SOX, anchor, close, compare, shift
from .research_public import treasury_url
from .research_radar_feeds import Headline, clean_url, read_document


@dataclass(frozen=True)
class Window:
    through: datetime
    text: str
    urls: list[str]
    start: datetime | None = None


class ReleaseCheck(BaseModel):
    source: Literal["nvda", "fed"]
    publishedAt: UtcDatetime
    documents: list[Headline]
    market: str | None
    filing: str | None
    windowStart: UtcDatetime | None
    marketUrls: list[str]
    filingUrl: str | None


def classify(source: str, item: Headline) -> bool:
    if source not in ("fed", "nvda") or item.updatedOnly or not item.title or clean_url(source, item.url) != item.url:
        return False
    if source == "fed":
        if item.title.strip().casefold() == "federal reserve issues fomc statement":
            from .research_radar_policy import statement_day
            return bool(statement_day(item, item.at))
        return bool(re.search(r"^Minutes of the Federal Open Market Committee"
                              r"|^Federal Reserve Board and Federal Open Market Committee release economic projections",
                              item.title.strip(), re.I))
    return bool(re.search(
        r"\b(?:financial results|earnings|infrastructure|data cent(?:er|re)s?|gigawatt[s]?|manufacturing|capacity|supply chain)\b",
        item.title, re.I))


def releases(source, doc, now):
    groups = {}
    for item in doc.headlines if doc else ():
        if now - timedelta(days=150) < item.at <= now and classify(source, item):
            groups.setdefault(item.at, {})[item.url] = item
    return [(stamp, sorted(group.values(), key=lambda h: h.url))
            for stamp, group in sorted(groups.items(), reverse=True)]


def sector_window(started, tape, now):
    if not tape:
        return None
    base = anchor(started)
    last = shift(base, 5)
    if close(last) + DELAY > now:
        return None
    rows = {r.day: r for r in tape.rows}
    if not all(shift(base, i) in rows for i in range(6)):
        return None
    move = compare(rows[base], rows[last], 5)
    return Window(close(last), f"{base} 至 {last} 的五个交易日，费城半导体指数 {move.soxPct:+.2f}%，"
            f"纳斯达克 100 指数 {move.ndxPct:+.2f}%，相差 {move.relativePp:+.2f} 个百分点。"
            "行业指数无法证明单家企业获得订单。", [SOX, NDX], close(base))


def _eligible(view, now):
    return (view.batch and view.fetchedAt and view.fetchedAt <= now and view.state == "ok"
            and not view.batch.historicalImport and not view.batch.historicalExtract)


def rates_window(started, view, now):
    if not _eligible(view, now):
        return None
    first = started.astimezone(NEW_YORK).date()
    cutoff = view.fetchedAt.astimezone(NEW_YORK).date()
    rows = [r for r in view.batch.rates or [] if first < r.sessionDate < cutoff]
    if len(rows) < 6 or any(not 1 <= (r.sessionDate - d).days <= 5
                            for r, d in zip(rows[:6], [first] + [x.sessionDate for x in rows[:5]])):
        return None
    a, b = rows[0], rows[5]
    short = 100 * (b.twoYearPct - a.twoYearPct)
    long = 100 * (b.tenYearPct - a.tenYearPct)
    from .research_radar_signals import at_date
    return Window(at_date(b.sessionDate), f"{a.sessionDate} 至 {b.sessionDate} 的五个报价间隔，"
            f"两年期收益率变化 {short:+.1f} bp，十年期变化 {long:+.1f} bp。未包含发布当日，不能归因于该文件。",
            [treasury_url(y) for y in sorted({a.sessionDate.year, b.sessionDate.year})], at_date(a.sessionDate))


def filing_window(started, view, now):
    if not _eligible(view, now):
        return None
    day = started.astimezone(NEW_YORK).date()
    groups = {}
    for f in view.batch.facts:
        if (f.source != "nvidia_ir" or f.unit != "USD" or not f.url or not f.filed
                or clean_url("nvda", f.url) != f.url
                or not f.date <= f.filed <= view.fetchedAt.astimezone(NEW_YORK).date()
                or "单季" not in f.basis or "非 GAAP" in f.basis or f.label not in ("营业收入", "经营现金流")):
            continue
        row = groups.setdefault((f.date, f.filed, f.url, f.basis, f.start), {})
        if f.label in row:
            return None
        row[f.label] = f.value
    current = [k for k in groups if 0 < (k[0] - day).days <= 105]
    if len(current) != 1:
        return None
    key = current[0]
    end, filed, url, basis, _ = key
    # Do not join a year-ago value from another release to the current quarter.
    previous = [k for k in groups if 350 <= (end - k[0]).days <= 380 and k[1:4] == key[1:4]]
    if len(previous) != 1 or min(len(groups[key]), len(groups[previous[0]])) != 2:
        return None
    latest, prior = groups[key], groups[previous[0]]
    if min(latest["营业收入"], prior["营业收入"]) <= 0:
        return None
    growth = (latest["营业收入"] / prior["营业收入"] - 1) * 100
    delta = (latest["经营现金流"] - prior["经营现金流"]) / 1e8
    from .research_radar_signals import at_date
    return Window(at_date(end), f"{filed} 披露，截至 {end} 的单季营收同比 {growth:+.2f}%，"
            f"经营现金流同比增减 {delta:+.2f} 亿美元。该季可能包含公告前的经营活动，无法单独归因。", [url])


def review(batch, now):
    rows = []
    for key in ("fed", "nvda"):
        groups = releases(key, read_document(batch.db, key, now), now)
        if not groups:
            continue
        if key == "nvda":
            quotes = read_document(batch.db, "chips", now)
            tape = quotes.tape if quotes else None
        view = batch.get(batch.store, "treasury" if key == "fed" else "nvidia_ir", now)[1]
        for stamp, docs in groups[:4]:
            move = rates_window(stamp, view, now) if key == "fed" else sector_window(stamp, tape, now)
            report = filing_window(stamp, view, now) if key == "nvda" else None
            rows.append(ReleaseCheck(source=key, publishedAt=stamp, documents=docs,
                                     market=move.text if move else None, windowStart=move.start if move else None,
                                     marketUrls=move.urls if move else [],
                                     filing=report.text if report else None, filingUrl=report.urls[0] if report else None))
    return sorted(rows, key=lambda r: r.publishedAt, reverse=True)


def early_leads(source, doc, now, covered):
    """One alert per release timestamp. A verified statement already has a dedicated study."""
    from .research_radar_policy import statement_day
    from .research_radar_signals import news

    for stamp, docs in releases(source, doc, now):
        if now - stamp >= timedelta(hours=72):
            continue
        if source == "fed":
            if any(statement_day(h, now) for h in docs):
                continue
            # A near-match for an official statement must not bypass statement_day.
            docs = [h for h in docs if "statement" not in h.title.lower()]
        else:
            docs = [h for h in docs if h.url.rstrip("/") not in covered]
        if not docs:
            continue
        initial = news(source, docs[0], now)
        if not initial:
            continue
        issuer = source == "nvda"
        yield initial.model_copy(update={
            "topic": "issuerRelease" if issuer else "policyNotice",
            "family": source + "/batch/" + stamp.isoformat(),
            "observation": " / ".join(h.title for h in docs),
            "horizon": "发现后五个交易日及后续财季" if issuer else "发现后五个利率报价间隔",
        })


def follow(lead, started, batch, tape, completed, now):
    from .research_radar_followup import FollowUp

    issuer = lead.topic == "issuerRelease"
    source = "nvda" if issuer else "fed"
    if (lead.topic not in ("issuerRelease", "policyNotice") or lead.category != "headline"
            or not lead.sourceUrl or clean_url(source, lead.sourceUrl) != lead.sourceUrl
            or lead.family != source + "/batch/" + lead.observedAt.isoformat()
            or not lead.observedAt <= started < lead.expiresAt):
        return
    if (lead.key(), "noticeMarket") not in completed and now - started <= timedelta(days=35):
        if issuer:
            move = sector_window(started, tape, now)
        else:
            move = rates_window(started, batch.get(batch.store, "treasury", now)[1], now)
        if move:
            yield FollowUp(kind="noticeMarket", through=move.through, recordedAt=now, outcome="mixed",
                           title="公告发现后 · " + ("行业相对表现" if issuer else "短端与长端利率"),
                           text=move.text, source="Yahoo Finance · SOX 与 NDX" if issuer else "美国财政部",
                           sourceUrl=move.urls[0])
    if issuer and (lead.key(), "noticeFiling") not in completed and now - started <= timedelta(days=165):
        report = filing_window(started, batch.get(batch.store, "nvidia_ir", now)[1], now)
        if report:
            yield FollowUp(kind="noticeFiling", through=report.through, recordedAt=now, outcome="mixed",
                           title="公司公告后 · 营收与经营现金流核对", text=report.text,
                           source="英伟达 · 季报", sourceUrl=report.urls[0])
