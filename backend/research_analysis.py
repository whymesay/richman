import re
from collections import Counter
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from difflib import SequenceMatcher
from hashlib import sha256
from statistics import correlation
from unicodedata import normalize
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

from .market import (
    NEW_YORK, IntradayPrice, current_price_session, delayed_equity_window, equity_calendar,
)
from .models import Overview
from .polymarket import PredictionDetail
from .research_models import (
    Analogue, Change, Claim, EventConclusion, EvidenceItem, FinancialEvent, HypothesisReview, MarketMark, MarkStatus,
    Nature, PolymarketAssociation, PolymarketEvidence, Reading, Relationship, ResearchPeriod, Signal, StoredEventAnalysis,
    StoredFinancialEvent, Thesis, ThesisReview,
)
from .research_sources import GDELT_FILINGS_SOURCE, GDELT_MACRO_SOURCE, MacroPoint, MacroSeries, SourceBatch, filing_available_at


INDEX_ID = "XNAS:QQQ"
BENCHMARK_ID = "ARCX:SPY"
SECTOR_ID = "XNAS:SOXX"
BOND_ID = "XNAS:TLT"
BTC_ID = "CRYPTO:BTC-USD"
ETH_ID = "CRYPTO:ETH-USD"
DEFAULT_ASSETS = (INDEX_ID, BTC_ID, SECTOR_ID, ETH_ID, BENCHMARK_ID, BOND_ID, "XNAS:MU", "XNAS:WDC")
EVENT_WINDOW = timedelta(days=3)
QUOTE_MAX_AGE = timedelta(minutes=2)
ROLLING_PROBABILITY_WINDOW = timedelta(hours=1)
ROLLING_PROBABILITY_SAMPLE_INTERVAL = ROLLING_PROBABILITY_WINDOW / 2
TOPICS = {
    "半导体": ("半导体", "芯片", "semiconductor", "nvidia", "micron", "hbm", "nand", "dram", "ddr5"),
    "存储": ("存储", "memory", "micron", "hbm", "nand", "dram", "ddr5"),
    "利率": ("利率", "降息", "美联储", "fed", "rate cut", "fomc", "treasury"),
    "通胀与就业": ("通胀", "就业", "inflation", "employment", "payroll", "cpi"),
    "加密货币": ("bitcoin", "ethereum", "比特币", "以太坊", "crypto", "funding rate"),
    "财报与公告": ("10-k", "10-q", "8-k", "财报", "earnings", "guidance"),
}
MACRO_NAMES = {
    "CPIAUCSL": "美国 CPI（季调）", "UNRATE": "美国失业率", "DGS10": "美国 10 年期国债收益率",
    "DTWEXBGS": "广义美元指数", "DGS2": "美国 2 年期国债收益率", "T10Y2Y": "美国 10 年期与 2 年期国债利差",
}
_MACRO_UNITS = {"Percent": "%", "Percentage Points": "个百分点"}
COMPANY_ALIASES = {"XNAS:MU": ("美光科技", "美光", "Micron"), "XNAS:WDC": ("西部数据",)}


_NEWS_NATURE_RANK = {"official": 0, "report": 1, "rumor": 2, None: 3}


def key(*parts: object) -> str:
    return sha256("\x1f".join(map(str, parts)).encode()).hexdigest()


def assets_for(title: str, candidates: dict[str, str], *, include_sector_aliases: bool = True) -> list[str]:
    title = normalize("NFKC", title)
    aliases = {INDEX_ID: ("纳斯达克", "纳指", "nasdaq 100"), BTC_ID: ("BTC", "Bitcoin", "比特币"),
               ETH_ID: ("ETH", "Ethereum", "以太坊"), SECTOR_ID: ("半导体", "semiconductors"),
               BOND_ID: ("美债", "国债 ETF"), **COMPANY_ALIASES}
    return [instrument for instrument, name in candidates.items()
            if any(_mentions(title, term) for term in (name, instrument.split(":", 1)[-1], *aliases.get(instrument, ())))
            or (include_sector_aliases and instrument in COMPANY_ALIASES and _mentions(title, "存储板块"))]


def _mentions(text: str, term: str) -> bool:
    return bool(re.search(rf"(?<![a-z0-9]){re.escape(term.lower())}(?![a-z0-9])", text.lower()))


def _canonical_url(url: str) -> str:
    parts = urlsplit(url)
    query = sorted((name, value) for name, value in parse_qsl(parts.query, keep_blank_values=True)
                   if not name.lower().startswith("utm_") and name.lower() not in {"gclid", "fbclid"})
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path.rstrip("/"), urlencode(query), ""))


def _news_evidence(overview: Overview, now: datetime) -> list[EvidenceItem]:
    return [EvidenceItem(
        id=key("article", _canonical_url(str(article.url)), article.publishedAt, article.title,
               overview.newsMeta.source == "demo"), kind="news",
        title=article.title[:350], source=overview.newsMeta.source, publishedAt=article.publishedAt,
        observedAt=overview.newsMeta.fetchedAt or now, url=str(article.url), instruments=[overview.instrument.id],
        detail=article.publisher[:150], nature="report",
    ) for article in overview.news if article.publishedAt <= now]


def news_available_at(item: EvidenceItem) -> datetime | None:
    if item.eventDate is not None and item.source.startswith(GDELT_FILINGS_SOURCE):
        return filing_available_at(item.eventDate)
    return item.publishedAt


def filing_archive(item: EvidenceItem) -> str | None:
    if item.url is None or not item.source.startswith(("sec:", GDELT_FILINGS_SOURCE)):
        return None
    parts = urlsplit(item.url)
    match = re.fullmatch(r"/Archives/edgar/data/([0-9]+)/([0-9]{18})/[^/]+", parts.path)
    if parts.hostname == "www.sec.gov" and match:
        return f"https://www.sec.gov/Archives/edgar/data/{int(match[1])}/{match[2]}/"
    return None


