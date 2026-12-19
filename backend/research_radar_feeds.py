"""Fixed official endpoints only. No model calls and no article crawling in the feed reader."""
from datetime import UTC, date, datetime, timedelta
import json
from pathlib import Path
import re
import shutil
import subprocess
from urllib.parse import urlsplit, urlunsplit
import xml.etree.ElementTree as ET

import httpx
from pydantic import BaseModel, Field, FiniteFloat

from .models import UtcDatetime
from . import research_radar_weather as weather
from .research_grid import GRID_URL, FRESH, LoadSignal, confirmed_normal, interval_signals, load_signal, parse_grid
from .research_funding import Funding, IORB_URL, SOFR_URL, iorb_observations, parse_funding, sofr_export
from .research_grid_outlook import Outlook, outlooks
from .research_grid_replay import DOM_URL, parse_dom, retain_hours
from .research_public import (DocumentValidator, _Meter, _QuotaReached, _Unchanged, _pauses,
                              _provider, download_range, refresh_feed, snapshot_feed)
from .research_radar_calendar import Publication, next_window, publication
from . import research_chip_market as chips
from .research_radar_issuer import accept_quarter, embedded_quarter
from .research_radar_store import active, data_left, policy, request_guard
from .research_sources import _fetch

ROOT = Path(__file__).resolve().parents[1]
FORK = ROOT / ".aihot-upstream"
READER = FORK / "scripts/richman-feed.ts"
FEEDS = json.loads((ROOT / "backend/radar_feeds.json").read_text())
URLS = {"chips": chips.SOX_URL, "grid": GRID_URL, "dom": DOM_URL, "funding": SOFR_URL, "weather": weather.URL, **{k: v["url"] for k, v in FEEDS.items()}}
# Public cache refreshes re-use the terminal's existing clients and validation.
PUBLIC = {
    "fred": ("FRED · 季调 CPI 与失业率", 168),
    "treasury": ("美国财政部 · 名义利率", 24), "tips": ("美国财政部 · 实际利率", 24),
    "h41": ("美联储 · 准备金", 96), "cftc": ("CFTC · 期货持仓", 96),
    "micron_ir": ("美光 · 季报", 120), "nvidia_ir": ("英伟达 · 季报", 120),
    "microsoft_ir": ("微软 · 季报", 120), "apple_ir": ("苹果 · 季报", 120),
    "tic": ("美国财政部 · 跨境证券", 168), "etf": ("美联储 · ETF 净发行", 336),
}
NAMES = {"grid": "EIA · PJM 用电", "dom": "EIA · Dominion 分区",
         "chips": "Yahoo Finance · 费城半导体与纳斯达克 100",
         "funding": "纽约联储与联储理事会 · SOFR 与 IORB", "weather": "NOAA · 四站气温",
         **{k: v["name"] for k, v in FEEDS.items()},
         **{k: v[0] for k, v in PUBLIC.items()}}
INTERVAL = {"chips": timedelta(days=1), "weather": timedelta(hours=12), "grid": timedelta(hours=12), "dom": timedelta(days=1),
            "funding": timedelta(days=1), **{k: timedelta(minutes=v["minutes"]) for k, v in FEEDS.items()},
            **{k: timedelta(hours=v[1]) for k, v in PUBLIC.items()}}


class Headline(BaseModel):
    title: str
    url: str
    at: UtcDatetime
    updatedOnly: bool


class Digest(BaseModel):
    grid: LoadSignal | None = None
    gridRecovered: bool = False
    outlook: list[Outlook] = Field(default_factory=list, max_length=8)
    intervalSignals: list[LoadSignal] = []
    regionalThrough: UtcDatetime | None = None
    temperatures: list[weather.Reading] = Field(default_factory=list, max_length=400)
    funding: Funding | None = None
    tape: chips.Tape | None = None
    boardRates: dict[date, FiniteFloat] = Field(default_factory=dict, max_length=60)
    headlines: list[Headline] = []


