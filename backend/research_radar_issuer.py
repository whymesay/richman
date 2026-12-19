"""Use a complete, matched NVIDIA quarterly release already carried by the official RSS."""
from datetime import UTC, timedelta
from email.utils import parsedate_to_datetime
import xml.etree.ElementTree as ET

from .market import NEW_YORK
from .research_nvidia import latest_nvidia_quarter
from .research_public import (PublicSnapshot, _retain_issuer, checked_history, nvidia_report,
                              quarter_anchor, snapshot_feed)
from .research_statement_tables import MONTHS

SOURCE = "nvidia_ir"


def embedded_quarter(body, headlines, now):
    # Invoked only for the fixed NVIDIA press feed after XML validation and
    # AIHOT's publication/URL filter. Never request a URL supplied by the feed.
    day = now.astimezone(NEW_YORK).date()
    quarter = latest_nvidia_quarter(day)
    links = {quarter.url, quarter.url.rstrip("/")}
    candidates = [h for h in headlines if h.title == quarter.title and h.url in links
                  and not h.updatedOnly and now - timedelta(days=8) < h.at <= now]
    if len(candidates) != 1:
        return None
    headline = candidates[0]
    items = [item for item in ET.fromstring(body).findall("./channel/item")
             if item.findtext("title") == quarter.title or item.findtext("link") in links]
    if len(items) != 1:
        return None
    item = items[0]
    for field in ("title", "link", "guid", "contentType", "pubDate", "content"):
        if len(item.findall(field)) != 1 or len(item.find(field)):
            return None
    if (item.findtext("link") != headline.url or item.findtext("guid") != headline.url
            or item.findtext("title") != headline.title or item.findtext("contentType") != "releases"):
        return None
    stamp = parsedate_to_datetime(item.findtext("pubDate"))
    if not stamp.tzinfo or stamp.astimezone(UTC) != headline.at:
        return None
    if modified := item.findtext("modDate"):
        updated = parsedate_to_datetime(modified)
        if not updated.tzinfo or not stamp <= updated <= now:
            return None
    published = stamp.astimezone(NEW_YORK).date()
    text = item.findtext("content").strip()
    if text.startswith("<![CDATA[") and text.endswith("]]>"):
        text = text[9:-3]
    if len(text.encode()) > 1_000_000 or quarter.title in text:
        return None
    # RSS carries the canonical title and date separately from the HTML tables.
    date_text = f"{MONTHS[published.month - 1]} {published.day}, {published.year}"
    document = f"<h1>{quarter.title}</h1> <time>{date_text}</time> {text}".encode()
    batch = nvidia_report(document, quarter, day)
    if (not batch.facts or any(f.filed != published or f.url != quarter.url for f in batch.facts)
            or not checked_history(batch, now.date())):
        return None
    return batch


def accept_quarter(db, batch, now):
    """One transaction with the subscription. No overwrite of a revision or in-flight sync."""
    row = db.execute("SELECT state,attempted,data IS NOT NULL FROM public_research_feed WHERE source_key=?",
                     (SOURCE,)).fetchone()
    if row and (row[0] == "refreshing" or (row[1] and row[1] >= now.isoformat())):
        return False
    prior = snapshot_feed(db, SOURCE, now)
    current = quarter_anchor(SOURCE, batch.facts)
    if not current or (row and row[2] and (not prior.batch or not prior.fetchedAt)):
        return False
    if prior.batch:
        end = quarter_anchor(SOURCE, prior.batch.facts)
        if not end or end >= current or not prior.fetchedAt:
            return False
        batch.previous = PublicSnapshot(fetchedAt=prior.fetchedAt, facts=prior.batch.facts)
        _retain_issuer(db, SOURCE, now, prior, batch)
    stamp = now.isoformat()
    after = now + timedelta(hours=72)
    db.execute("""
        INSERT INTO public_research_feed(source_key,state,fetched,attempted,next_attempt,data)
        VALUES(?,'ok',?,?,?,?)
        ON CONFLICT(source_key) DO UPDATE SET state='ok',fetched=excluded.fetched,
            attempted=excluded.attempted,next_attempt=excluded.next_attempt,data=excluded.data
    """, (SOURCE, stamp, stamp, max(prior.nextAttempt or after, after).isoformat(), batch.model_dump_json()))
    return True