def collect_news(snapshots: dict[str, Overview], batch: SourceBatch, now: datetime) -> list[EvidenceItem]:
    news = {}
    for overview in snapshots.values():
        for article in _news_evidence(overview, now):
            previous = news.get(article.id)
            if previous is not None:
                article.instruments = sorted(set(previous.instruments + article.instruments))
            news[article.id] = article
    for document in batch.documents:
        if document.publishedAt > now:
            continue
        day = None
        detail = document.publisher
        if document.source.startswith(GDELT_FILINGS_SOURCE):
            doc_id = key("filing", document.id)
            day = document.publishedAt.astimezone(NEW_YORK).date() - timedelta(days=1)
            detail += " · 仅有申报日期，按纽约时间次日零点计入研究。"
        else:
            doc_id = key("article", _canonical_url(str(document.url)), document.publishedAt, document.title, False)
        previous = news.get(doc_id)
        instruments = sorted(set(document.instruments + (previous.instruments if previous else [])))
        if previous and (_NEWS_NATURE_RANK[previous.nature] < _NEWS_NATURE_RANK[document.kind]
                         or (previous.nature == document.kind and previous.material and previous.material.has_content
                             and not (document.material and document.material.has_content))):
            previous.instruments = instruments
            continue
        news[doc_id] = EvidenceItem(
            id=key(doc_id, str(document.url), document.material.model_dump_json()) if document.material else doc_id,
            kind="news", title=document.title, source=document.source, url=str(document.url), material=document.material,
            eventDate=day, publishedAt=document.publishedAt if day is None else None,
            observedAt=now, nature=document.kind, detail=detail,
            instruments=instruments,
        )
    return sorted(news.values(), key=lambda article: news_available_at(article) or now, reverse=True)


def _title_key(title: str) -> str:
    return re.sub(r"[^\w㐀-鿿]+", "", title.casefold())[:320]


_RULE_EVENT_CONCLUSION = EventConclusion(
    horizon="待核对", reasoning="按标题、原文来源和标的整理，影响方向待核实。",
    counterpoint="多篇报道可能引用同一消息源。",
    expectation="需要公告前的市场预期或可比较的价格反应。",
    nextCheck="核对最早披露和官方原文，再检查发布时间前后标的与基准的变动。",
)


def event_evidence_versions(evidence: list[EvidenceItem]) -> dict[str, str]:
    # Preserve the archived news fingerprint across collection times and evidence schema changes.
    return {item.id: key(item.model_dump_json(exclude={"observedAt", "url", "filing", "calculation", "polymarket", "material"}))
            for item in evidence}


def event_evidence_version(versions: dict[str, str]) -> str:
    return key(*sorted(versions.items()))


def with_event_analysis(
    event: FinancialEvent, analysis: StoredEventAnalysis, versions: dict[str, str],
) -> FinancialEvent:
    return event.model_copy(update={**analysis.conclusion.model_dump(), "analysis": analysis,
                                    "analysisPending": versions != analysis.evidenceVersions})


def event_groups(
    news: list[EvidenceItem], existing: list[StoredFinancialEvent], theses: list[Thesis], names: dict[str, str], now: datetime,
    *, archived: dict[str, EvidenceItem],
) -> list[StoredFinancialEvent]:
    cache = {event.id: event for event in existing}
    owners = {item.id: event.id for event in existing for item in event.evidence}
    filings = {}
    filing_owners = {}
    for event in existing:
        filings[event.id] = {archive for item in event.evidence if (archive := filing_archive(item))}
        for archive in filings[event.id]:
            filing_owners.setdefault(archive, event.id)
    earliest = {
        event.id: event.firstPublishedAt or min((at for item in event.evidence if (at := news_available_at(item)) is not None),
                                               default=event.publishedAt)
        for event in existing
    }
    for article in news:
        published = news_available_at(article)
        if published is None:
            continue
        title = _title_key(article.title)
        if not title:
            continue
        archive = filing_archive(article)
        filing_owner = filing_owners.get(archive) if archive else None
        event_id = owners.get(article.id) or filing_owner or key("event", archive or article.id)
        similar = cache.get(event_id)
        if similar is None:
            link = _canonical_url(article.url) if article.url else None
            similar = next((event for event in cache.values()
                            if (event.evidence[0].source == "demo") == (article.source == "demo")
                            and (archive is None or not filings.get(event.id) or archive in filings[event.id])
                            and event.publishedAt - EVENT_WINDOW <= published <= earliest[event.id] + EVENT_WINDOW
                            and (_title_key(event.title) == title
                                 or link and any(item.url and _canonical_url(item.url) == link for item in event.evidence)
                                 or len(title) >= 26 and SequenceMatcher(None, _title_key(event.title), title, autojunk=False).ratio() >= 0.91)), None)
            if similar is not None:
                event_id = similar.id
        if archive:
            filing_owners.setdefault(archive, event_id)
            filings.setdefault(event_id, set()).add(archive)
        previous = {item.id: item for item in similar.evidence} if similar else {}
        member = previous.get(article.id)
        if original := archived.get(article.id) or member:
            article = article.model_copy(update={"observedAt": original.observedAt,
                "instruments": sorted(set(article.instruments + (member or original).instruments))})
        previous[article.id] = article
        # 同一原文由多个源转报时只保留一条，优先保留明确的官方来源。
        by_link = {}
        for item in sorted(previous.values(), key=lambda entry: (_NEWS_NATURE_RANK[entry.nature], entry.source.startswith(GDELT_FILINGS_SOURCE))):
            link = _canonical_url(item.url) if item.url else item.id
            if item.source.startswith(GDELT_FILINGS_SOURCE):
                link = (link, item.source)
            if link in by_link:
                merged = by_link[link]
                instruments = sorted(set(merged.instruments + item.instruments))
                if (item.id == article.id and item.source == merged.source and item.nature == merged.nature and item.material
                        and (merged.material is None or item.material.has_original_detail
                             or (item.material.has_content and not merged.material.has_original_detail)
                             or not merged.material.has_content)):
                    merged = item
                by_link[link] = merged.model_copy(update={"instruments": instruments})
            else:
                by_link[link] = item
        evidence = list(by_link.values())[:12]
        first_published = min(earliest.get(event_id, published), published)
        earliest[event_id] = first_published
        instruments = sorted({instrument for source in evidence for instrument in source.instruments}
                             | set(assets_for(article.title, names)))
        descriptions = [text for entry in evidence for text in _material_text(entry)]
        topics = _news_topics(descriptions)
        thesis_ids = [thesis.id for thesis in theses if set(thesis.instruments).intersection(instruments) or any(
            _mentions(text, term) for term in thesis.keywords for text in descriptions)]
        leading = evidence[0]
        nature: Nature = leading.nature or "report"
        material = dict(
            id=event_id, title=leading.title, firstSeenAt=similar.firstSeenAt if similar else now, lastSeenAt=now,
            firstPublishedAt=first_published, publishedAt=max(similar.publishedAt, published) if similar else published,
            nature=nature, evidence=evidence, instruments=instruments, topics=topics, thesisIds=thesis_ids,
        )
        if similar is None:
            cache[event_id] = StoredFinancialEvent(**material, **_RULE_EVENT_CONCLUSION.model_dump())
            continue
        baseline = similar.legacyEvidenceVersion
        # Legacy rows stored the conclusion inline. Capture its material before replacing the evidence.
        if baseline is None and any(getattr(similar, field) != getattr(_RULE_EVENT_CONCLUSION, field)
                                    for field in EventConclusion.model_fields):
            baseline = event_evidence_version(event_evidence_versions(similar.evidence))
        if baseline is not None:
            material.update(legacyEvidenceVersion=baseline,
                            analysisPending=baseline != event_evidence_version(event_evidence_versions(evidence)))
        cache[event_id] = similar.model_copy(update=material)
    return sorted((event for event in cache.values() if event.lastSeenAt == now), key=lambda event: event.publishedAt, reverse=True)