def ready():
    return bool(shutil.which("node") and READER.is_file() and (FORK / "node_modules/fast-xml-parser").is_dir())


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


def parse_titles(source, body, now):
    if len(body) > 1_500_000 or re.search(rb"<!\s*(DOCTYPE|ENTITY)|\x00", body, re.I):
        raise ValueError("unsafe_xml")
    root = ET.fromstring(body)
    if root.tag.split("}")[-1].lower() not in ("rss", "feed", "rdf"):
        raise ValueError("invalid_feed")
    has_entries = any(row.tag.split("}")[-1].lower() in ("entry", "item") for row in root.iter())
    node = shutil.which("node")
    if source not in FEEDS or not node or not ready():
        raise ValueError("aihot_missing")
    run = subprocess.run([node, "--max-old-space-size=128", str(READER), "richman-" + source],
                         input=body, capture_output=True, timeout=10, env={"TZ": "UTC"}, cwd=FORK)
    if run.returncode or len(run.stdout) > 500_000:
        raise ValueError("aihot_failed")
    rows = json.loads(run.stdout)
    if not isinstance(rows, list) or len(rows) > 100:
        raise ValueError("aihot_shape")
    items = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("title"), str):
            continue
        title = " ".join(re.sub(r"[\x00-\x1f\u202a-\u202e\u2066-\u2069]", " ", row["title"]).split())
        url = clean_url(source, row.get("url"))
        try:
            published = row.get("published")
            updated = row.get("updated")
            update_only = not published
            at = datetime.fromisoformat(published or updated)
            # Outage feeds can revise an existing entry, with the original publication time unchanged.
            if source in ("cloud", "azure") and updated and datetime.fromisoformat(updated) > at:
                at, update_only = datetime.fromisoformat(updated), True
        except (ValueError, TypeError):
            continue
        if not at.tzinfo or at > now or not url or not title or len(title) > 420:
            continue
        if url not in items or items[url].at < at:
            items[url] = Headline(title=title, url=url, at=at.astimezone(UTC), updatedOnly=update_only)
    if has_entries and not items:
        raise ValueError("aihot_empty")
    return sorted(items.values(), key=lambda item: item.at, reverse=True)[:25]


def read_document(db, source, now):
    row = db.execute("SELECT document,fetched FROM radar_source WHERE source=?", (source,)).fetchone()
    if not row or not row[0] or not row[1] or row[1] > now.isoformat():
        return None
    try:
        parsed = Digest.model_validate_json(row[0])
    except (ValueError, RecursionError):
        return None
    if parsed.grid and now - parsed.grid.through > FRESH:
        parsed.grid.state, parsed.grid.direction = "stale", "flat"
    if parsed.funding and (now.date() - parsed.funding.points[-1].day).days > 5:
        parsed.funding.state = "stale"
    return parsed


def _board_cache(db, now):
    # The Board publishes an explicit entry for the next business day. A
    # previous download may already cover the date of a new SOFR observation.
    doc = read_document(db, "funding", now)
    if not doc or not doc.funding or not (stamp := doc.funding.iorbCheckedAt):
        return None
    if not now - timedelta(hours=60) < stamp <= now:
        return None
    yesterday = now.date() - timedelta(days=1)
    expected = yesterday - timedelta(days=max(yesterday.weekday() - 4, 0))
    if expected not in doc.boardRates or max(doc.boardRates) > stamp.date() + timedelta(days=7):
        return None
    if any(doc.boardRates.get(p.day) != p.iorb for p in doc.funding.points):
        return None
    return doc.boardRates, stamp


def _funding_doc(export, board, stamp, now):
    rates, bands = export
    study = parse_funding(rates, board, now.date(), bands=bands)
    study.iorbCheckedAt = stamp
    return Digest(funding=study, boardRates=board)


