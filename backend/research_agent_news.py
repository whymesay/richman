"""Attach already archived, version-pinned articles to a recent research report."""

from collections import defaultdict
from datetime import UTC, datetime, timedelta
import logging
import re
from unicodedata import normalize

from .market import NEW_YORK, US_EQUITY_INSTRUMENTS
from .models import ArticleReference, Overview
from .news_archive import _excerpt, identity
from .research_analysis import BTC_ID, COMPANY_ALIASES, ETH_ID, key
from .research_materials import ResearchMaterial
from .research_metrics import prediction_close_at
from .research_models import AgentOrigin, EvidenceItem, Reading


LOGGER = logging.getLogger(__name__)
MAX_STORIES = 4
MAX_NEWS_AGE = timedelta(hours=48)
_NAMES = {instrument.id: instrument.name for instrument in US_EQUITY_INSTRUMENTS}
_ALIASES = {
    **COMPANY_ALIASES, BTC_ID: ("Bitcoin", "比特币"), ETH_ID: ("Ethereum", "以太坊"),
    "XNAS:NVDA": ("英伟达",), "XNAS:GOOGL": ("Google", "谷歌"), "XNAS:MSFT": ("微软",),
}


def direct_story(topic: str, item: EvidenceItem, *, name: str | None = None) -> bool:
    """A syndicated feed tag can be a footer, an incidental quote or even an unrelated ticker.

    Require a direct subject in the title or lead before waking an agent. Keep
    all original articles in the archive. Official and structured disclosures
    have their own issuer association and do not need a ticker in the prose.
    """
    if (item.kind != "news" or item.source != "yfinance" or item.nature != "report"
            or item.filing or item.material and (item.material.financials or item.material.outlook)):
        return True
    body = item.material.excerpts[0].text[:2400] if item.material and item.material.excerpts else ""
    text = normalize("NFKC", body)
    symbol = topic.partition(":")[2].removesuffix("-USD")
    # Match ticker tokens case-sensitively. Lowercase 'spy', 'arm' or 'ram'
    # in ordinary English are not evidence about those securities.
    def mentions(part: str) -> bool:
        if symbol and re.search(rf"(?<![A-Za-z0-9]){re.escape(symbol)}(?![A-Za-z0-9])", part):
            return True
        return any(alias and alias.casefold() != symbol.casefold()
                   and re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])", part, re.I)
                   for alias in (name, _NAMES.get(topic), *_ALIASES.get(topic, ())))

    return (mentions(normalize("NFKC", item.title)) or mentions(text[:120])
            or mentions(text[:480]) and mentions(text[480:]))


def report_news(news: list[EvidenceItem], snapshots: dict[str, Overview]) -> list[EvidenceItem]:
    """Exclude incidental ticker-feed tags before ranking signals or drafting a report.

    Leave the original market snapshots, article archive and separately
    collected disclosure feeds intact. Broad index news can contextualize a
    report without necessarily qualifying for a single-instrument task.
    """
    ticker_feed = {str(article.url) for overview in snapshots.values()
                   if overview.newsMeta.source == "yfinance" for article in overview.news}
    selected = []
    for row in news:
        if (row.source != "yfinance" or row.url not in ticker_feed or not row.instruments
                or any(direct_story(topic, row, name=snapshots[topic].instrument.name if topic in snapshots else None)
                       for topic in row.instruments)
                or re.search(r"S&P\s*500(?!\d)|Nasdaq[ -]100(?!\d)|标普\s*500|纳斯达克\s*100", row.title, re.I)):
            selected.append(row)
    return selected


_PREMARKET_LABEL = re.compile(r"pre[- ]?market(?: (?:change|move|quote))?", re.I)
_PRIOR_LABEL = re.compile(r"(?:mon|tues|wednes|thurs|fri)day|previous(?: close| session)?|prior close", re.I)


def _quote_direction(cell: str) -> str | None:
    if not cell or len(cell) > 60 or re.search(r"\b(?:or|but|if|not|to)\b", cell, re.I):
        return None
    if re.match(r"(?:slightly |modestly )?(?:up|higher)\b|\+\d", cell, re.I):
        return "上涨"
    if re.match(r"(?:slightly |modestly )?(?:down|lower)\b|-\d", cell, re.I):
        return "下跌"
    if re.fullmatch(r"flat|unchanged", cell, re.I):
        return "持平"
    return None


