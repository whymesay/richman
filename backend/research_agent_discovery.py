"""Discover public datasets for a pinned research subject, without passing user text to search engines."""

from datetime import timedelta
from html import unescape
from html.parser import HTMLParser
import json
from os import getenv
import re
from threading import Lock
from time import monotonic
from typing import Literal
from urllib.parse import urlencode, urljoin, urlsplit

import urllib3

from .research_agent_web_data import SERIES, assess, audit_raw, decision, trust_for, valid_search
from .research_agent_web_fetch import Blocked, WebReader, public_url
from .research_analysis import key
from .research_models import AgentWebSearch, AgentWebSource
from .research_store import _iso
from .research_tools import ToolArguments, ToolOutput

_ERRORS = (ValueError, KeyError, IndexError, TypeError, OSError, urllib3.exceptions.HTTPError, RecursionError)
_CATALOGS = {
    "UNRATE": [("usafacts.org", ("unemployment-rate", "country/united-states")),
               ("www.philadelphiafed.org", ("real-time-data-research/ruc",))],
    "CPIAUCSL": [("www.clevelandfed.org", ("indicators-and-data", "median-cpi")),
                 ("www.philadelphiafed.org", ("real-time-data-research/pcpi",))],
    "CPILFESL": [("www.clevelandfed.org", ("indicators-and-data", "median-cpi"))],
}
_TERMS = {
    "UNRATE": ("unemployment rate", "unemployment-rate", "lns14000000"),
    "CPIAUCSL": ("consumer price index", "cpi-u", "cpi.csv", "cusr0000sa0"),
    "CPILFESL": ("core cpi", "core.csv", "cusr0000sa0l1e"),
}


class SearchArguments(ToolArguments):
    strategy: Literal["datasets", "publications"] = "datasets"
    focus: Literal["default", "history", "revisions", "release", "methodology"] = "default"


_FOCUS = {"default": "", "history": "historical time series", "revisions": "revised data vintage",
          "release": "monthly release", "methodology": "methodology definition"}


def query_for(check, strategy, focus="default"):
    topic = check.topic
    if topic in SERIES:
        code, name, _ = SERIES[topic]
        base = f"{code} {name}"
    elif re.fullmatch(r"[A-Z0-9]{2,8}:[A-Z0-9.\-]{1,16}", topic):
        base = f"{topic} {check.unit} historical closing price"
    else:
        raise ValueError("unsupported_topic")
    suffix = "data CSV JSON" if strategy == "datasets" else "official release table"
    return f"{base} {check.sessionDate} {suffix} {_FOCUS[focus]}".strip()


def _relevant(check, text):
    text = text.lower()
    topic = check.topic
    if topic in SERIES:
        return any(token in text for token in _TERMS.get(topic, (topic.lower(), SERIES[topic][0].lower())))
    ticker = topic.partition(":")[2].lower()
    return bool(re.search(r"(?<!\w)" + re.escape(ticker) + r"(?!\w)", text)
                and re.search("price|historical|daily|close|ohlc", text))


class Downloads(HTMLParser):
    """Discover data links only. Never evaluate scripts or trust a document's base URL."""
    def __init__(self):
        super().__init__()
        self.links = []
        self.skip = False

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip = True
        if tag not in ("a", "link") or self.skip or len(self.links) >= 64:
            return
        href = dict(attrs).get("href") or ""
        if re.search(r"\.(?:csv|json)(?:\?|$)", href, re.I):
            self.links.append(href)

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = False


def _indexed(name, body):
    data = json.loads(body)
    if name == "brave":
        for item in data["web"]["results"][:8]:
            yield item["url"], item.get("title", "")
    elif name == "openalex":
        for entry in data["results"][:8]:
            location = entry.get("primary_location") or {}
            yield location.get("landing_page_url"), entry.get("title") or ""
    elif name == "datacite":
        for item in data["data"][:8]:
            attrs = item["attributes"]
            title = " ".join(row["title"] for row in attrs.get("titles", []))
            for link in (attrs.get("contentUrl") or [])[:3]:
                yield link, title
            yield attrs.get("url"), title


def _handle(check, search):
    return key("agent-web-v1", check.reportId, check.topic, check.sessionDate, check.primary, check.primaryValue,
               check.unit, search.model_dump_json())


def selected_source(source):
    return "web:" + urlsplit(source.url).hostname