def _store(db, key, now, state, delay, doc=None, validator=None):
    ok = state in ("ok", "unchanged")
    db.execute("""
        INSERT INTO radar_source(source,checked,fetched,due,state,document,etag,modified,failures)
        VALUES(?,?,?,?,?,?,?,?,?)
        ON CONFLICT(source) DO UPDATE SET checked=excluded.checked, due=excluded.due, state=excluded.state,
            fetched=coalesce(excluded.fetched,fetched), document=coalesce(excluded.document,document),
            etag=CASE WHEN excluded.document IS NULL THEN etag ELSE excluded.etag END,
            modified=CASE WHEN excluded.document IS NULL THEN modified ELSE excluded.modified END,
            failures=CASE WHEN excluded.failures=0 THEN 0 ELSE failures+1 END
    """, (key, now.isoformat(), now.isoformat() if ok else None, (now + delay).isoformat(), state,
          doc.model_dump_json() if doc else None, validator.etag if validator else None,
          validator.modified if validator else None, int(not ok)))


def _refresh_document(store, key, now, token, previous, failures, clock, transport=None):
    url = URLS[key]
    paired = key in ("funding", "chips")
    cached = None
    if key == "funding":
        with store.connect() as db:
            cached = _board_cache(db, now)
    validator = DocumentValidator.validated(url, *previous) if previous and not paired else None
    meter = _Meter(store, key, now, validator, single_document=not paired or bool(cached), on_request=request_guard(token, now, key, clock))
    state, doc, tag = "failed", None, None
    grid = dom = quarter = None

    def parse(body):
        nonlocal grid, dom, quarter
        if key == "grid":
            grid = parse_grid(body)
            signal = load_signal(grid, now)
            return Digest(grid=signal, gridRecovered=confirmed_normal(grid, signal),
                          outlook=outlooks(grid, clock().astimezone(UTC)))
        if key == "weather":
            return Digest(temperatures=weather.parse_weather(body, now))
        if key == "dom":
            dom = parse_dom(body, now)
            return Digest(regionalThrough=max(dom))
        headlines = parse_titles(key, body, now)
        if key == "nvda":
            try:
                quarter = embedded_quarter(body, headlines, now)
            except (ET.ParseError, TypeError, ValueError, OverflowError, RecursionError):
                # A truncated press item can still be a valid headline. Leave the
                # separate IR client scheduled and do not pass text to a model.
                quarter = None
        return Digest(headlines=headlines)
    try:
        with httpx.Client(transport=transport, follow_redirects=False,
                          event_hooks={"request": [meter.before_request], "response": [meter.after_response]}) as client:
            if key == "chips":
                def prices(symbol):
                    return _fetch(client, chips.URL.format(symbol),
                                  lambda data: chips.parse_index(data, symbol, now),
                                  headers={"User-Agent": "Richman/1.0 (personal research)"},
                                  max_bytes=65536, timeout=12, allow_gzip=True)
                if (sox := prices("SOX")) and (ndx := prices("NDX")):
                    try:
                        doc = Digest(tape=chips.pair(sox, ndx))
                    except ValueError:
                        pass
            elif paired:
                # A validator for one leg cannot confirm a pair. Use an exact
                # cached date or reserve both requests before starting.
                if cached:
                    doc = _fetch(client, SOFR_URL, lambda body: _funding_doc(
                        sofr_export(body, now.date()), *cached, now),
                        max_bytes=65_536, timeout=15, allow_gzip=True)
                else:
                    rates = _fetch(client, SOFR_URL, lambda body: sofr_export(body, now.date()),
                                   max_bytes=65_536, timeout=15, allow_gzip=True)
                    if rates:
                        meter.provider = _provider("iorb")
                        doc = _fetch(client, IORB_URL, lambda body: _funding_doc(
                            rates, iorb_observations(body), now, now),
                            max_bytes=65_536, timeout=15, allow_gzip=True)
            else:
                doc = _fetch(client, url, parse, max_bytes=1_500_000, timeout=12, allow_gzip=True,
                             headers=weather.HEADERS if key == "weather" else None)
        if doc:
            if not paired:
                tag = DocumentValidator.from_response(meter.responses[-1])
            state = "ok"
    except _Unchanged:
        state = "unchanged"
    except _QuotaReached:
        state = "limited"
    except (OSError, OverflowError, subprocess.SubprocessError):
        state = "failed"
    finally:
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            meter.save_bytes(db)
            if meter.attempts and active(db, now, token):
                if doc and doc.grid and (prior := read_document(db, key, now)) and prior.grid:
                    if doc.grid.through < prior.grid.through:
                        state, doc = "regressed", None
                    elif grid:
                        doc.intervalSignals = interval_signals(grid, prior.grid, doc.grid)
                if doc and doc.regionalThrough and (prior := read_document(db, key, now)) and prior.regionalThrough:
                    if doc.regionalThrough < prior.regionalThrough:
                        state, doc = "regressed", None
                if doc and doc.funding and (prior := read_document(db, key, now)) and prior.funding:
                    if doc.funding.points[-1].day < prior.funding.points[-1].day:
                        state, doc = "regressed", None
                if doc and doc.tape and (prior := read_document(db, key, now)) and prior.tape:
                    if doc.tape.rows[-1].day < prior.tape.rows[-1].day:
                        state, doc = "regressed", None
                if doc and quarter and active(db, clock().astimezone(UTC), token):
                    accept_quarter(db, quarter, now)
                if doc and (grid or dom):
                    retain_hours(db, now, grid=grid, dom=dom)
                delay = timedelta(hours=policy(db).gridHours) if key == "grid" else INTERVAL[key]
                if key == "chips" and doc and doc.tape:
                    delay = chips.next_due(now) - now
                if state not in ("ok", "unchanged"):
                    delay = max(delay, timedelta(hours=min(48, 2 ** min(6, failures + 1))))
                _store(db, key, now, state, delay, doc, tag)
    return state


