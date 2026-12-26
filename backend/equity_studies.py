"""Read-through index for local SEC / daily studies. No positions, notes or model input."""

import json
from collections import OrderedDict
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from sqlite3 import Connection
from threading import Lock

from pydantic import BaseModel, Field, FiniteFloat

from . import equity_history
from .company_financials import Filing, _sample
from .demo import DEMO_LAST_CLOSE
from .equity_composite import RULE, CompositeCall, Scenario, Timeline, scenarios, timeline
from .equity_dispersion import residual_volatility_pct
from .equity_experiment import Experiment, artifact, experimental_call
from .equity_fundamentals import Fundamentals
from .equity_history import EquityHistory
from .equity_validation import Accuracy, Headline, Horizon, Validation, pool, validate
from .market import current_price_session
from .models import Instrument, UtcDatetime
from .quote_vendors import FeedLocks
from .research_analysis import BENCHMARK_ID
from .research_store import ResearchStore


class StudyRow(BaseModel):
    instrumentId: str
    version: str
    priceStart: date | None
    fetchedAt: UtcDatetime | None
    benchmarkThrough: date | None
    syncedAt: UtcDatetime | None
    current: CompositeCall | None
    financials: Fundamentals | None
    accuracy: Headline | None
    recent: Headline | None
    experiment: Experiment | None = None
    residualVol63Pct: FiniteFloat | None = Field(
        default=None, ge=0,
        description="Daily residual volatility in percent over 63 sessions versus SPY. For risk review only.",
    )


class StudyScope(BaseModel):
    demo: bool
    readOnly: bool
    expected: date
    checkedAt: UtcDatetime
    rule: str = RULE
    horizon: Horizon
    canUpdatePrices: bool
    secSyncIds: list[str]


class StudyBook(StudyScope):
    rows: list[StudyRow]
    accuracy: Accuracy | None
    recent: Accuracy | None


class _Result(BaseModel):
    row: StudyRow
    validation: Validation | None
    filings: dict[date, Fundamentals]
    scenarios: list[Scenario]


def current_volatility(line: Timeline, expected: date) -> float | None:
    days = line.calendar[-64:]
    if len(days) != 64 or days[-1] != expected or not line.benchmark or line.benchmark.through != expected:
        return None
    for tape in (line.stock, line.spy):
        if any(day not in tape or not tape[day].volume for day in days):
            return None
    return residual_volatility_pct([line.stock[d].close for d in days], [line.spy[d].close for d in days])


def studies(instrument: str, history: EquityHistory | None, spy: EquityHistory | None, filings: list[Filing],
            expected: date, stamps: dict[Horizon, str], synced: datetime | None = None) -> dict[Horizon, _Result]:
    """Construct each daily call once. Retain only the sampled observations for each horizon."""
    current = financials = line = None
    if history:
        if history.instrumentId != instrument or history.through > expected:
            raise ValueError("equity_history_identity")
        line = timeline(history, spy, filings)
        current = line.calls[history.through]
        if current.sessionDate != expected:
            current = replace(current, direction=None, issue="stale")
        financials = line.filings.get(current.financialDate)
    cases = scenarios(line) if current and current.direction else []
    experiment = experimental_call(line, expected) if line and current.direction else None
    volatility = current_volatility(line, expected) if line else None
    pages = {}
    for horizon, version in stamps.items():
        review = validate(line, horizon) if line else None
        statements = {}
        if review:
            needed = {s.call.financialDate for s in review.samples}
            statements = {day: f for day, f in line.filings.items() if day in needed}
        row = StudyRow(
            instrumentId=instrument, version=version, priceStart=history.bars[0].sessionDate if history else None,
            fetchedAt=history.fetchedAt if history else None, syncedAt=synced,
            benchmarkThrough=spy.through if spy else None, current=current, financials=financials,
            accuracy=review.full if review else None, recent=review.recent if review else None,
            experiment=experiment, residualVol63Pct=volatility,
        )
        pages[horizon] = _Result(row=row, validation=review, filings=statements, scenarios=cases)
    return pages


def combined(results: list[_Result], recent: bool) -> Accuracy | None:
    reviews = [result.validation for result in results if result.validation]
    if not reviews:
        return None
    return pool(reviews, "recent" if recent else "full")


def versions(db: Connection, ids: list[str], now: datetime):
    keys = json.dumps([*ids, BENCHMARK_ID])
    cutoff = now.isoformat()
    prices = {}
    # A read-only archive produced by an older release has no long series.
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='company_price_history'").fetchone():
        prices = dict(db.execute("""
            SELECT instrument,version FROM company_price_history
            WHERE instrument IN (SELECT value FROM json_each(?)) AND fetched<=?
        """, (keys, cutoff)))
    facts = {}
    for key, cik, sync, n, pos in db.execute("""
        SELECT s.instrument,s.cik,s.succeeded,count(f.rowid),max(f.rowid)
        FROM company_sync s LEFT JOIN company_filing f ON s.instrument=f.instrument
            AND s.cik=f.cik AND f.observed<=?
        WHERE s.instrument IN (SELECT value FROM json_each(?)) GROUP BY s.instrument
    """, (cutoff, keys)):
        facts[key] = (cik, sync if sync and sync <= cutoff else None, n, pos)
    return prices, facts


def load_history(db: Connection, key: str, version: str | None, now: datetime) -> EquityHistory | None:
    if not version:
        return None
    data, = db.execute("SELECT data FROM company_price_history WHERE instrument=?", (key,)).fetchone()
    history = equity_history.unpack(key, version, data)
    return history if history and history.fetchedAt <= now else None