def model_view(search):
    """Expose normalized observations, not titles, paths, arbitrary web text or tracking parameters."""
    return [{"host": urlsplit(row.url).hostname, "trust": row.trust, "result": row.result,
             "value": row.value if row.result in ("matched", "conflict", "rounded") else None}
            for row in search.candidates]


class Discovery:
    def __init__(self, engine, reader=None):
        self.engine = engine
        self.reader = reader or WebReader()
        self._locks = [Lock() for _ in range(16)]
        self._catalog = {}
        self._catalog_lock = Lock()

    def _pages(self, host, words, deadline):
        with self._catalog_lock:
            until, links = self._catalog.get(host, (0, ()))
            if monotonic() >= until:
                doc = self.reader.read(f"https://{host}/sitemap.xml", deadline, index=True)
                links = re.findall(r"<loc>([^<>]{1,1024})</loc>", doc.body.decode("utf-8"))
                self._catalog[host] = monotonic() + 3600, links
        for link in links:
            if (link.startswith(f"https://{host}/") and all(w in link for w in words)
                    and (host != "www.philadelphiafed.org" or link.rstrip("/").endswith(words[-1]))):
                yield unescape(link)

    def _revisit(self, check):
        # Never reuse yesterday's value. A previously verified URL earns a new GET only.
        with self.engine.store.connect() as db:
            rows = db.execute("""
                SELECT data FROM research_agent_web_search WHERE topic=? AND searched BETWEEN ? AND ?
                ORDER BY searched DESC LIMIT 6
            """, (check.topic, _iso(self.engine.now() - timedelta(days=45)), _iso(self.engine.now()))).fetchall()
        seen = set()
        for raw, in rows:
            try:
                search = AgentWebSearch.model_validate_json(raw)
                for item in search.candidates:
                    if (item.result in ("matched", "rounded", "conflict") and item.url not in seen
                            and trust_for(item.url, check.topic, check.primary) in ("publisher", "curated")):
                        seen.add(item.url)
                        yield item.url
                        if len(seen) == 2:
                            return
            except ValueError:
                continue

    def _indexes(self, check, strategy, focus):
        token = getenv("RICHMAN_BRAVE_SEARCH_KEY", "").strip()
        if token:
            params = urlencode({"q": query_for(check, strategy, focus), "count": 8, "country": "us"})
            yield "brave", "https://api.search.brave.com/res/v1/web/search?" + params, token
        label = SERIES[check.topic][1] if check.topic in SERIES else check.topic.partition(":")[2] + " historical prices"
        label = (label + " " + _FOCUS[focus]).strip()
        if strategy == "publications":
            params = urlencode({"search": label, "per_page": 8})
            yield "openalex", "https://api.openalex.org/works?" + params, None
        else:
            params = urlencode({"query": label, "resource-type-id": "dataset", "page[size]": 8})
            yield "datacite", "https://api.datacite.org/dois?" + params, None

    def _search(self, check, strategy, allowed, focus="default"):
        deadline = monotonic() + 32
        query = query_for(check, strategy, focus)
        indexes, queue, results, raw = [], [], [], {}
        seen = set()

        def enqueue(link, via, first=False):
            try:
                url = public_url(link)
                if url not in seen:
                    seen.add(url)
                    queue.insert(0 if first else len(queue), (url, via))
            except _ERRORS:
                return

        if strategy == "datasets":
            for link in self._revisit(check):
                enqueue(link, "revisit")
            for host, words in _CATALOGS.get(check.topic, []):
                if not allowed() or monotonic() >= deadline:
                    break
                if "sitemap" not in indexes:
                    indexes.append("sitemap")
                try:
                    for link in self._pages(host, words, deadline):
                        enqueue(link, "sitemap")
                except _ERRORS:
                    continue
        for name, url, token in self._indexes(check, strategy, focus):
            if not allowed() or monotonic() >= deadline:
                break
            indexes.append(name)
            try:
                doc = self.reader.read(url, deadline, brave_key=token)
                for link, title in _indexed(name, doc.body):
                    if isinstance(link, str) and _relevant(check, title + " " + link):
                        enqueue(link, name)
            except _ERRORS:
                continue
        while queue and len(results) < 8 and monotonic() < deadline and allowed():
            url, via = queue.pop(0)
            level = trust_for(url, check.topic, check.primary)
            try:
                if level == "same_origin":
                    raise Blocked("already_used")
                doc = self.reader.read(url, deadline)
                row = assess(url, via, doc, check)
                if row.digest:
                    raw[row.digest] = doc.body
                if doc.mime == "text/html" and via != "link" and not row.digest:
                    parser = Downloads()
                    parser.feed(doc.body.decode("utf-8", "replace"))
                    for href in parser.links:
                        if _relevant(check, href):
                            enqueue(urljoin(url, href), "link", first=True)
            except _ERRORS as exc:
                row = AgentWebSource(url=url, via=via, trust=level,
                                     result="blocked" if isinstance(exc, Blocked) else "unavailable")
            results.append(row)
        return AgentWebSearch(strategy=strategy, query=query, indexes=indexes, candidates=results,
                              searchedAt=self.engine.now()), raw

    def find(self, check, strategy, allowed, focus="default"):
        with self._locks[hash(check.topic) % len(self._locks)]:
            if not allowed():
                return None
            now = self.engine.now()
            with self.engine.store.connect() as db:
                cached = db.execute("""
                    SELECT version,data FROM research_agent_web_search
                    WHERE report_id=? AND topic=? AND searched BETWEEN ? AND ?
                    AND CASE WHEN json_valid(data) THEN json_extract(data,'$.query')=? END
                    ORDER BY rowid DESC LIMIT 1
                """, (check.reportId, check.topic, _iso(now - timedelta(minutes=15)), _iso(now),
                      query_for(check, strategy, focus))).fetchone()
            if cached:
                search = AgentWebSearch.model_validate_json(cached[1])
                if (cached[0] != _handle(check, search) or search.query != query_for(check, strategy, focus)
                        or search.strategy != strategy or not valid_search(search, check)):
                    raise ValueError("invalid_web_archive")
                with self.engine.store.connect() as db:
                    audit_raw(db, search, check)
                return search
            search, raw = self._search(check, strategy, allowed, focus)
            if not allowed():
                return None
            if not valid_search(search, check):
                raise ValueError("invalid_search")
            with self.engine.store.connect() as db:
                db.executemany("INSERT OR IGNORE INTO research_agent_web_raw VALUES(?,?)", raw.items())
                db.execute("INSERT OR IGNORE INTO research_agent_web_search VALUES(?,?,?,?,?)",
                           (_handle(check, search), check.reportId, check.topic, _iso(search.searchedAt),
                            search.model_dump_json()))
            return search

    def tool(self, check, strategy, allowed, focus="default"):
        search = self.find(check, strategy, allowed, focus)
        if not search:
            return ToolOutput(status="error", error="search_disabled")
        return ToolOutput(data={"search": search.model_dump(mode="json"), "version": _handle(check, search)})


