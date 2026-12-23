"""Private, append-only article versions and a durable, rate-limited retrieval queue."""
import asyncio
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
import logging
import re
import sqlite3
from threading import Lock
from time import monotonic
from typing import Literal
from urllib.parse import urlsplit
from uuid import uuid4

from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool
from urllib3.exceptions import HTTPError

from .models import ArchivedNews, ArticleReference, News, UtcDatetime
from .news_content import Content, Story, article_url, check_news_host, download, normalized, pending_stories
from .research_analysis import TOPICS, _canonical_url, key
from .research_models import EvidenceItem, Input
from .research_materials import MaterialExcerpt, ResearchMaterial


LOG = logging.getLogger(__name__)
SCHEMA = """
CREATE TABLE IF NOT EXISTS news_article(
    id TEXT PRIMARY KEY, url TEXT NOT NULL, current INTEGER, state TEXT NOT NULL,
    due TEXT, attempts INTEGER NOT NULL DEFAULT 0, issue TEXT, lease TEXT
);
CREATE INDEX IF NOT EXISTS news_due ON news_article(due) WHERE due IS NOT NULL;
CREATE TABLE IF NOT EXISTS news_manual(
    seq INTEGER PRIMARY KEY, article TEXT NOT NULL UNIQUE REFERENCES news_article(id)
);
CREATE TABLE IF NOT EXISTS news_tag(
    article TEXT NOT NULL REFERENCES news_article(id), source TEXT NOT NULL, instrument TEXT NOT NULL,
    observed TEXT NOT NULL, nature TEXT NOT NULL,
    PRIMARY KEY (article,source,instrument)
);
CREATE TABLE IF NOT EXISTS news_version(
    seq INTEGER PRIMARY KEY, article TEXT NOT NULL REFERENCES news_article(id),
    captured TEXT NOT NULL, published TEXT NOT NULL, title TEXT NOT NULL, publisher TEXT NOT NULL,
    author TEXT NOT NULL, summary TEXT NOT NULL, body TEXT NOT NULL, digest TEXT NOT NULL, origin TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS news_history ON news_version(article,seq);
CREATE VIRTUAL TABLE IF NOT EXISTS news_text USING fts5(
    title,summary,body,content='news_version',content_rowid='seq',tokenize='trigram'
);
CREATE TRIGGER IF NOT EXISTS news_index AFTER INSERT ON news_version BEGIN
    INSERT INTO news_text(rowid,title,summary,body) VALUES(new.seq,new.title,new.summary,new.body);
END;
CREATE TABLE IF NOT EXISTS news_import(kind TEXT PRIMARY KEY, cursor INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS news_budget(day TEXT PRIMARY KEY, requests INTEGER NOT NULL);
"""
type State = Literal["pending", "ready", "retry", "failed", "fetching"]
FIRST_READS_PER_RECHECK = 4


class ArticleVersion(BaseModel):
    id: str
    version: str
    capturedAt: UtcDatetime
    publishedAt: UtcDatetime
    url: str
    title: str
    publisher: str
    author: str
    summary: str
    origin: Literal["feed", "page", "metadata"]
    sources: list[str]
    instruments: list[str]
    state: State
    attempts: int
    issue: str | None
    nextAttemptAt: UtcDatetime | None
    current: bool
    prioritized: bool


class ArticleDetail(ArticleVersion):
    body: str
    versions: list[str]


class ArticleStats(BaseModel):
    counts: dict[State, int]
    withBody: int
    versions: int
    blockedHosts: int
    virtualDns: int


class ArticlePage(BaseModel):
    enabled: bool
    aihotEnabled: bool
    items: list[ArticleVersion]
    hasMore: bool
    dailyLimit: int
    requests: int
    stats: ArticleStats


class RetryTarget(Input):
    id: str = Field(pattern=r"^[a-f0-9]{64}$")
    version: str = Field(pattern=r"^[1-9][0-9]{0,18}$")


class RetryPage(Input):
    items: list[RetryTarget] = Field(min_length=1, max_length=20)


class RetrySummary(BaseModel):
    queued: int
    skipped: int


class AddressCheck(RetryTarget):
    result: Literal["public", "virtual_dns", "blocked_host", "unavailable", "skipped"]


class AddressReview(BaseModel):
    checkedAt: UtcDatetime
    items: list[AddressCheck]


def identity(url):
    return sha256(_canonical_url(article_url(url)).encode()).hexdigest()