def _premarket_quote(excerpts: list[str], symbol: str) -> str | None:
    """Read an explicit ETF row only. Do not infer a price from a futures headline or the previous column."""
    observed = set()
    for excerpt in excerpts:
        cells = [cell.strip() for cell in normalize("NFKC", excerpt).splitlines() if cell.strip()]
        for i, header in enumerate(cells):
            if (i < 2 or not _PREMARKET_LABEL.fullmatch(header) or not _PRIOR_LABEL.fullmatch(cells[i - 1])
                    or not re.fullmatch(r"ETF(?: proxy| name| ticker)?", cells[i - 2], re.I)):
                continue
            # A text export of a four-column table. Stop at incomplete rows,
            # a second heading, or commentary instead of borrowing another quote.
            for j in range(i + 1, len(cells) - 3, 4):
                _, instrument, prior, premarket = cells[j:j + 4]
                direction = _quote_direction(premarket)
                if not direction or not _quote_direction(prior):
                    break
                if (not re.search(r"\bfutures?\b", instrument, re.I)
                        and re.search(rf"(?<![A-Za-z0-9]){re.escape(symbol)}(?![A-Za-z0-9])", instrument)):
                    observed.add(direction)
    return observed.pop() if len(observed) == 1 else None


def news_sessions(origin: AgentOrigin, evidence: list[EvidenceItem]) -> dict[str, dict]:
    """The publication time can be later than the close even on the same calendar date."""
    end = max((row.eventDate for row in evidence if row.id in origin.evidenceIds and row.kind == "price"
               and row.instruments == [origin.topic] and row.eventDate and "收盘价" in row.title), default=None)
    if not end:
        return {}
    crypto = origin.topic.startswith("CRYPTO:")
    cutoff = prediction_close_at("crypto" if crypto else "equity", end)
    symbol = origin.topic.rpartition(":")[2]
    sessions = {}
    for row in evidence:
        if row.kind != "news" or not row.publishedAt or origin.topic not in row.instruments:
            continue
        day = row.publishedAt.astimezone(UTC if crypto else NEW_YORK).date()
        texts = [row.title, *([part.text for part in row.material.excerpts] if row.material else [])]
        futures = any(re.search(rf"(?<![A-Za-z0-9]){re.escape(symbol)}\s*(?:futures?\b|期货)", part, re.I)
                      for part in texts)
        quote = None if crypto else _premarket_quote(texts[1:], symbol)
        after = cutoff is not None and row.publishedAt >= cutoff
        if futures or day != end or after or quote:
            field = "publishedDayUTC" if crypto else "publishedET"
            sessions[row.id] = {field: day.isoformat(), "closeDate": end.isoformat(), "mentionsFutures": futures}
            if after:
                sessions[row.id].update(noSubsequentClose=True, lastCloseUTC=cutoff.isoformat())
            if quote:
                sessions[row.id].update(reportedPremarketETF=quote)
    return sessions


_REACTION = re.compile(
    r"(?:报道|消息|新闻|公告|披露)(?:公布|发布|刊出|传出|披露)?(?:之|以)?后[^。，；]{0,16}"
    r"(?:收涨|收跌|收盘|日线|单日|跑赢|跑输)|(?:收盘|日线|单日)[^。，；]{0,16}"
    r"(?:反映|消化|印证|体现|回应|验证)(?:了)?(?:该|上述|这)(?:篇|则|条|一)?(?:报道|消息|新闻|公告)"
)
_OPEN_QUESTION = re.compile(r"尚无|尚未|没有|不能|无法|不足|未能|不代表|是否|能否|有待|待核|等待|需(?:要)?等|若|如果")


def session_issue(reading: Reading, sessions: dict[str, dict]) -> str | None:
    if not sessions:
        return None
    for claim in [*reading.summary, *reading.risks]:
        text = normalize("NFKC", claim.text)
        for ref in claim.evidenceIds:
            if not (info := sessions.get(ref)):
                continue
            if info.get("noSubsequentClose") and any(
                _REACTION.search(part) and not _OPEN_QUESTION.search(part)
                for part in re.split(r"[。；，,;]", text)
            ):
                return "报道发布时最新日线已经结束。尚无发布后的收盘数据，请区分报道内容与此前行情。"
            if "publishedET" not in info or not re.search(r"盘前|盘后|盘中|早盘|尾盘|开盘前|同日|当天|当日", text):
                continue
            if info["publishedET"] != info["closeDate"]:
                _, month, day = info["publishedET"].split("-")
                if (info["publishedET"] not in text
                        and not re.search(rf"(?<!\d)0?{int(month)}月0?{int(day)}日", text)):
                    return ("新闻发布日期不同于行情收盘日。请按 newsSessions 标注报道的美东月日，分开描述行情，"
                            "不要把不同交易日的消息拼成一条日内走势。")
            for clause in re.split(r"[，,。;；]", text):
                if not re.search(r"盘前|开盘前", clause) or "期货" in clause or _OPEN_QUESTION.search(clause):
                    continue
                if quote := info.get("reportedPremarketETF"):
                    direction = re.search(r"(?:盘前|开盘前).{0,10}?(上涨|走高|上行|下跌|走低|下行|持平)", clause)
                    if direction:
                        sign = {"走高": "上涨", "上行": "上涨", "走低": "下跌", "下行": "下跌"}.get(direction[1], direction[1])
                        if sign != quote:
                            return "盘前方向与报道表格的 ETF 盘前列不同，不能用前日收盘或期货走势替代。"
                elif info["mentionsFutures"]:
                    return "正文涉及期货。请明确区分报道中的期货动向与标的自身报价，缺少直接报价时不要声称标的盘前涨跌。"
    return None


