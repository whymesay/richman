"""One leased company per pass. External work never holds a SQLite transaction."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import json
import logging
from uuid import uuid4

from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from . import company_feeds as feeds, company_financials as financials, company_memory as memory
from . import company_forecast as forecast
from . import research_claude as cli
from .company_records import Citation
from .company_study import CompanyAssessment, INSTRUCTIONS, Study, _statement, comparable, guidance, materials, validate
from .models import Instrument, UtcDatetime
from .market import US_EQUITY_INSTRUMENTS
from .research_model import ModelReadError
from .research_models import Input
from .research_radar_store import count, policy
from .research_selection import archived_selections
from .research_store import ArchiveFilters
from .vendor_config import demo_data_enabled

LOGGER = logging.getLogger(__name__)
_FUNDS = {"XNAS:QQQ", "XNAS:SOXX", "ARCX:SPY", "XNAS:TLT"}


def eligible(item: Instrument) -> bool:
    return item.assetClass == "equity" and item.currency == "USD" and item.id not in _FUNDS


def peers(instrument):
    return {item.symbol: item for item in US_EQUITY_INSTRUMENTS if item.id != instrument and eligible(item)}


def suggested_peer(instrument: str, studies: list[Study]) -> Instrument | None:
    catalog = peers(instrument)
    for study in studies:
        if study.method == "rules":
            continue
        return next((catalog[p.ticker] for p in study.assessment.points
                     if p.topic == "competition" and p.ticker in catalog), None)
    return None


class Settings(Input):
    paused: bool = Field(strict=True)
    dailyCalls: int | None = Field(strict=True, ge=0, le=24)
    revision: int = Field(strict=True, ge=0)


class AgentState(BaseModel):
    settings: Settings
    provider: str | None
    model: str | None
    enabled: bool
    globalPause: bool
    tracked: bool
    pinned: bool
    used: int
    state: str
    issue: str | None
    checkedAt: UtcDatetime | None
    nextAt: UtcDatetime | None
    studies: list[Study]
    materials: list[Citation]


def enabled(engine):
    return (not demo_data_enabled() and not engine.store.read_only and not engine.public_store.read_only
            and engine.integrations.values.get("RICHMAN_COMPANY_AGENT") == "1")


def _settings(db, engine=None) -> Settings:
    row = db.execute("SELECT paused,daily_calls,revision FROM company_agent_settings WHERE id=1").fetchone()
    if row:
        return Settings(paused=bool(row[0]), dailyCalls=None if row[1] == -1 else row[1], revision=row[2])
    default_enabled = bool(engine and enabled(engine))
    return Settings(paused=not default_enabled, dailyCalls=None, revision=0)


def targets(engine, *, held: list[str] | None = None):
    if held is None:
        held = [p.instrumentId for p in engine.store.positions()]
    watched = engine.store.watched_instruments()
    explicit = engine.assets if engine.integrations.values.get("RICHMAN_RESEARCH_INSTRUMENTS") or engine.assets != engine.default_assets else []
    return list(dict.fromkeys([*held, *watched, *explicit]))


def _mode(engine, config):
    if config.enabled and config.profile == "local_gateway":
        return ("claude", config.model) if config.configured and config.installed else (None, None)
    if engine.local_model:
        return "local_model", engine.local_model.name
    return None, None


def studies(db, instrument: str) -> list[Study]:
    return [Study.model_validate_json(raw) for raw, in db.execute("""
        SELECT data FROM company_study WHERE instrument=? ORDER BY created DESC, rowid DESC LIMIT 36
    """, (instrument,))]


def _used(db, now):
    return db.execute("SELECT count(*) FROM company_attempt WHERE day=?", (now.date().isoformat(),)).fetchone()[0]


def state(engine, instrument: str, now: datetime, *, tracked: bool | None = None) -> AgentState:
    demo = demo_data_enabled()
    with engine.store.connect() as db:
        settings = Settings(paused=True, dailyCalls=0, revision=0) if demo else _settings(db, engine)
        used = 0 if demo else _used(db, now)
        row = db.execute("SELECT checked,due,state,issue,pinned FROM company_job WHERE instrument=?", (instrument,)).fetchone()
        prior = [] if demo else studies(db, instrument)
    with engine.public_store.connect() as db:
        stopped = policy(db).paused
    pinned = bool(row and row[4]) and not demo
    provider, model = (None, None) if demo else _mode(engine, cli.ClaudeConfig.from_settings(engine.integrations.values))
    if tracked is None:
        tracked = instrument in targets(engine)
    return AgentState(settings=settings, provider=provider, model=model, used=used, enabled=enabled(engine),
                      globalPause=stopped, tracked=tracked or pinned, pinned=pinned,
                      state=row[2] if row and not demo else "waiting", issue=row[3] if row and not demo else None,
                      checkedAt=row[0] if row and not demo else None, nextAt=row[1] if row and not demo else None,
                      studies=prior, materials=[] if demo else feeds.cached(engine.store, instrument))


def configure(engine, change: Settings):
    with engine.store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        prior = _settings(db, engine)
        if prior.revision != change.revision:
            raise ValueError("company_changed")
        # Existing archives store a NOT NULL integer. Keep zero as the explicit rules-only mode.
        db.execute("INSERT OR REPLACE INTO company_agent_settings VALUES(1,?,?,?)",
                   (change.paused, -1 if change.dailyCalls is None else change.dailyCalls, prior.revision + 1))
        increased = prior.dailyCalls is not None and (change.dailyCalls is None or change.dailyCalls > prior.dailyCalls)
        if not change.paused and (prior.paused or increased):
            db.execute("UPDATE company_job SET due=? WHERE lease IS NULL", (engine.now().astimezone(UTC).isoformat(),))


def pin(engine, instrument, pinned):
    with engine.store.connect() as db:
        db.execute("""INSERT INTO company_job(instrument,due,state,pinned) VALUES (?,?,'waiting',?)
            ON CONFLICT(instrument) DO UPDATE SET pinned=excluded.pinned""",
                   (instrument, engine.now().astimezone(UTC).isoformat(), pinned))


def _claim(engine, now: datetime):
    if not enabled(engine):
        return
    with engine.public_store.connect() as db:
        if policy(db).paused:
            return
    selected = targets(engine)
    with engine.store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if _settings(db, engine).paused:
            return
        selected += [i for i, in db.execute("SELECT instrument FROM company_job WHERE pinned=1")]
        selected = list(dict.fromkeys(i for i in selected if i in engine.instruments and eligible(engine.instruments[i])))
        rows = {key: (due, issue) for key, due, issue in db.execute("SELECT instrument,due,issue FROM company_job")}
        stamp = now.isoformat()
        candidates = [i for i in selected if rows.get(i, ("", None))[0] <= stamp]
        if not candidates:
            return
        # First serve firms skipped by yesterday's quota, then the oldest due time.
        def priority(key):
            due, issue = rows.get(key, ("", ""))
            return (not ("quota" in (issue or "") or "daily_limit" in (issue or "")), due)
        instrument = min(candidates, key=priority)
        lease = uuid4().hex
        db.execute("""INSERT INTO company_job(instrument,due,state,lease) VALUES (?,?,'running',?)
            ON CONFLICT(instrument) DO UPDATE SET due=excluded.due,state='running',lease=excluded.lease,issue=NULL""",
                   (instrument, (now + timedelta(minutes=10)).isoformat(), lease))
        return instrument, lease


def _prepare(engine, instrument, now):
    item = engine.instruments[instrument]
    errors = feeds.refresh(engine, item, now)
    news = [c for c in feeds.cached(engine.store, instrument) if feeds.relevant(c)]
    # Reuse public facts already archived by market research, without additional feed requests.
    if engine.alphapilot_enabled():
        report = engine.store.latest()
        selection = archived_selections(report, now, current=True).get(instrument)
        if selection:
            evidence = next(e for e in report.evidence if e.id == selection.evidenceId)
            news.append(Citation(id="alphapilot", source="AlphaPilot", date=selection.asOf,
                                 title=evidence.title, detail=evidence.detail, url=evidence.url))
    if engine.news_archive.enabled:
        with engine.store.connect() as db:
            enriched = []
            for item in news:
                if not item.id.startswith("news-"):
                    enriched.append(item)
                elif item.url and (excerpt := engine.news_archive.excerpt(db, item.url, now)):
                    enriched.append(item.model_copy(update={"detail": f"{excerpt.label} · {excerpt.text[:900]}"}))
            news = enriched
    rows, _ = financials.filings(engine.store, engine.public_store, (False, instrument), now, [],
                                financials.sec_identity(engine.sources, instrument))
    events = engine.store.search_events(100, ArchiveFilters(instrument=instrument), published_through=now).items
    calendar = engine.earnings.calendar(now.date()-timedelta(days=730), now.date()+timedelta(days=120), instrument)
    earnings = memory.citations([], {}, [], [], calendar, [])
    with engine.store.connect() as db:
        prior = studies(db, instrument)
        first_ai = db.execute("""SELECT data FROM company_study WHERE instrument=?
            AND json_extract(data,'$.method') IN ('claude','local_model') ORDER BY created,rowid LIMIT 1""",
            (instrument,)).fetchone()
    last = prior[0] if prior else None
    history = [last] if last else []
    ai = next((study for study in prior if study.method != "rules"), None)
    if ai and ai != last:
        history.append(ai)
    if first_ai and (initial := Study.model_validate_json(first_ai[0])) not in history:
        history.append(initial)
    peer = suggested_peer(instrument, prior)
    if peer:
        feeds.refresh_peer(engine, peer, now)
        peer_rows, _ = financials.filings(engine.store, engine.public_store, (False, peer.id), now, [], None)
        for period in ("quarter", "annual"):
            current = next((r for r in peer_rows if r.period == period), None)
            if current:
                for row in (current, comparable(peer_rows, current)):
                    if row:
                        note = _statement(row)
                        news.append(note.model_copy(update={"id": "peer-" + peer.symbol,
                                                           "title": f"候选同行 {peer.symbol} · {note.title}"}))
    targets = forecast.comparisons(engine.store, (False, instrument), rows, now.date())
    guidance_notes = forecast.citations(targets, "issuer") + guidance(events, instrument)
    estimates = forecast.citations(targets, "yahoo") + earnings
    if "quota" in errors and not (rows or news or guidance_notes or estimates):
        raise ValueError("quota")
    facts, fingerprint, base, scenario = materials(rows, news, guidance_notes[:6], estimates, history, now.date())
    return facts, fingerprint, base, scenario, last, errors


def _reserve(engine, instrument, lease, now, fingerprint):
    if not enabled(engine) or now.date() != engine.now().astimezone(UTC).date():
        return "paused"
    with engine.public_store.connect() as db:
        if policy(db).paused:
            return "paused"
    with engine.store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        settings = _settings(db, engine)
        job = db.execute("SELECT pinned FROM company_job WHERE instrument=? AND lease=?",
                         (instrument, lease)).fetchone()
        if settings.paused or not job or not job[0] and instrument not in targets(engine):
            return "paused"
        if settings.dailyCalls == 0:
            return "rules_only"
        if settings.dailyCalls is not None and _used(db, now) >= settings.dailyCalls:
            return "daily_limit"
        if not db.execute("INSERT OR IGNORE INTO company_attempt VALUES (?,?,?,?)",
                          (uuid4().hex, instrument, now.date().isoformat(), fingerprint)).rowcount:
            return "attempted"
    return None


def _gateway(store, config, now, payload):
    """Share the CLI's monetary ledger, without exporting any dossier to the public archive."""
    call_id = uuid4().hex
    if cli.gateway_reachable(config) is False:
        raise cli.ClaudeError("claude_unavailable")
    with store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        limits = cli.budget(db, config, now)
        guard = policy(db)
        if (not limits.enabled or not limits.ledgerValid or guard.paused or
                guard.dailyCalls is not None and count(db, now, "model") >= guard.dailyCalls):
            raise cli.ClaudeError("claude_limit")
        remaining = [round(1e6 * (cap - used)) for cap, used in (
            (limits.dailyLimitUsd, limits.reservedUsd), (limits.month.limitUsd, limits.month.reservedUsd)
        ) if cap is not None]
        if limits.callLimitUsd is not None:
            remaining.append(round(limits.callLimitUsd * 1e6))
        cap = min(remaining, default=None)
        if cap is not None and cap < 1000:
            raise cli.ClaudeError("claude_limit")
        cutoff = (now - timedelta(seconds=cli.TIMEOUT+30)).isoformat()
        db.execute("UPDATE claude_research_call SET state='expired' WHERE state='running' AND started<?", (cutoff,))
        if db.execute("SELECT 1 FROM claude_research_call WHERE state='running'").fetchone():
            raise cli.ClaudeError("claude_busy")
        db.execute("INSERT INTO radar_debit(id,day,kind,source) VALUES (?,?,'model','company')",
                   (call_id, now.date().isoformat()))
        # A monthly-only ceiling is a period guard, not a per-request reservation.
        reserve = cap if limits.callLimitUsd is not None or limits.dailyLimitUsd is not None else 0
        db.execute("""INSERT INTO claude_research_call(id,cache_key,started,reserved_micros,state)
                      VALUES(?,?,?,?,'running')""", (call_id, "company-" + call_id, now.isoformat(), reserve))
    charge = None
    status = "claude_invalid_response"
    receipt = cli.AttemptUsage(kind="attempt-v1", focus="quality")
    try:
        raw = cli._invoke(replace(config, per_call=cap), json.dumps(payload, ensure_ascii=False),
                          instructions=INSTRUCTIONS, schema=json.dumps(CompanyAssessment.model_json_schema()))
        charge = cli._micros(raw)
        usage = cli._reported_usage(raw)
        if not usage["model"] or (raw.get("total_cost_usd") is not None and charge is None):
            raise cli.ClaudeError("claude_invalid_response", charge)
        receipt = receipt.model_copy(update=usage)
        answer = CompanyAssessment.model_validate(raw.get("structured_output"))
        validate(answer, [Citation.model_validate(c) for c in payload["evidence"]])
        status = "company_ok"
        return answer
    except cli.ClaudeError as exc:
        status, charge = str(exc), exc.cost
        receipt = receipt.model_copy(update=exc.usage)
        raise
    finally:
        with store.connect() as db:
            db.execute("UPDATE claude_research_call SET state=?,actual_micros=?,result=? WHERE id=?",
                       (status, charge, receipt.model_dump_json(), call_id))