def _append(db, article, now, published, title, publisher, content, origin):
    body = normalized(content.body)
    digest = sha256(body.encode()).hexdigest()
    version = db.execute("""INSERT INTO news_version(article,captured,published,title,publisher,author,
        summary,body,digest,origin) VALUES(?,?,?,?,?,?,?,?,?,?)""",
        (article, now, published, title, publisher, content.author[:200], content.summary, body, digest, origin)).lastrowid
    db.execute("UPDATE news_article SET current=? WHERE id=?", (version, article))


def _observe(db, story: Story, now):
    try:
        url = article_url(story.url)
        article = identity(url)
    except ValueError:
        return
    published = story.published.astimezone(UTC).isoformat()
    if published > now or not story.title.strip() or story.source == "demo":
        return
    db.execute("INSERT OR IGNORE INTO news_article(id,url,state,due) VALUES(?,?,'pending',?)", (article, url, now))
    db.executemany("INSERT OR IGNORE INTO news_tag VALUES(?,?,?,?,?)",
                   [(article, story.source, asset, now, story.nature) for asset in story.instruments or ("",)])
    prior = db.execute("""SELECT digest,title,origin,published,author,summary FROM news_version
        WHERE seq=(SELECT current FROM news_article WHERE id=?)""", (article,)).fetchone()
    content = story.content
    body = normalized(content.body)
    title = normalized(story.title)[:500]
    if prior:
        digest, old_title, origin, previous_date, author, summary = prior
        if published < previous_date:
            return
        if body:
            if (sha256(body.encode()).hexdigest() == digest and title == old_title
                    and (not content.author or content.author == author) and (not content.summary or content.summary == summary)):
                return
            content = Content(body, content.summary, content.author or author)
        elif published > previous_date and origin != "metadata":
            # An updated incident with no text needs a new body. Preserve the old snapshot.
            db.execute("""UPDATE news_article SET state='pending',due=?,lease=NULL,attempts=0,issue=NULL
                          WHERE id=?""", (now, article))
        elif origin != "metadata" or (title == old_title and (not content.summary or content.summary == summary)):
            return
    _append(db, article, now, published, title, story.publisher[:200], content, "feed" if body else "metadata")
    if body:
        db.execute("""UPDATE news_article SET state='ready',due=NULL,issue=NULL,lease=NULL,attempts=0
                      WHERE id=?""", (article,))
        db.execute("DELETE FROM news_manual WHERE article=?", (article,))


class Paused(Exception):
    pass