def archived_reference(item: EvidenceItem) -> ArticleReference | None:
    if item.kind == "news" and item.material:
        return next((part.archive for part in item.material.excerpts if part.archive), None)
    return None


def _articles(db, topics: set[str], *, base: datetime, at: datetime, through: int,
              pinned: list[ArticleReference] | None = None) -> dict[str, list[EvidenceItem]]:
    """Never go to the network. During replay the exact version supersedes the live pointer."""
    grouped = defaultdict(list)
    if not topics or not through:
        return grouped
    cutoff = at.astimezone(UTC).isoformat()
    if pinned is None:
        selection = "a.current=v.seq AND a.state='ready' AND v.seq<=?"
        args = [through]
    else:
        selection = "v.seq IN (" + ",".join("?" for _ in pinned) + ")"
        args = [int(item.version) for item in pinned]
    rows = db.execute(f"""
        SELECT t.instrument,v.article,v.seq,v.title,v.publisher,v.published,v.captured,a.url,t.source,t.nature,
               substr(v.body,1,2400)
        FROM news_version v JOIN news_article a ON a.id=v.article JOIN news_tag t ON t.article=v.article
        WHERE {selection} AND v.origin IN ('feed','page') AND v.captured>? AND v.captured<=?
          AND v.published>=? AND v.published<=v.captured AND t.observed<=v.captured
          AND t.instrument IN ({",".join("?" for _ in topics)}) AND t.nature IN ('official','report')
          AND t.source!='demo' AND t.source NOT LIKE 'aihot%'
        ORDER BY v.seq DESC,t.observed,t.rowid
    """, (*args, base.astimezone(UTC).isoformat(), cutoff, (at - MAX_NEWS_AGE).astimezone(UTC).isoformat(), *topics))
    seen = set()
    for topic, article, version, title, publisher, published, captured, url, source, nature, body in rows:
        if (topic, article) in seen or not body.strip() or body.strip() == title.strip():
            continue
        # Reserve the latest arrival and prefer issuer releases over older
        # commentary in a burst. Preserve descending version order for replay.
        bucket = grouped[topic]
        replace = None
        if len(bucket) >= MAX_STORIES:
            if pinned is None and nature == "official":
                replace = next((i for i in range(len(bucket) - 1, 0, -1) if bucket[i].nature != "official"), None)
            if replace is None:
                continue
        try:
            if identity(url) != article:
                continue
            observed = datetime.fromisoformat(captured)
            release = datetime.fromisoformat(published)
            if not (base < observed <= at and at - MAX_NEWS_AGE <= release <= observed):
                continue
            item = EvidenceItem(
                id=key("agent-article", article, version, topic, source), kind="news", source=source,
                instruments=[topic], title=title, url=url, nature=nature, publishedAt=release, observedAt=observed,
                detail=publisher, material=ResearchMaterial(excerpts=[_excerpt(article, version, body, url)]),
            )
        except (TypeError, ValueError):
            LOGGER.warning("Skipped an invalid archived article version")
            continue
        # Apply eligibility before the per-topic limit. Never reclassify
        # a pinned version when an earlier task is replayed.
        if pinned is None and not direct_story(topic, item):
            continue
        seen.add((topic, article))
        if replace is not None:
            bucket.pop(replace)
        bucket.append(item)
    return grouped


def new_articles(store, topics: set[str], base: datetime, now: datetime, through: int):
    if not topics or not through:
        return {}
    with store.connect() as db:
        return _articles(db, topics, base=base, at=now, through=through)


def replay_articles(store, origin: AgentOrigin, base: datetime) -> list[EvidenceItem] | None:
    versions = origin.articleVersions
    if not versions:
        return [] if base == origin.asOf and not origin.reportAsOf else None
    if (origin.reportAsOf != base or not base < origin.asOf
            or any(not re.fullmatch(r"[1-9][0-9]{0,17}", ref.version) for ref in versions)):
        return None
    with store.connect() as db:
        stories = _articles(db, {origin.topic}, base=base, at=origin.asOf, through=int(versions[0].version),
                            pinned=versions)[origin.topic]
    if (not stories or [archived_reference(row) for row in stories] != versions
            or max(row.observedAt for row in stories) != origin.asOf):
        return None
    return stories