def price_marks(snapshots: dict[str, Overview], period: ResearchPeriod, now: datetime) -> tuple[list[MarketMark], list[EvidenceItem]]:
    marks, evidence = [], []
    for overview in snapshots.values():
        if not overview.bars:
            continue
        instrument = overview.instrument
        bar = overview.bars[-1]
        last = overview.indicators[-1]
        movement = last.dayChangePct
        if period == "weekly":
            week_start = bar.sessionDate - timedelta(days=bar.sessionDate.weekday())
            before = next((past for past in reversed(overview.bars) if past.sessionDate < week_start), None)
            movement = (bar.close / before.close - 1) * 100 if before and week_start - before.sessionDate <= timedelta(days=7) else None
        meta = overview.marketMeta
        unit = instrument.quote or instrument.currency
        readout = f"{instrument.symbol} 已收盘日线。"
        if movement is not None:
            readout += f"{'本周累计' if period == 'weekly' else '单日'}变动 {movement:+.2f}%。"
        if last.relativeVolume20 is not None:
            readout += f"成交量为此前 20 日均量的 {last.relativeVolume20:.2f} 倍。"
        route = "crypto" if instrument.assetClass == "crypto" else "stocks"
        item = EvidenceItem(
            id=key("price", instrument.id, meta.source, bar.model_dump_json(), movement, last.relativeVolume20, period == "weekly"),
            kind="price", title=f"{instrument.symbol} 收盘价",
            source=meta.source, eventDate=bar.sessionDate, observedAt=meta.fetchedAt or now,
            url=f"/{route}/{quote(instrument.id, safe='')}", instruments=[instrument.id], value=bar.close, unit=unit, detail=readout,
        )
        evidence.append(item)
        marks.append(MarketMark(id=instrument.id, name=instrument.symbol, category=instrument.assetClass,
                                value=bar.close, unit=unit, move=movement, moveUnit="percent", date=bar.sessionDate,
                                asOf=meta.through, source=meta.source, status=meta.status, evidenceId=item.id))
    return marks, evidence


def _current_delayed_quote(through: datetime, now: datetime) -> bool:
    calendar = equity_calendar(now.astimezone(NEW_YORK).year)
    window = delayed_equity_window(calendar, now)
    return window is not None and window[0] < through <= window[1]


def _current_probability_quote(through: datetime, now: datetime) -> bool:
    return -timedelta(seconds=10) <= now - through <= QUOTE_MAX_AGE


def current_mark_status(mark: MarketMark, now: datetime, *, completed_equity: bool = False) -> MarkStatus | None:
    if mark.source == "demo" or mark.category == "macro":
        return None
    if mark.status != "fresh":
        return mark.status
    through = mark.asOf
    if through is None:
        return "stale"
    if mark.quality == "delayed":
        fresh = _current_delayed_quote(through, now)
    elif mark.category in ("equity", "crypto"):
        expected = current_price_session(mark.category, now, completed_equity=completed_equity)
        fresh = through <= now and mark.date == expected
    elif mark.category == "probability":
        fresh = _current_probability_quote(through, now)
    else:
        fresh = abs(now - through) <= QUOTE_MAX_AGE
    return "fresh" if fresh else "stale"


