"""Local headline reader adapted from AIHOT's RSS/Atom parser (see backend/licenses/aihot/NOTICE)."""
from datetime import datetime
from itertools import islice
import json
from pathlib import Path
import re
from urllib.parse import urljoin, urlsplit, urlunsplit
import xml.etree.ElementTree as ET

from pydantic import BaseModel

from .news_content import Story, feed_content, pending_stories
from .models import UtcDatetime
from .research_materials import MaterialHTML, NoDoctype
from .research_sources import _published_at

FEEDS = json.loads(Path(__file__).with_name("radar_feeds.json").read_text(encoding="utf-8"))
_XML_BASE = "{http://www.w3.org/XML/1998/namespace}base"


class Headline(BaseModel):
    title: str
    url: str
    at: UtcDatetime
    updatedOnly: bool


def clean_url(source, value):
    if not isinstance(value, str) or len(value) > 650 or re.search(r"[\s\\\x00-\x1f]", value):
        return None
    try:
        url = urlsplit(value)
        if url.scheme != "https" or url.netloc.lower() not in FEEDS[source]["hosts"]:
            return None
        query = "&".join(q for q in url.query.split("&") if not q.lower().startswith(("utm_", "fbclid=", "gclid=")))
        return urlunsplit(("https", url.netloc.lower(), url.path, query, ""))
    except ValueError:
        return None


def _date(value: str | None) -> datetime | None:
    if not value or len(value) > 80:
        return None
    value = re.sub(r"星期[一二三四五六日天]", "", value).strip()
    return _published_at(value) or _published_at(value, rfc2822=True)


def _link(entry, base, atom):
    if atom:
        links = entry.findall("{*}link")
        if not links:
            return None
        link = next((node for node in links if node.get("rel") in (None, "", "alternate")), links[0])
        base = urljoin(urljoin(base, entry.get(_XML_BASE, "")), link.get(_XML_BASE, ""))
        href = link.get("href") or link.text
    else:
        href = entry.findtext("{*}link")
        if not href:
            # RSS identifiers are not necessarily URLs. Never resolve opaque IDs as paths.
            return entry.findtext("{*}guid")
    return urljoin(base, href.strip()) if href and href.strip() else None


def _title(entry, atom):
    node = entry.find("{*}title")
    if node is None:
        return ""
    if atom and node.get("type", "text") == "text":
        # Plain Atom text preserves literal angle brackets and escaped markup.
        text = "".join(node.itertext())
    else:
        markup = ET.tostring(node, encoding="unicode", method="html") if len(node) else node.text or ""
        text = " ".join(MaterialHTML(markup).parts)
    return " ".join(re.sub(r"[\x00-\x1f\u202a-\u202e\u2066-\u2069]", " ", text).split())[:420]


def parse_titles(source: str, body: bytes, now: datetime) -> list[Headline]:
    if source not in FEEDS:
        raise ValueError("unknown_feed")
    if len(body) > 1_500_000 or re.search(rb"<!\s*(DOCTYPE|ENTITY)|\x00", body, re.I):
        raise ValueError("unsafe_xml")
    try:
        root = ET.fromstring(body, parser=ET.XMLParser(target=NoDoctype()))
    except (ET.ParseError, LookupError):
        raise ValueError("invalid_feed") from None
    kind = root.tag.rsplit("}", 1)[-1].lower()
    atom = kind == "feed"
    if kind == "rss" and (channel := root.find("{*}channel")) is not None:
        entries = channel.iterfind("{*}item")
    elif kind == "rdf":
        entries = root.iterfind("{*}item")
    elif atom:
        entries = root.iterfind("{*}entry")
    else:
        raise ValueError("invalid_feed")

    base = urljoin(FEEDS[source]["url"], root.get(_XML_BASE, "")) if atom else FEEDS[source]["url"]
    items = {}
    stories = {}
    pending = pending_stories.get()
    has_entries = False
    for entry in islice(entries, 100):
        has_entries = True
        try:
            url = clean_url(source, _link(entry, base, atom))
        except ValueError:
            continue
        if not url or not (title := _title(entry, atom)):
            continue
        if atom:
            published = _date(entry.findtext("{*}published"))
            updated = _date(entry.findtext("{*}updated"))
        else:
            published = _date(entry.findtext("{*}pubDate") or entry.findtext("{*}date")
                              or entry.findtext("{*}published"))
            updated = None
        # Outage resolution may be a revision of an existing incident.
        revision = updated is not None and (not published or (source in ("cloud", "azure") and updated > published))
        at = updated if revision else published
        if not at or at > now:
            continue
        if url not in items or items[url].at < at:
            items[url] = Headline(title=title, url=url, at=at, updatedOnly=revision)
            if pending is not None:
                stories[url] = Story(url, title, FEEDS[source]["name"], f"aihot:{source}", at,
                                     content=feed_content(entry, atom), nature="official")
    if pending is not None:
        pending.extend(stories.values())
    if has_entries and not items:
        raise ValueError("aihot_empty")
    return sorted(items.values(), key=lambda item: item.at, reverse=True)[:25]