class NewsArchive:
    def __init__(self, store, integrations, clock, *, offline, public_store=None):
        self.store = store
        self.public_store = public_store or store
        self.imported = set()
        self.seeded_radar = False
        self.integrations = integrations
        self.clock = clock
        self.offline = offline
        self._checking = Lock()
        self._first_reads = 0

    @property
    def enabled(self):
        return not self.offline and self.integrations.values.get("newsArchiveEnabled") == "1"

    @property
    def aihot(self):
        config = self.integrations.values
        return config.get("aihotEnabled") == "1" and config.get("RICHMAN_RADAR_ENABLED") == "1"

    @property
    def limit(self):
        return int(self.integrations.values.get("newsDailyLimit", "200"))

    @contextmanager
    def collecting(self):
        if not self.enabled:
            yield
            return
        items = []
        token = pending_stories.set(items)
        try:
            yield
        finally:
            pending_stories.reset(token)
            self.save(items)

    def save(self, items):
        if not items or not self.enabled:
            return
        now = self.clock().astimezone(UTC).isoformat()
        try:
            with self.store.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                for item in items:
                    if not item.source.startswith("aihot") or self.aihot:
                        _observe(db, item, now)
        except sqlite3.Error:
            LOG.exception("Could not archive news batch")

    def _reserve(self, article, token):
        day = self.clock().astimezone(UTC).date().isoformat()
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if (not self.enabled or not self._allowed(db, article)
                    or not db.execute("SELECT 1 FROM news_article WHERE id=? AND lease=?", (article, token)).fetchone()):
                raise Paused
            if not db.execute("""INSERT INTO news_budget VALUES(?,1) ON CONFLICT(day)
                                 DO UPDATE SET requests=requests+1 WHERE requests<?""", (day, self.limit)).rowcount:
                raise Paused

    def _allowed(self, db, article):
        return self.aihot or db.execute("""SELECT 1 FROM news_tag WHERE article=?
            AND source NOT LIKE 'aihot%'""", (article,)).fetchone() is not None

    @staticmethod
    def _enqueue(db, article, now):
        db.execute("""UPDATE news_article SET due=?,state='pending',issue=NULL,attempts=0 WHERE id=?""",
                   (now, article))
        db.execute("INSERT OR IGNORE INTO news_manual(article) VALUES(?)", (article,))

    def _retry_data(self, db, item: RetryTarget):
        if not self.enabled:
            raise Paused
        row = db.execute("""SELECT a.url,a.issue FROM news_article a JOIN news_version v ON v.seq=a.current
            WHERE a.id=? AND CAST(v.seq AS TEXT)=? AND a.state='failed' AND v.origin='metadata'
            AND a.lease IS NULL""", (item.id, item.version)).fetchone()
        return row if row and self._allowed(db, item.id) else None

    def check_addresses(self, batch: RetryPage) -> AddressReview:
        """Recheck failed original hosts on demand, without a write transaction or a page fetch."""
        if not self.enabled or not self._checking.acquire(blocking=False):
            raise Paused
        try:
            deadline = monotonic() + 6
            hosts = {}
            items = []
            with self.store.connect() as db:
                for item in batch.items:
                    row = self._retry_data(db, item)
                    result = "skipped"
                    if row and row[1] in ("blocked_host", "virtual_dns"):
                        try:
                            host = urlsplit(article_url(row[0])).hostname
                        except ValueError:
                            host = None
                        if host and host not in hosts and monotonic() < deadline:
                            hosts[host] = check_news_host(host)
                        result = hosts.get(host, "unavailable")
                    items.append(AddressCheck(**item.model_dump(), result=result))
            return AddressReview(checkedAt=self.clock().astimezone(UTC), items=items)
        finally:
            self._checking.release()

    def retry_page(self, batch: RetryPage) -> RetrySummary:
        """Only retry displayed, still-failed metadata. Never resolve a supplied URL."""
        if not self.enabled:
            raise Paused
        now = self.clock().astimezone(UTC).isoformat()
        queued = 0
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for item in batch.items:
                if self._retry_data(db, item):
                    self._enqueue(db, item.id, now)
                    queued += 1
        return RetrySummary(queued=queued, skipped=len(batch.items) - queued)

    def retry(self, article):
        if not self.enabled:
            raise Paused
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT state FROM news_article WHERE id=?", (article,)).fetchone()
            if not row:
                return False
            if row[0] == "fetching" or not self._allowed(db, article):
                raise Paused
            self._enqueue(db, article, self.clock().astimezone(UTC).isoformat())
            return True

    def _seed(self, now):
        # Read existing evidence in bounded batches. A download today must never
        # be backdated to the publication time or written into an old report.
        if self.aihot and not self.seeded_radar:
            from .aihot_feeds import FEEDS, clean_url
            from .research_radar_feeds import read_document
            stories = []
            with self.public_store.connect() as db:
                for source, feed in FEEDS.items():
                    if doc := read_document(db, source, now):
                        stories.extend(Story(item.url, item.title, feed["name"], f"aihot:{source}", item.at,
                                             nature="official") for item in doc.headlines
                                       if clean_url(source, item.url) == item.url)
            self.save(stories)
            self.seeded_radar = True
        for category in (("other", "aihot") if self.aihot else ("other",)):
            if category in self.imported:
                continue
            with self.store.connect() as db:
                db.execute("BEGIN IMMEDIATE")
                position = db.execute("SELECT cursor FROM news_import WHERE kind=?", (category,)).fetchone()
                if position and not position[0]:
                    self.imported.add(category)
                    continue
                rows = db.execute("""SELECT rowid,data FROM research_evidence WHERE rowid<? AND json_valid(data)
                    AND json_extract(data,'$.kind')='news' AND json_extract(data,'$.source')!='demo'
                    AND (json_extract(data,'$.source') LIKE 'aihot%')=? ORDER BY rowid DESC LIMIT 100""",
                    (position[0] if position else 2**63-1, category == "aihot")).fetchall()
                for _, raw in rows:
                    try:
                        item = EvidenceItem.model_validate_json(raw)
                        if not item.url or not item.publishedAt or db.execute(
                                "SELECT 1 FROM news_article WHERE id=?", (identity(item.url),)).fetchone():
                            continue
                    except ValueError:
                        continue
                    _observe(db, Story(item.url, item.title, item.detail or item.source, item.source, item.publishedAt,
                                       tuple(item.instruments), nature=item.nature or "report"), now.isoformat())
                db.execute("INSERT OR REPLACE INTO news_import VALUES(?,?)",
                           (category, rows[-1][0] if len(rows) == 100 else 0))

    def step(self):
        if not self.enabled:
            return
        now = self.clock().astimezone(UTC)
        self._seed(now)
        token = uuid4().hex
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if _usage(db, now) >= self.limit:
                return
            # Manual requests go first in submission order, with the same budget, leases and source gates.
            args = (now.isoformat(), self.aihot)
            eligible = """a.due<=? AND (? OR EXISTS(SELECT 1 FROM news_tag t
                WHERE t.article=a.id AND t.source NOT LIKE 'aihot%'))"""
            row = db.execute(f"""SELECT a.id,a.url,a.attempts FROM news_manual m
                JOIN news_article a ON a.id=m.article WHERE {eligible} ORDER BY m.seq LIMIT 1""", args).fetchone()
            if not row:
                # A flood of 24-hour rechecks must not block new disclosures.
                # Keep FIFO within each class and leave room for revisions.
                prefer_new = self._first_reads < FIRST_READS_PER_RECHECK
                row = db.execute(f"""
                    SELECT a.id,a.url,a.attempts,v.origin='metadata'
                    FROM news_article a JOIN news_version v ON v.seq=a.current
                    WHERE {eligible}
                    ORDER BY ((v.origin='metadata')=?) DESC,a.due,a.rowid LIMIT 1
                """, (*args, prefer_new)).fetchone()
                if row:
                    self._first_reads = self._first_reads + 1 if row[3] else 0
            if not row:
                return
            article, url, attempts = row[:3]
            db.execute("UPDATE news_article SET state='fetching',lease=?,due=? WHERE id=?",
                       (token, (now + timedelta(minutes=2)).isoformat(), article))
        content = None
        issue = None
        try:
            content = download(url, lambda: self._reserve(article, token),
                               self.integrations.values.get("RICHMAN_SEC_USER_AGENT", ""))
        except Paused:
            issue = "paused"
        except ValueError as exc:
            reason = str(exc)
            issue = reason if reason in {"no_body", "format", "too_large", "sec_contact", "blocked_host", "virtual_dns",
                                         "redirect_limit", "invalid_url"} or reason.startswith("http_") else "invalid_url"
        except (OSError, HTTPError):
            issue = "network"
        now = self.clock().astimezone(UTC)
        with self.store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""SELECT published,title,publisher,author,summary,digest FROM news_version
                JOIN news_article ON current=seq WHERE id=? AND lease=?""", (article, token)).fetchone()
            if not row:
                return
            published, title, publisher, author, summary, digest = row
            paused = not self.enabled or not self._allowed(db, article) or issue == "paused"
            if not paused:
                db.execute("DELETE FROM news_manual WHERE article=?", (article,))
            if paused:
                state, due, issue = "pending", now, None
            elif content:
                body = normalized(content.body)
                if sha256(body.encode()).hexdigest() != digest:
                    _append(db, article, now.isoformat(), published, title, publisher,
                            Content(body, content.summary or summary, content.author or author), "page")
                state, attempts = "ready", 0
                due = now + timedelta(days=1) if now - datetime.fromisoformat(published) < timedelta(days=7) else None
            else:
                attempts += 1
                state, due = "failed", None
                if attempts <= 3 and issue not in {"blocked_host", "virtual_dns", "invalid_url", "too_large", "format", "sec_contact"}:
                    state, due = "retry", now + timedelta(minutes=(5, 30, 180)[attempts - 1])
            db.execute("""UPDATE news_article SET state=?,due=?,attempts=?,issue=?,lease=NULL WHERE id=?""",
                       (state, due.isoformat() if due else None, attempts, issue, article))

    async def run(self):
        while True:
            if self.enabled:
                worker = asyncio.create_task(run_in_threadpool(self.step))
                try:
                    await asyncio.shield(worker)
                except asyncio.CancelledError:
                    await asyncio.gather(worker, return_exceptions=True)
                    raise
                except Exception:
                    LOG.exception("Article retrieval iteration failed")
            await asyncio.sleep(int(self.integrations.values.get("newsIntervalSeconds", "15")) if self.enabled else 3)

    def links(self, news: list[News]) -> dict[str, ArchivedNews]:
        """Match the displayed publication, even when its URL is reused by a newer story."""
        if self.offline or not news:
            return {}
        links = {}
        try:
            with self.store.connect() as db:
                db.execute("BEGIN")
                for item in news:
                    try:
                        article = identity(str(item.url))
                    except ValueError:
                        continue
                    row = db.execute("""SELECT seq,origin FROM news_version
                        WHERE article=? AND published=? AND title=? ORDER BY seq DESC LIMIT 1""",
                        (article, item.publishedAt.astimezone(UTC).isoformat(), normalized(item.title)[:500])).fetchone()
                    if row:
                        links[item.id] = ArchivedNews(id=article, version=str(row[0]), hasBody=row[1] != "metadata")
        except sqlite3.Error:
            LOG.exception("Could not resolve archived news links")
            return {}
        return links

    def excerpt(self, db, url, at):
        try:
            article = identity(url)
        except ValueError:
            return None
        cutoff = at.astimezone(UTC).isoformat()
        row = db.execute("""SELECT seq,substr(body,1,2400) FROM news_version
            WHERE article=? AND captured<=? AND published<=? ORDER BY seq DESC LIMIT 1""",
            (article, cutoff, cutoff)).fetchone()
        if not row or not row[1]:
            return None
        return _excerpt(article, row[0], row[1], url)

    def workspace(self, question, assets, through):
        """Only use the most recent version already captured by the requested instant."""
        if not self.enabled:
            return []
        words = re.findall(r"[A-Za-z0-9]{3,}|[㐀-鿿]{2,}", question.lower())
        terms = list(dict.fromkeys(term for term in words if term not in {"the", "and", "news", "新闻", "分析"}))[:8]
        for topic, aliases in TOPICS.items():
            if topic in question:
                terms.extend(aliases)
        cutoff = through.astimezone(UTC).isoformat()
        filters, args = [], []
        if assets:
            filters.append("EXISTS(SELECT 1 FROM news_tag WHERE article=a.id AND observed<=? AND instrument IN ("
                           + ",".join("?" for _ in assets) + "))")
            args.extend([cutoff, *assets])
        filters.extend(_text_filter(term, args) for term in terms)
        if not filters:
            return []
        results = []
        with self.store.connect() as db:
            rows = db.execute(f"""SELECT a.id,a.url,v.seq,v.title,v.publisher,v.published,v.captured,v.body
                FROM news_version v JOIN news_article a ON a.id=v.article WHERE v.origin!='metadata'
                AND v.seq=(SELECT max(seq) FROM news_version WHERE article=a.id AND captured<=? AND published<=?)
                AND ({" OR ".join(filters)}) ORDER BY v.published DESC,v.seq DESC LIMIT 6""",
                (cutoff, cutoff, *args))
            for article, url, seq, title, publisher, published, captured, body in rows:
                tags = db.execute("""SELECT source,instrument,nature FROM news_tag
                    WHERE article=? AND observed<=? ORDER BY observed,rowid""", (article, cutoff)).fetchall()
                instruments = sorted({tag[1] for tag in tags if tag[1]})
                lower = body.lower()
                hit = next((lower.find(term) for term in terms if term in lower), 0)
                start = max(0, hit-600)
                excerpt = _excerpt(article, seq, body[start:start+2400], url)
                results.append(EvidenceItem(
                    id=key("news-archive", article, seq, start, excerpt.text, tags), title=title, kind="news",
                    source=tags[0][0], url=url, publishedAt=published, observedAt=captured,
                    instruments=instruments, detail=publisher, nature=tags[0][2],
                    material=ResearchMaterial(excerpts=[excerpt]),
                ))
        return results

    def enrich(self, items, at):
        if not self.enabled:
            return items
        result = []
        with self.store.connect() as db:
            db.execute("BEGIN")
            for item in items:
                if item.kind == "news" and item.url and (excerpt := self.excerpt(db, item.url, at)):
                    material = item.material or ResearchMaterial()
                    material = material.model_copy(update={"excerpts": [excerpt, *material.excerpts]})
                    item = item.model_copy(update={"id": key(item.id, excerpt.label, excerpt.text),
                                                  "material": material, "observedAt": at})
                result.append(item)
        return result


def _excerpt(article, seq, text, url):
    return MaterialExcerpt(label=f"新闻正文 · 版本 {seq}", text=text, url=url,
                           archive=ArticleReference(id=article, version=str(seq)))


def _usage(db, now):
    row = db.execute("SELECT requests FROM news_budget WHERE day=?", (now.date().isoformat(),)).fetchone()
    return row[0] if row else 0


_FIELDS = """a.id, a.url, a.state, a.issue, a.attempts, a.due AS nextAttemptAt,
    EXISTS(SELECT 1 FROM news_manual m WHERE m.article=a.id) AS prioritized,
    v.seq = a.current AS current, CAST(v.seq AS TEXT) AS version, v.captured AS capturedAt,
    v.published AS publishedAt, v.title, v.publisher, v.author, substr(v.summary,1,450) AS summary, v.origin"""


def _tags(db, article):
    tags = db.execute("SELECT source,instrument FROM news_tag WHERE article=?", (article,)).fetchall()
    return dict(sources=sorted({t[0] for t in tags}), instruments=sorted({t[1] for t in tags if t[1]}))


def _stats(db) -> ArticleStats:
    # One state per URL, independently of the active filters. A failed recheck can still have a body.
    counts = dict.fromkeys(("pending", "fetching", "ready", "retry", "failed"), 0)
    bodies = blocked = mapped = 0
    for state, total, archived, rejected, virtual in db.execute("""
        SELECT a.state,count(*),count(*) FILTER(WHERE v.origin!='metadata'),
            count(*) FILTER(WHERE a.issue='blocked_host'),count(*) FILTER(WHERE a.issue='virtual_dns')
        FROM news_article a JOIN news_version v ON a.current=v.seq GROUP BY a.state
    """):
        counts[state] = total
        bodies += archived
        blocked += rejected
        mapped += virtual
    return ArticleStats(counts=counts, withBody=bodies, versions=db.execute("SELECT count(*) FROM news_version").fetchone()[0],
                        blockedHosts=blocked, virtualDns=mapped)


def _text_filter(term, args):
    if len(term) < 3:
        args.append(term.lower())
        return "instr(lower(title || char(10) || summary || char(10) || body), ?) > 0"
    args.append('"' + term.replace('"', '""') + '"')
    return "seq IN (SELECT rowid FROM news_text WHERE news_text MATCH ?)"


def search(archive, q="", instrument="", source="", topic="", start: date | None = None, end: date | None = None,
           state=None, offset=0, limit=20):
    where, args = [], []
    if q.strip():
        where.append(_text_filter(q.strip(), args))
    if topic:
        where.append("(" + " OR ".join(_text_filter(term, args) for term in TOPICS[topic]) + ")")
    if instrument:
        where.append("EXISTS(SELECT 1 FROM news_tag t WHERE t.article=a.id AND t.instrument=? COLLATE NOCASE)")
        args.append(instrument)
    if source:
        where.append("""(instr(lower(v.publisher),lower(?)) OR EXISTS(
            SELECT 1 FROM news_tag t WHERE t.article=a.id AND instr(lower(t.source),lower(?))))""")
        args.extend([source, source])
    if start:
        where.append("v.published>=?")
        args.append(start.isoformat())
    if end:
        where.append("substr(v.published,1,10)<=?")
        args.append(end.isoformat())
    if state:
        where.append("a.state=?")
        args.append(state)
    # One result per URL, pointing to the newest *matching* revision, even for old text.
    predicate = " AND ".join(where) or "1"
    with archive.store.connect() as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        rows = db.execute(f"""WITH hits AS (
            SELECT max(v.seq) AS seq FROM news_version v JOIN news_article a ON a.id=v.article
            WHERE {predicate} GROUP BY v.article
        ) SELECT {_FIELDS} FROM hits h JOIN news_version v ON h.seq=v.seq JOIN news_article a ON a.id=v.article
          ORDER BY v.published DESC,v.seq DESC LIMIT ? OFFSET ?""", (*args, limit + 1, offset)).fetchall()
        return ArticlePage(enabled=archive.enabled, aihotEnabled=archive.aihot, dailyLimit=archive.limit,
                           requests=_usage(db, archive.clock()), stats=_stats(db),
                           hasMore=len(rows) > limit, items=[ArticleVersion(**row, **_tags(db, row["id"]))
                                                           for row in rows[:limit]])


def detail(archive, article, version=None):
    with archive.store.connect() as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        row = db.execute(f"""SELECT {_FIELDS},v.body,v.summary AS full_summary FROM news_article a
            JOIN news_version v ON a.id=v.article WHERE a.id=? AND v.seq=coalesce(?,a.current)""",
            (article, version)).fetchone()
        if not row:
            return None
        versions = [str(r[0]) for r in db.execute("SELECT seq FROM news_version WHERE article=? ORDER BY seq DESC",
                                                 (article,))]
        values = dict(row)
        values["summary"] = values.pop("full_summary")
        return ArticleDetail(**values, **_tags(db, article), versions=versions)