def intraday_marks(
    snapshots: dict[str, Overview], load: Callable[[str], IntradayPrice | None], clock: Callable[[], datetime],
    overview_from: Callable[[str, str], Overview | None] | None = None,
) -> tuple[list[MarketMark], list[EvidenceItem]]:
    marks, evidence = [], []
    for asset, snapshot in snapshots.items():
        if snapshot.instrument.assetClass != "equity":
            continue
        if snapshot.marketMeta.source != "alpaca" and overview_from is None:
            continue
        quote = load(asset)
        if quote is None or not _current_delayed_quote(quote.through, clock()):
            continue
        daily = snapshot
        if snapshot.marketMeta.source != "alpaca" and overview_from:
            daily = overview_from(asset, "alpaca")
        if daily is None or daily.marketMeta.source != "alpaca" or daily.marketMeta.status != "fresh" or not daily.bars:
            continue
        meta = daily.marketMeta
        session = quote.through.astimezone(NEW_YORK).date()
        baseline = daily.bars[-1]
        if baseline.sessionDate != equity_calendar(session.year).previous_session(session.isoformat()).date():
            continue
        move = (quote.price / baseline.close - 1) * 100
        title = f"{snapshot.instrument.symbol} 盘中（延迟）"
        unit = snapshot.instrument.currency
        item = EvidenceItem(
            id=key("intraday", asset, quote.through, quote.price, baseline.sessionDate, baseline.close),
            kind="price", title=title, source=meta.source, eventDate=session, observedAt=quote.through,
            instruments=[asset], value=quote.price, unit=unit,
            detail=f"截至 {quote.through.astimezone(UTC):%Y-%m-%d %H:%M} UTC 的常规时段 SIP 分钟线，"
                   f"较前一交易日收盘 {baseline.close:g} 变动 {move:+.2f}%。",
        )
        evidence.append(item)
        marks.append(MarketMark(id=f"{asset}:intraday", name=title, category="equity", value=quote.price, unit=unit,
                                move=move, moveUnit="percent", asOf=quote.through, date=session, source=meta.source,
                                status="fresh", evidenceId=item.id, quality="delayed"))
    return marks, evidence


def macro_identity(topic: str, point: MacroPoint, source: str) -> tuple[str, str]:
    """Keep the versioned value and its archive label bound together during replay."""
    identity = ("macro", topic, point.date, point.vintageDate, point.value)
    if source.startswith(GDELT_MACRO_SOURCE):
        return key(*identity, source), f"GDELT Cloud 版本 {point.vintageDate.isoformat()}。"
    return key(*identity), f"ALFRED 查询版本 {point.vintageDate.isoformat()}。"


def macro_evidence(series: MacroSeries, point: MacroPoint, observed_at: datetime | None, source: str) -> EvidenceItem:
    identity, detail = macro_identity(series.id, point, source)
    return EvidenceItem(
        id=identity, kind="macro",
        title=MACRO_NAMES.get(series.id, series.title), source=source, eventDate=point.date,
        observedAt=observed_at, url=str(series.url), value=point.value, unit=_MACRO_UNITS.get(series.unit, "指数点"),
        detail=detail,
    )


def macro_marks(batch: SourceBatch, now: datetime) -> tuple[list[MarketMark], list[EvidenceItem]]:
    marks, evidence = [], []
    for series in batch.macro:
        if not series.observations:
            continue
        newest = series.observations[-1]
        movement = newest.value - series.observations[-2].value if len(series.observations) > 1 else None
        state = batch.macro_status(series.id)
        item = macro_evidence(series, newest, state.fetchedAt if state else now, state.source if state else f"fred:{series.id}")
        evidence.append(item)
        marks.append(MarketMark(id=series.id, name=item.title, category="macro", value=newest.value, unit=item.unit,
                                move=movement, moveUnit="pp" if series.unit in _MACRO_UNITS else "points", date=newest.date,
                                asOf=None, source=item.source, status=state.status if state else "fresh", evidenceId=item.id))
    return marks, evidence


def probability_mark(
    detail: PredictionDetail, outcome: str, now: datetime, *, association: PolymarketAssociation | None = None,
) -> tuple[MarketMark, EvidenceItem] | None:
    selected = next((row for row in detail.outcomes if row.label.casefold() == outcome.casefold()), None)
    if selected is None or selected.impliedProbability is None or selected.asOf is None:
        return None
    stamp = selected.bookAt if selected.method == "midpoint" and selected.bookAt else selected.asOf
    current = _current_probability_quote(stamp, now)
    spread = selected.spread
    depth = selected.bidSize is not None and selected.askSize is not None and min(selected.bidSize, selected.askSize) > 0
    usable_book = detail.source == "demo" or selected.bookAt is not None and depth
    quality = "midpoint" if usable_book and current and selected.method == "midpoint" and spread is not None and spread <= 0.10 else "indicative"
    name = f"{detail.question[:130]} · {selected.label}"
    value = selected.impliedProbability * 100
    liquidity = f"盘口价差 {spread * 100:.1f} 个百分点" if spread is not None else "盘口价差未知"
    if depth:
        liquidity += f"，最优买 / 卖档 {selected.bidSize:,.0f} / {selected.askSize:,.0f} 份"
    elif detail.source != "demo":
        liquidity += "，盘口深度未确认"
    rule = (detail.rulesText or "判定规则暂不可用")[:380]
    deadline = detail.marketEndUtc
    context = PolymarketEvidence(conditionId=detail.conditionId, marketEndUtc=deadline, rulesText=detail.rulesText,
                                 association=association)
    instruments = []
    attribution = ""
    if association is not None:
        in_scope = deadline is None or now < deadline
        if in_scope and association.status == "confirmed":
            instruments = list(dict.fromkeys(association.instruments))
        state = "待确认" if association.status == "candidate" else "已确认" if in_scope else "已到期"
        topic = f"（{association.topic}）" if association.topic else ""
        attribution = f"资产关联{state}{topic}：{'、'.join(association.instruments)}。依据：{association.reason}。"
    market_end = f"市场截止：{deadline:%Y-%m-%d %H:%M:%S} UTC。" if deadline else ""
    item = EvidenceItem(
        id=key("probability", detail.conditionId, detail.source, selected.label, stamp, value, quality,
               context.model_dump_json(), bool(instruments)),
        kind="probability", title=name, source=detail.source, observedAt=stamp, value=value, unit="%",
        url=f"/prediction-markets/{detail.conditionId}", instruments=instruments, polymarket=context,
        detail=f"{liquidity}。{'盘口中点' if selected.method == 'midpoint' else '最近成交价'}。{attribution}{market_end}判定规则：{rule}",
    )
    return MarketMark(id=f"{detail.conditionId}:{selected.label}", name=name, category="probability", value=value, unit="%",
                      move=None, moveUnit="pp", asOf=stamp, source=detail.source,
                      status="fresh" if current else "stale", evidenceId=item.id, liquidity=liquidity, quality=quality), item