def apply_search(check, search):
    check.search = search
    check.checkedAt = max(check.checkedAt, search.searchedAt)
    best = decision(search)
    if best and check.state in ("unavailable", "unsupported"):
        check.alternate = selected_source(best)
        check.attempted.append(check.alternate)
        check.alternateValue = best.value
        check.state = best.result
        check.reason = None


def validate_step(step, check, task):
    search = AgentWebSearch.model_validate(step.output["search"])
    best = decision(search)
    args = SearchArguments.model_validate(step.arguments)
    return (step.requestedBy == "model" and not step.evidenceIds
            and step.arguments == args.model_dump(mode="json") and args.strategy == search.strategy
            and step.output == {"search": search.model_dump(mode="json"), "version": _handle(check, search)}
            and search.query == query_for(check, search.strategy, args.focus)
            and (task.origin.reportAsOf or task.origin.asOf) <= search.searchedAt <= task.modelCalls[-1].startedAt
            and (not best or best.result != "conflict") and valid_search(search, check))


def audit_searches(db, task, check):
    searches = [AgentWebSearch.model_validate(step.output["search"]) for step in task.steps
                if step.tool == "search_sources" and step.status == "ok"]
    if check.search:
        searches.append(check.search)
    for search in searches:
        row = db.execute("""
            SELECT data FROM research_agent_web_search WHERE version=? AND topic=? AND report_id=?
        """, (_handle(check, search), check.topic, check.reportId)).fetchone()
        if not row or AgentWebSearch.model_validate_json(row[0]) != search:
            raise ValueError("web_search_version")
        audit_raw(db, search, check)