class SourceStatus(BaseModel):
    release: Publication | None = None
    key: str
    name: str
    group: str
    state: str
    checkedAt: UtcDatetime | None
    fetchedAt: UtcDatetime | None
    dueAt: UtcDatetime | None
    items: int | None


def sources(db, now, *, only=None) -> list[SourceStatus]:
    pauses = _pauses(db, now)
    installed = ready()
    rows = {row[0]: row[1:] for row in db.execute("SELECT source,checked,fetched,due,state FROM radar_source")}
    out = []
    for key, name in NAMES.items():
        if only is not None and key not in only:
            continue
        checked, fetched, due, state = rows.get(key, (None, None, None, "empty"))
        count = release = None
        group = "grid" if key in ("grid", "dom", "weather") else "aihot" if key in FEEDS else "public"
        if key in PUBLIC:
            feed = snapshot_feed(db, key, now)
            if feed.checkedAt and (not checked or feed.checkedAt.isoformat() > checked):
                checked = feed.checkedAt.isoformat()
                state = feed.state
                due = (feed.checkedAt + INTERVAL[key]).isoformat()
            if checked and state in ("ok", "unchanged"):
                observed = max((f.date for f in feed.batch.facts), default=None) if feed.batch else None
                stamp = datetime.fromisoformat(checked)
                if key == "fred" and feed.batch:
                    from .research_radar_calendar import monthly_window
                    release, window = monthly_window(feed.batch.facts, stamp)
                else:
                    release = publication(key, observed)
                    window = next_window(key, stamp, observed)
                if window:
                    due = window.isoformat()
            if feed.nextAttempt:
                due = max(due or "", feed.nextAttempt.isoformat())
            fetched = feed.fetchedAt
            count = len(feed.batch.facts) if feed.batch else None
        elif key in ("weather", "chips") and not checked:
            state = "conditional"
        elif key in FEEDS and not installed:
            state, due = "notInstalled", None
        elif fetched:
            doc = read_document(db, key, now)
            if not doc and state in ("ok", "unchanged"):
                state = "failed"
            if doc:
                if key in FEEDS:
                    count = len(doc.headlines)
                elif key == "weather":
                    count = len(doc.temperatures)
                    newest = max((r.end for r in doc.temperatures), default=None)
                    if state in ("ok", "unchanged") and (not newest or now - newest > timedelta(hours=18)):
                        state = "stale"
                elif doc.tape:
                    count = len(doc.tape.rows)
                    if state == "ok" and doc.tape.rows[-1].day != chips.last_session(now):
                        state = "stale"
                elif doc.funding:
                    count = len(doc.funding.points)
                    if doc.funding.state == "stale" and state in ("ok", "unchanged"):
                        state = "stale"
                elif doc.grid and doc.grid.state in ("stale", "incomplete") and state in ("ok", "unchanged"):
                    state = doc.grid.state
        if key == "grid" and checked and state in ("ok", "unchanged", "stale", "incomplete"):
            # Apply the current cadence to legacy archives with an earlier scheduled check.
            due = max(due or "", (datetime.fromisoformat(checked) + timedelta(hours=policy(db).gridHours)).isoformat())
        if key == "funding" and checked and state in ("ok", "unchanged", "stale"):
            due = next_window(key, datetime.fromisoformat(checked)).isoformat()
        needs_board = key == "funding" and not _board_cache(db, now)
        for part in (key, "iorb") if needs_board else (key,):
            if pause := pauses.get(_provider(part)):
                due = max(due or "", pause.isoformat())
                state = "limited"
        out.append(SourceStatus(key=key, name=name, group=group, state=state, checkedAt=checked,
                                fetchedAt=fetched, dueAt=due, items=count, release=release))
    return out