def compare(marks: list[MarketMark], previous: list[MarketMark]) -> list[Change]:
    changes = []
    by_id = {mark.id: mark for mark in previous}
    for mark in marks:
        old = by_id.get(mark.id)
        if (old is None or old.evidenceId == mark.evidenceId or old.source != mark.source or old.unit != mark.unit
                or old.status != "fresh" or mark.status != "fresh" or old.value == mark.value):
            continue
        if mark.category == "probability" and (mark.quality != "midpoint" or old.quality != "midpoint"):
            continue
        if (mark.category == "probability" or mark.quality == "delayed") and (
            old.asOf is None or mark.asOf is None or old.asOf >= mark.asOf
        ):
            continue
        unit = mark.moveUnit
        if unit == "percent" and old.value == 0:
            continue
        delta = (mark.value / old.value - 1) * 100 if unit == "percent" else mark.value - old.value
        if mark.category == "probability":
            # Remove float conversion noise from quoted percentage points before comparing thresholds.
            delta = round(delta, 12)
        changes.append(Change(id=mark.id, name=mark.name, delta=delta, unit=unit, previousValue=old.value,
                              previousEvidenceId=old.evidenceId, evidenceId=mark.evidenceId))
    return changes


def _aligned_returns(snapshots: dict[str, Overview]) -> dict[str, dict[date, float]]:
    return {instrument: {row.sessionDate: row.dayChangePct for row in snapshot.indicators if row.dayChangePct is not None}
            for instrument, snapshot in snapshots.items() if snapshot.marketMeta.status == "fresh"}


def relationships(
    snapshots: dict[str, Overview], *, window_days: int | None = None, offset_days: int = 0,
) -> tuple[list[Relationship], list[Analogue]]:
    changes = _aligned_returns(snapshots)
    results = []
    for left, right in ((INDEX_ID, BTC_ID), (INDEX_ID, ETH_ID), (INDEX_ID, SECTOR_ID),
                        (INDEX_ID, BOND_ID), (BTC_ID, BOND_ID), (BTC_ID, ETH_ID)):
        if left not in changes or right not in changes or (snapshots[left].marketMeta.source == "demo") != (snapshots[right].marketMeta.source == "demo"):
            continue
        dates = sorted(changes[left].keys() & changes[right].keys())
        window = "最近 30 个共同交易日期"
        if dates and window_days is not None:
            cutoff = dates[-1] - timedelta(days=offset_days)
            floor = cutoff - timedelta(days=window_days)
            dates = [day for day in dates if floor < day <= cutoff]
            window = f"{window_days} 个自然日"
        else:
            dates = dates[-30:]
        result = None
        if len(dates) >= 5:
            left_values = [changes[left][day] for day in dates]
            right_values = [changes[right][day] for day in dates]
            if len(set(left_values)) > 1 and len(set(right_values)) > 1:
                result = correlation(left_values, right_values)
        results.append(Relationship(left=left, right=right, observations=len(dates), correlation=result,
                                    window=window, asOf=dates[-1] if dates else None))
    assets = [asset for asset in (INDEX_ID, BTC_ID, SECTOR_ID) if asset in changes]
    if len(assets) < 2 or len({snapshots[asset].marketMeta.source == "demo" for asset in assets}) > 1:
        return results, []
    days = sorted(set.intersection(*(set(changes[asset]) for asset in assets)))
    if not days:
        return results, []
    current = [changes[asset][days[-1]] for asset in assets]
    past = []
    for day in days[:-1][-120:]:
        moves = [changes[asset][day] for asset in assets]
        if all(move * baseline > 0 for move, baseline in zip(moves, current, strict=True)):
            distance = sum(abs(move - baseline) for move, baseline in zip(moves, current, strict=True))
            past.append(Analogue(date=day, assets=assets, moves=moves, similarity=1 / (1 + distance)))
    return results, sorted(past, key=lambda item: item.similarity, reverse=True)[:3]