def _finish(engine, instrument, lease, now, state, issue, study, *, cooldown=None):
    delay = 12 if state in ("ready", "unchanged") else 3
    due = cooldown or now + timedelta(hours=delay)
    if issue and ("quota" in issue or issue == "daily_limit"):
        due = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    with engine.store.connect() as db:
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("""UPDATE company_job SET checked=?,due=?,lease=NULL,state=?,issue=?
                             WHERE instrument=? AND lease=?""",
                          (now.isoformat(), due.isoformat(),
                           state, issue, instrument, lease)).rowcount:
            return
        if study:
            db.execute("INSERT INTO company_study VALUES(?,?,?,?,?)",
                       (instrument, study.id, now.isoformat(), study.fingerprint, study.model_dump_json()))


async def tick(engine):
    now = engine.now().astimezone(UTC)
    work = await run_in_threadpool(_claim, engine, now)
    if not work:
        return False
    instrument, lease = work
    try:
        facts, fingerprint, base, scenario, last, errors = await run_in_threadpool(_prepare, engine, instrument, now)
        config = await run_in_threadpool(cli.ClaudeConfig.from_settings, engine.integrations.values)
        provider, model = _mode(engine, config)
        issue = ",".join(errors) or None
        same = last and last.fingerprint == fingerprint and last.reviewOn > now.date()
        if same and (last.method == provider or not provider):
            await run_in_threadpool(_finish, engine, instrument, lease, now, "unchanged", issue, None)
            return True
        answer = None
        cooldown = None
        local = engine.local_model if provider == "local_model" else None
        if provider:
            if local:
                cooldown = await run_in_threadpool(engine.store.model_cooldown, local, engine.now())
            if cooldown:
                problem = "model_cooldown"
            elif local and engine.model_lock.locked():
                problem = "busy"
            else:
                problem = await run_in_threadpool(_reserve, engine, instrument, lease, now, fingerprint)
            if not problem:
                payload = {"symbol": engine.instruments[instrument].symbol, "date": str(now.date()),
                           "candidates": {k: v.name for k, v in peers(instrument).items()},
                           "evidence": [c.model_dump(mode="json", exclude={"url"}) | {"url": None} for c in facts]}
                try:
                    if provider == "claude":
                        answer = await run_in_threadpool(_gateway, engine.public_store, config, now, payload)
                    elif not engine.model_lock.locked() and local and engine.local_model is local:
                        async with engine.model_lock:
                            raw = await local.complete_json(INSTRUCTIONS, payload)
                            answer = validate(CompanyAssessment.model_validate_json(raw), facts)
                    else:
                        problem = "busy"
                except cli.ClaudeError as exc:
                    problem = str(exc)
                except ModelReadError as exc:
                    if local and engine.local_model is local:
                        await run_in_threadpool(engine.store.record_model_failure, local, engine.now(), exc)
                    problem = exc.status
                except ValueError:
                    problem = "invalid_output"
            if problem and problem != "rules_only":
                issue = ",".join([*errors, problem])
        result = answer or base
        study = None
        if answer:
            for point in answer.points:
                if point.topic != "competition" or point.ticker not in peers(instrument):
                    point.ticker = None
        if answer or not same:
            study = Study(id=uuid4().hex, createdAt=now, reviewOn=now.date()+timedelta(days=result.nextDays),
                          method=provider if answer else "rules", model=model if answer else None,
                          previousId=last.id if last else None, assessment=result, evidence=facts, scenario=scenario,
                          fingerprint=fingerprint)
        await run_in_threadpool(_finish, engine, instrument, lease, now, "ready", issue, study, cooldown=cooldown)
        if study and (peer := suggested_peer(instrument, [study])):
            await run_in_threadpool(feeds.refresh_peer, engine, peer, now)
    except Exception as exc:
        if str(exc) not in ("no_evidence", "quota"):
            LOGGER.warning("Company review delayed (%s)", type(exc).__name__)
        await run_in_threadpool(_finish, engine, instrument, lease, now, "delayed",
                                str(exc) if str(exc) in ("no_evidence", "quota") else "source_error", None)
    return True


async def run(engine):
    while enabled(engine):
        task = asyncio.create_task(tick(engine))
        try:
            progressed = await asyncio.shield(task)
        except asyncio.CancelledError:
            await asyncio.gather(task, return_exceptions=True)
            raise
        except Exception:
            LOGGER.warning("Company scheduler pass failed")
            progressed = False
        await asyncio.sleep(5 if progressed else 30)