def study_version(scope: StudyScope, key: str, prices: dict, identity: tuple | None,
                  horizon: Horizon | None = None) -> str:
    params = None if scope.demo else artifact()
    stamp = (RULE, params[0] if params else None, key, scope.demo, str(scope.expected), horizon or scope.horizon,
             prices.get(key), prices.get(BENCHMARK_ID), identity)
    return sha256(json.dumps(stamp).encode()).hexdigest()


class StudyIndex:
    """A bounded cache per engine. All version keys and misses use one SQLite snapshot."""

    def __init__(self, *, replay: tuple[date, datetime] | None = None):
        # Only the dedicated, read-only export viewer supplies a replay clock.
        self.replay = replay
        self._lock = Lock()
        self._cache = OrderedDict()
        self.updates = FeedLocks()

    def _hit(self, store: ResearchStore, version: str, horizon: Horizon) -> _Result | None:
        with self._lock:
            batch = self._cache.get((store, version))
            if batch:
                self._cache.move_to_end((store, version))
                return batch[horizon]
        return None

    def read(self, store: ResearchStore, companies: dict[str, str | None], scope: StudyScope) -> list[_Result]:
        now, demo = scope.checkedAt, scope.demo
        result = {}
        work = []
        with store.connect() as db:
            db.execute("BEGIN")
            prices, facts = ({}, {}) if demo else versions(db, list(companies), now)
            for key, cik in companies.items():
                identity = facts.get(key)
                if cik and identity and identity[0] != cik:
                    identity = None
                stamps = {h: study_version(scope, key, prices, identity, h) for h in (5, 20, 60)}
                if cached := self._hit(store, stamps[20], scope.horizon):
                    result[key] = cached
                    continue
                tape = None
                documents = []
                if key in prices:
                    tape, = db.execute("SELECT data FROM company_price_history WHERE instrument=?", (key,)).fetchone()
                    if identity:
                        documents = [raw for raw, in db.execute("""
                            SELECT data FROM company_filing
                            WHERE instrument=? AND cik=? AND observed<=? ORDER BY observed,rowid
                        """, (key, identity[0], now.isoformat()))]
                synced = datetime.fromisoformat(identity[1]) if identity and identity[1] else None
                work.append((key, stamps, tape, documents, synced))
            if work:
                spy = (equity_history.sample(BENCHMARK_ID) if demo else
                       load_history(db, BENCHMARK_ID, prices.get(BENCHMARK_ID), now))
        # Leave SQLite before doing CPU work. Decode one issuer at a time to
        # avoid retaining thousands of price objects per ticker in the directory.
        for key, stamps, tape, documents, synced in work:
            with self.updates.for_key((store, stamps[20])):
                if cached := self._hit(store, stamps[20], scope.horizon):
                    result[key] = cached
                    continue
                if demo:
                    history, rows = equity_history.sample(key), _sample(key, scope.expected)
                else:
                    history = equity_history.unpack(key, prices[key], tape) if tape else None
                    if history and history.fetchedAt > now:
                        history = None
                    rows = [Filing.model_validate_json(raw) for raw in documents]
                    rows = [row for row in rows if not row.observed or row.observed <= now]
                pages = studies(key, history, spy, rows, scope.expected, stamps, synced)
                result[key] = pages[scope.horizon]
                # Failed decodes may later be repaired under the same version.
                if not demo and (not history or (not spy and BENCHMARK_ID in prices)):
                    continue
                with self._lock:
                    self._cache[store, stamps[20]] = pages
                    if len(self._cache) > 32:
                        self._cache.popitem(last=False)
        return [result[k] for k in companies]

    def refresh_prices(self, store: ResearchStore, items: list[Instrument], now: datetime,
                       debit: Callable[[], None]) -> dict[str, bool]:
        """Do not publish a partial pair if a request, verification or quota check fails."""
        through = current_price_session("equity", now, completed_equity=True)
        pending = {}
        with ExitStack() as stack:
            for key in sorted({item.id for item in items}):
                stack.enter_context(self.updates.for_key(key))
            with store.connect() as db:
                for item in items:
                    prior = db.execute("""
                        SELECT version, data FROM company_price_history
                        WHERE instrument=? AND through=? AND fetched BETWEEN ? AND ?
                    """, (item.id, through.isoformat(), (now - timedelta(hours=6)).isoformat(),
                          now.isoformat())).fetchone()
                    cached = prior and equity_history.unpack(item.id, *prior)
                    if not cached or cached.through != through or cached.fetchedAt > now:
                        pending[item.id] = item
            if pending:
                tapes = []
                with self.updates.upstream:
                    for key, item in pending.items():
                        debit()
                        tape = equity_history.download(item, now)
                        if tape.instrumentId != key or tape.through != through or tape.fetchedAt != now:
                            raise ValueError("equity_history_identity")
                        tapes.append(tape)
                with store.connect() as db:
                    db.execute("BEGIN IMMEDIATE")
                    for tape in tapes:
                        equity_history.save_history(db, tape)
            return {item.id: item.id in pending for item in items}


def study_scope(demo: bool, now: datetime, horizon: Horizon, enabled: bool, sync: list[str],
                read_only: bool = False, replay: tuple[date, datetime] | None = None) -> StudyScope:
    now = now.astimezone(UTC)
    expected = DEMO_LAST_CLOSE.date() if demo else current_price_session("equity", now, completed_equity=True)
    if replay is not None:
        through, created = replay
        if not read_only or demo or enabled or sync or through > expected or created > now:
            raise ValueError("invalid_equity_replay")
        expected, now = through, created
    return StudyScope(demo=demo, readOnly=read_only, expected=expected, checkedAt=now, horizon=horizon,
                      canUpdatePrices=enabled, secSyncIds=sync)