def find_signals(marks: list[MarketMark], snapshots: dict[str, Overview]) -> list[Signal]:
    signals = []
    by_id = {mark.id: mark for mark in marks if mark.status == "fresh"}
    for mark in by_id.values():
        if mark.quality == "delayed" and mark.move is not None and abs(mark.move) >= 3:
            instrument = mark.id.removesuffix(":intraday")
            signals.append(Signal(id=key("intraday_signal", instrument, mark.date, mark.move > 0), kind="price",
                                  title=f"{snapshots[instrument].instrument.symbol} 盘中异动",
                                  detail=f"延迟分钟线较前收盘变动 {mark.move:+.2f}%，达到 3% 筛选阈值。",
                                  instruments=[instrument], evidenceIds=[mark.evidenceId]))
    for instrument, snapshot in snapshots.items():
        if instrument not in by_id or not snapshot.indicators:
            continue
        mark, last = by_id[instrument], snapshot.indicators[-1]
        if last.dayChangePct is not None and abs(last.dayChangePct) >= 3:
            signals.append(Signal(id=key("price_signal", mark.evidenceId), kind="price", title=f"{mark.name} 单日波动",
                                  detail=f"已收盘日线变动 {last.dayChangePct:+.2f}%，达到 3% 筛选阈值。",
                                  instruments=[instrument], evidenceIds=[mark.evidenceId]))
        if last.relativeVolume20 is not None and last.relativeVolume20 >= 2:
            signals.append(Signal(id=key("volume_signal", mark.evidenceId), kind="volume", title=f"{mark.name} 放量",
                                  detail=f"成交量达到此前 20 日均量的 {last.relativeVolume20:.2f} 倍。",
                                  instruments=[instrument], evidenceIds=[mark.evidenceId]))
    for left_id, right_id, kind in ((SECTOR_ID, INDEX_ID, "relative"), (BTC_ID, INDEX_ID, "divergence"),
                                    (BOND_ID, INDEX_ID, "divergence"), (BTC_ID, BOND_ID, "divergence")):
        left, right = by_id.get(left_id), by_id.get(right_id)
        if (left is None or right is None or left.move is None or right.move is None or left.date != right.date
                or (left.source == "demo") != (right.source == "demo")):
            continue
        gap = left.move - right.move
        if kind == "relative" and (abs(gap) >= 1 or left.move * right.move > 0 and min(abs(left.move), abs(right.move)) >= 1):
            title = f"{left.name} 与 {right.name} 同步变动" if abs(gap) < 1 else f"{left.name} 相对 {right.name} 强弱变化"
        elif kind == "divergence" and left.move * right.move < 0:
            title = f"{left.name} 与 {right.name} 方向分化"
        else:
            continue
        signals.append(Signal(id=key(kind, left.evidenceId, right.evidenceId), kind=kind, title=title,
                              detail=f"两者同一日期变动相差 {gap:+.2f} 个百分点，需结合各自收盘时间。",
                              instruments=[left_id, right_id], evidenceIds=[left.evidenceId, right.evidenceId]))
    return signals


def probability_signal(evidence: EvidenceItem, changes: list[Change], threshold: float, at: datetime) -> Signal | None:
    change = next((item for item in changes if item.evidenceId == evidence.id), None)
    if change is None or abs(change.delta) < threshold:
        return None
    # Quote evidence keeps its capture-time association when publication crosses the deadline.
    deadline = evidence.polymarket.marketEndUtc if evidence.polymarket else None
    instruments = evidence.instruments if deadline is None or at < deadline else []
    related = f" 关联标的：{'、'.join(instruments)}。" if instruments else ""
    return Signal(id=key("probability_signal", change.evidenceId), kind="probability", title="预测市场隐含概率异动",
                  detail=f"{evidence.title} 变动 {change.delta:+.2f} 个百分点。核对盘口、流动性与判定规则。{related}",
                  instruments=instruments, evidenceIds=[change.evidenceId, change.previousEvidenceId])


def thesis_signals(reviews: list[ThesisReview]) -> list[Signal]:
    return [
        Signal(id=key("thesis", review.thesisId, *review.evidenceIds), kind="thesis", title=f"{review.title} 有待核对的新证据",
               detail=review.conclusion, instruments=[], evidenceIds=review.evidenceIds[:8])
        for review in reviews if review.evidenceIds
    ]


_UNCERTAIN_TITLE = re.compile(
    r"[?？]|是否|能否|待确认|据传|网传|传闻|或将|可能|预计|有望|计划|"
    r"\b(?:whether|could|might|rumou?rs?|plans? to|expected to)\b", re.IGNORECASE,
)
_DENIED_TITLE = re.compile(
    r"否认|辟谣|不实|未(?:能|达|确认|披露|增|翻|扩|提|上)|没有|不会|并不|"
    r"\b(?:no|not|never|den(?:y|ies|ied)|didn['’]t|hasn['’]t|isn['’]t)\b", re.IGNORECASE,
)
_DISCLOSURE_PREFIX = re.compile(
    r"^(?:(?:公司|官方)\s*)?(?:(?:正式|官方)\s*)?"
    r"(?:(?:公告|披露|宣布)(?:\s*(?:确认|称))?|确认)\s*[:,]?\s*"
)
_DOUBLED = re.compile(
    r"(?P<metric>[\w\- ]{1,80}?)\s*(?:已经|已)?\s*"
    r"(?:翻倍|翻(?:了)?(?:一|1)?番|(?:增加|增长|提高|提升|扩大)(?:了)?(?:一|1)倍|"
    r"(?:增至|增加至|提高至|提升至|扩大到|达到|达)(?:原来|原先|原有|此前)的?(?:两|二|2)倍)"
)
_EXCHANGE_QUALIFIERS = {"xnas": "xnas|nasdaq", "xnys": "xnys|nyse", "arcx": "arcx|nyse arca"}
ThesisStatement = tuple[str, int, str]


def _issuer_prefix(asset: str, name: str) -> re.Pattern[str]:
    mic, symbol = asset.casefold().split(":", 1)
    exchange = _EXCHANGE_QUALIFIERS.get(mic) or re.escape(mic)
    code = rf"(?:(?:{exchange})\s*:\s*)?\$?{re.escape(symbol)}"
    terms = {normalize("NFKC", term).casefold() for term in (name, *COMPANY_ALIASES.get(asset, ())) if term}
    aliases = "|".join([*(re.escape(term) for term in sorted(terms, key=len, reverse=True)), code])
    return re.compile(rf"^(?:{aliases})(?![a-z0-9])(?:\s*\(\s*{code}\s*\))?\s*:?\s*")


def _statement(text: str, prefixes: dict[str, re.Pattern[str]]) -> tuple[str | None, str]:
    text = " ".join(normalize("NFKC", text).casefold().split()).removesuffix("。").removesuffix(".")
    text = _DISCLOSURE_PREFIX.sub("", text, count=1)
    issuer = None
    for asset, prefix in prefixes.items():
        if match := prefix.match(text):
            issuer = asset
            text = _DISCLOSURE_PREFIX.sub("", text[match.end():], count=1)
            break

    # shortcut: 离线仅归一明确的数量翻倍表述，其他同义关系交给已配置的本地模型。
    if (match := _DOUBLED.fullmatch(text)) and not _DENIED_TITLE.search(text):
        metric = match["metric"].strip()
        return issuer, f"{'产能' if metric == '生产能力' else metric}翻倍"
    return issuer, text