class RequestPlan(BaseModel):
    gridReserved: int
    flexibleLeft: int
    released: int
    nextRelease: UtcDatetime | None
    weeklyFor: str | None = None


def request_plan(db, now, remaining, feeds=()):
    # Retain flexibility late in the UTC day. Count actual HTTP attempts, including
    # conditional hits and failures. Unspent slots carry forward within the day.
    # The compatibility field gridReserved stays at zero. Every feed spends from the same pool.
    flex = remaining
    used = db.execute("""SELECT count(*) FROM radar_debit
                         WHERE day=? AND kind='data'""",
                      (now.date().isoformat(),)).fetchone()[0]
    total = used + flex
    initial = min(3, (total + 2) // 3)
    staggered = total - initial
    minute = now.hour * 60 + now.minute
    available = min(total, initial + minute * staggered // (21 * 60))
    release = None
    if staggered and used < total and max(used, available) < total:
        needed = max(used, available) - initial + 1
        offset = (needed * 21 * 60 + staggered - 1) // staggered
        release = now.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(minutes=offset)
    weekly = None
    if flex > 0 and total >= 4:
        candidates = [(s.dueAt, s.key) for s in feeds if s.checkedAt and s.dueAt and s.dueAt.date() <= now.date()
                      and (s.key in ("h41", "cftc") or
                           (s.key in ("tic", "etf", "fred") and s.release and s.release.plannedAt.date() == now.date()))]
        if candidates:
            weekly = min(candidates)[1]
    return RequestPlan(gridReserved=0, flexibleLeft=flex, weeklyFor=weekly,
                       released=max(0, available - used), nextRelease=release)


def next_source(db, now, token, *, preferred=None):
    remaining = data_left(db, now)
    if not remaining or not active(db, now, token):
        return None
    return candidate(db, now, remaining, sources(db, now), preferred=preferred)


def candidate(db, now, remaining, all_sources, *, preferred=None):
    """Shared read-only selection for the worker and its scheduling preview."""
    options = []
    plan = request_plan(db, now, remaining, all_sources)
    load = read_document(db, "grid", now)
    abnormal = load and load.grid and load.grid.state in ("watch", "persistent") and load.grid.through <= now
    from .research_grid_demand import fallback
    observed = fallback(db, load.grid, now) if load and load.grid else None
    if observed and observed.direction != "flat":
        abnormal = True
    for s in all_sources:
        if s.state == "notInstalled" or (s.dueAt and s.dueAt > now):
            continue
        cost = 1 if s.key == "funding" and _board_cache(db, now) else download_range(s.key)[1]
        if cost > plan.flexibleLeft:
            continue
        if s.key == "chips" and not chips.needed(db, now):
            continue
        if s.key == "weather" and (not abnormal or (s.checkedAt and s.checkedAt >= load.grid.through)):
            continue
        if s.key == "dom" and not abnormal:
            continue
        weekly = s.key == plan.weeklyFor
        if plan.weeklyFor and not weekly and cost >= plan.flexibleLeft:
            continue
        # Initialize the common financial benchmarks before optional industry proxies.
        core = s.key in PUBLIC or s.key == "funding"
        priority = 0 if weekly else 1 if core and not s.checkedAt else 2
        due = s.dueAt or datetime.min.replace(tzinfo=UTC)
        # Give daily observations some preference after release, while allowing
        # an older due issuer or news feed to move ahead in a constrained day.
        if s.dueAt and s.key in ("funding", "treasury", "tips"):
            due -= timedelta(hours=10)
        options.append((priority, due, s.key, cost))
    if plan.released and not preferred and all(item[0] == 2 for item in options):
        from .research_uprates import request, SOURCE_KEY
        if extra := request(db, now, plan):
            options.append((2, extra[0].at, SOURCE_KEY, 1))
    if not options:
        return None
    if preferred and not any(item[0] == 0 for item in options):
        for _, _, key, cost in options:
            if preferred == key and cost <= plan.released:
                return key
    if not any(item[0] == 0 for item in options):
        from .research_agent_queue import watched_sources

        # Move a due agent dependency up by one release cycle, without letting
        # it outrank scheduled releases, unused sources or indefinitely older data.
        watched = watched_sources(db, now)
        options = [(priority, due - timedelta(hours=12) if key in watched and due.year > 1 else due, key, cost)
                   for priority, due, key, cost in options]
    priority, _, key, cost = min(options)
    # Let a second slot accrue for multi-request sources rather than starving them.
    if priority == 0 or cost <= plan.released:
        return key
    return None


def _sync_public(store, key, now, token, clock):
    receipt = refresh_feed(store, key, now, on_request=request_guard(token, now, key, clock))
    if receipt and receipt.requests:
        with store.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if active(db, now, token):
                state = "ok" if receipt.outcome == "verified" else receipt.outcome
                delay = INTERVAL[key] if state in ("ok", "unchanged") else timedelta(hours=12)
                _store(db, key, now, state, delay)
    return receipt


def refresh_requested(store, now, token, *, clock, requested):
    """Allow an agent to inspect only the receipt from its own public sync."""
    if requested not in PUBLIC or download_range(requested)[1] != 1:
        return None
    with store.connect() as db:
        db.execute("BEGIN")
        if next_source(db, now, token, preferred=requested) != requested:
            return None
    return _sync_public(store, requested, now, token, clock)


def refresh_one(store, now, token, *, clock, transport=None):
    with store.connect() as db:
        db.execute("BEGIN")
        key = next_source(db, now, token)
        if not key:
            return None
        row = db.execute("SELECT etag,modified,failures,document FROM radar_source WHERE source=?", (key,)).fetchone()
    from .research_uprates import SOURCE_KEY, verify
    if key == SOURCE_KEY:
        return verify(store, now, token, clock, transport)
    if key in URLS:
        _refresh_document(store, key, now, token, row[:2] if row and row[3] else None,
                          row[2] if row else 0, clock, transport)
    else:
        receipt = _sync_public(store, key, now, token, clock)
        if not receipt or not receipt.requests:
            return None
    return key