def _material_text(item: EvidenceItem) -> list[str]:
    return [item.title, *(excerpt.text for excerpt in item.material.excerpts)] if item.material else [item.title]


def _news_topics(texts: list[str]) -> list[str]:
    return [topic for topic, terms in TOPICS.items() if any(_mentions(text, term) for text in texts for term in terms)]


def news_matches(item: EvidenceItem, search: str) -> bool:
    return search in item.title.casefold() or any(search in topic.casefold() for topic in _news_topics(_material_text(item)))


def thesis_statements(
    theses: list[Thesis], reviews: list[ThesisReview], evidence: dict[str, EvidenceItem],
) -> dict[ThesisStatement, list[str]]:
    statements = {}
    for thesis, review in zip(theses, reviews):
        refs = [ref for ref in review.evidenceIds if evidence[ref].source != "demo" and evidence[ref].nature == "official"
                and not (_UNCERTAIN_TITLE.search(evidence[ref].title) or _DENIED_TITLE.search(evidence[ref].title))]
        if not refs:
            continue
        for index, hypothesis in enumerate(thesis.hypotheses):
            for text in (*hypothesis.invalidation, hypothesis.text):
                statements[thesis.id, index, text] = refs
                if len(statements) == 24:
                    return statements
    return statements


def review_theses(
    theses: list[Thesis], events: list[FinancialEvent], last_at: datetime | None,
    *, names: dict[str, str], equivalents: dict[ThesisStatement, list[str]] | None = None,
) -> list[ThesisReview]:
    reviews = []
    symbol_counts = Counter(asset.split(":", 1)[-1] for asset in names)
    issuer_prefixes = {}
    if any(thesis.instruments for thesis in theses):
        issuer_prefixes = {asset: _issuer_prefix(asset, name) for asset, name in names.items()}
    for thesis in theses:
        scoped_names = {asset: names.get(asset, asset) for asset in thesis.instruments}
        prefixes = issuer_prefixes if scoped_names else {}
        mapped_ids = {asset: asset for asset in scoped_names}
        for asset in scoped_names:
            symbol = asset.split(":", 1)[-1]
            if symbol_counts[symbol] == 1:
                mapped_ids[symbol] = asset

        linked = []
        new: dict[str, tuple[EvidenceItem, str, list[str]]] = {}
        for event in events:
            matched = False
            for item in event.evidence:
                if scoped_names:
                    assets = ([mapped_ids[code] for code in map(str.upper, item.instruments) if code in mapped_ids]
                              if item.instruments else assets_for(item.title, scoped_names, include_sector_aliases=False))
                    if not assets:
                        continue
                elif any(_mentions(text, term) for term in thesis.keywords for text in _material_text(item)):
                    assets = []
                else:
                    continue
                issuer, fact = _statement(item.title, prefixes)
                if issuer is not None:
                    if issuer not in assets:
                        continue
                    assets = [issuer]
                matched = True
                if last_at is None or (item.observedAt is not None and item.observedAt > last_at):
                    new[item.id] = item, fact, assets
            if matched:
                linked.append(event.id)
        titles: dict[str, list[tuple[str, list[str]]]] = {}
        for item, fact, assets in new.values():
            if (fact and item.source != "demo" and not _UNCERTAIN_TITLE.search(item.title)
                    and (item.nature == "official" or item.nature == "report" and item.material is None)):
                titles.setdefault(fact, []).append((item.id, assets))
            if item.source != "demo" and item.nature == "official" and item.material is not None:
                for metric in item.material.financials:
                    if statement := metric.direction_statement():
                        _, normalized = _statement(statement, {})
                        titles.setdefault(normalized, []).append((item.id, assets))

        def matching_ids(index: int, text: str) -> list[str]:
            issuer, fact = _statement(text, prefixes)
            exact = [ref for ref, assets in titles.get(fact, ()) if issuer is None or issuer in assets]
            if equivalents and (extra := equivalents.get((thesis.id, index, text))):
                extra = [ref for ref in extra if ref in new and (issuer is None or issuer in new[ref][2])]
                return list(dict.fromkeys([*exact, *extra]))[:12]
            return exact[:12]

        hypothesis_reviews = []
        for index, hypothesis in enumerate(thesis.hypotheses):
            matches = [Claim(text=condition, evidenceIds=refs) for condition in dict.fromkeys(hypothesis.invalidation)
                       if (refs := matching_ids(index, condition))]
            support_ids = matching_ids(index, hypothesis.text)
            if matches or support_ids:
                next_check = hypothesis.nextCheck or (
                    "核对原文和适用范围，验证失效条件是否成立。" if matches else "核对原文与跟踪指标，验证该假设。"
                )
                hypothesis_reviews.append(HypothesisReview(
                    hypothesisIndex=index, text=hypothesis.text, savedStatus=hypothesis.status,
                    supportEvidenceIds=support_ids, invalidationMatches=matches, nextCheck=next_check,
                ))

        challenge_ids = [ref for review in hypothesis_reviews for match in review.invalidationMatches for ref in match.evidenceIds]
        support_ids = [ref for review in hypothesis_reviews for ref in review.supportEvidenceIds]
        if challenge_ids:
            finding = "发现挑战线索，建议核对原文并重新评估主题判断。"
        elif support_ids:
            finding = "发现支持线索，核实前沿用已保存的主题判断。"
        elif new:
            finding = f"新增 {len(new)} 条关联材料，单条假设仍待核对。"
        else:
            finding = "本轮没有新增关联证据。"
        if (challenge_ids or support_ids) and any(item.material is not None for item, _, _ in new.values()):
            finding = f"新增 {len(new)} 条关联材料。{finding}"
        support = sum(item.stance == "support" for item in thesis.evidence)
        oppose = sum(item.stance == "oppose" for item in thesis.evidence)
        reviews.append(ThesisReview(
            thesisId=thesis.id, title=thesis.title, revision=thesis.revision, eventIds=linked[:12],
            evidenceIds=list(dict.fromkeys([*challenge_ids, *support_ids, *new]))[:12],
            conclusion=f"已有 {support} 条支持证据、{oppose} 条反证。{finding}", hypothesisReviews=hypothesis_reviews,
            nextCheck=hypothesis_reviews[0].nextCheck if hypothesis_reviews else next(
                (hypothesis.nextCheck for hypothesis in thesis.hypotheses if hypothesis.nextCheck), None),
        ))
    return reviews


def material_claims(items: list[EvidenceItem], last_at: datetime | None) -> list[Claim]:
    fresh = [item for item in items if item.material and item.material.has_content and item.observedAt is not None
             and (last_at is None or item.observedAt > last_at)]
    claims = []
    for item in fresh:
        material = item.material
        if material is None or not material.financials:
            continue
        parts = []
        for metric in material.financials:
            value = f"{metric.value:.2f}%" if metric.unit == "%" else f"{metric.value:,.0f} USD"
            change = metric.direction_statement()
            parts.append(f"{metric.label} {value}" + (f"（{change.removeprefix(metric.label)}）" if change else ""))
        issuer = item.instruments[0].split(":")[-1] if item.instruments else "公司"
        claims.append(Claim(text=f"新增 {issuer} 财务披露（截至 {material.reportDate}） · " + "，".join(parts),
                            evidenceIds=[item.id]))
        break
    for item in fresh:
        if item.material and (outlook := item.material.outlook):
            ranges = [row for row in outlook.ranges if row.basis == "GAAP"][:2]
            if ranges:
                values = "，".join(f"{row.label} 约 {row.low:,.2f} {row.unit}" if row.approximate
                                  else f"{row.label} {row.low:,.2f}–{row.high:,.2f} {row.unit}" for row in ranges)
                claims.append(Claim(text=f"新增 MU {outlook.period} 管理层 GAAP 指引 · {values}。后续核对实际披露。", evidenceIds=[item.id]))
            break
    for item in fresh:
        if item.material and item.material.excerpts and not item.material.outlook and not item.material.financials:
            label = {"official": "新增官方披露摘录", "rumor": "新增待核实传闻", "report": "新增媒体报道，待核对原始出处"}.get(item.nature, "新增材料")
            # A raw article can start with a repeated headline, byline and
            # navigation. Keep the body in its versioned reader.
            title = " ".join(item.title.split())
            claims.append(Claim(text=f"{label} · {title[:160]}", evidenceIds=[item.id]))
            break
    return claims


def rule_reading(
    marks: list[MarketMark], signals: list[Signal], events: list[FinancialEvent], period: ResearchPeriod,
) -> tuple[str, str | None, Reading]:
    headline, label = "等待可比较的市场证据", "数据待补齐"
    outcome, risks, checks = [], [], []
    focus = [mark for mark in marks if mark.id in (INDEX_ID, BTC_ID) and mark.status == "fresh" and mark.move is not None]
    if len(focus) == 2 and (focus[0].source == "demo") == (focus[1].source == "demo") and focus[0].date == focus[1].date:
        moves = [mark.move for mark in focus]
        if all(move > 0 for move in moves):
            headline, label = "科技股与比特币同向上涨", "风险偏好回升待确认"
        elif all(move < 0 for move in moves):
            headline, label = "科技股与比特币同步承压", "风险偏好走弱待确认"
        elif moves[0] * moves[1] < 0:
            headline, label = "科技股与比特币走势分化", "分化"
    elif focus:
        headline, label = "已有部分已收盘行情", "等待跨市场确认"
    if focus:
        scope = "本周累计" if period == "weekly" else "最近完整日线"
        outcome = [Claim(text=f"{scope}，{mark.name} {mark.move:+.2f}%（{mark.date}）。", evidenceIds=[mark.evidenceId]) for mark in focus]
        risks.append(Claim(text="不同市场的交易日与收盘时间可能错位。价格方向与相关性无法确认共同驱动因素。",
                           evidenceIds=[mark.evidenceId for mark in focus]))
    daily_label = None
    intraday = next((mark for mark in marks if mark.id == f"{INDEX_ID}:intraday" and mark.status == "fresh"), None)
    if intraday is not None and intraday.move is not None:
        daily_label = label
        direction = "上涨" if intraday.move > 0 else "下跌" if intraday.move < 0 else "持平"
        label = f"QQQ 盘中{direction}"
        headline = f"{label} {abs(intraday.move):.2f}%"
        outcome.insert(0, Claim(text=f"QQQ 延迟分钟线较前一交易日收盘 {intraday.move:+.2f}%。",
                                evidenceIds=[intraday.evidenceId]))
    for signal in signals[:2]:
        if intraday is not None and signal.evidenceIds == [intraday.evidenceId]:
            continue
        outcome.append(Claim(text=f"{signal.title}。{signal.detail[:220]}", evidenceIds=signal.evidenceIds[:12]))
    if events:
        event = next((item for item in events if item.nature == "official"), events[0])
        citing = [item.id for item in event.evidence[:3]]
        if citing:
            checks.append(Claim(text=f"核对「{event.title[:140]}」的原始披露和同期市场反应。", evidenceIds=citing))
    probability = next((mark for mark in marks if mark.category == "probability"), None)
    if probability:
        checks.append(Claim(text="检查预测市场价差、成交深度、参与者结构与判定条件。报价所反映的隐含概率具有不确定性。",
                            evidenceIds=[probability.evidenceId]))
    if not checks and focus:
        checks.append(Claim(text="比较下一个完整收盘时段的价格和成交量，核对走势是否延续。", evidenceIds=[mark.evidenceId for mark in focus]))
    return label, daily_label, Reading(headline=headline, summary=outcome, risks=risks, nextChecks=checks)
