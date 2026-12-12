"""Bounded CPI work for both the manual route and the existing research scheduler."""

import json
from collections import defaultdict
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from threading import Lock
from time import monotonic
from typing import Literal, Protocol
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from .market import NEW_YORK
from .models import UtcDatetime
from .research_cpi_sources import CURRENT, ICS, archive_day, discover, fetch_release, request_budget, verify_vintage
from .research_macro_archive import timestamp
from .research_macro_events import CpiSourceStatus, Kind, METRICS, Metric, Month, Release, Snapshot, month_offset
from .research_sources import ResearchSources, _source_url
from .research_store import ResearchStore

SyncResult = Literal["synced", "busy", "throttled", "offline"]
_DAY = timedelta(days=1)
_GRACE = timedelta(minutes=30)
_VENUES = {"bls:cpi": "BLS 公告与发布计划", "alfred:cpi": "公告日指数核验",
           "kibot:SOXX": "拆股与分红复权", "kibot:QQQ": "拆股与分红复权"}


class ExpectationObservation(BaseModel):
    """The observation excludes local visibility and quality, which only the receiver can attest to."""
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)

    reference_month: Month
    metric: Metric
    kind: Kind
    value_pp: Decimal | None
    unit: Literal["percent"] = "percent"
    published_at: UtcDatetime | None = None
    source_url: str
    raw_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    raw_record: str = Field(default="", max_length=16384)
    source_record_id: str | None = None
    evidence_note: str = Field(min_length=1, max_length=1000)


class ExpectationProvider(Protocol):
    """Only explicitly authorized, bounded providers may be injected. None is installed by default."""
    name: str
    authorized: bool

    def observe(self, event: Release) -> Sequence[ExpectationObservation]: ...


def _scheduled(event: Release) -> datetime | None:
    if event.status != "scheduled":
        return None
    if event.scheduled_at:
        return event.scheduled_at
    if event.event_date:
        # Date-only plans become overdue after the entire Eastern calendar day.
        return datetime.combine(event.event_date, time.max, NEW_YORK).astimezone(UTC)
    return None


def _due(events: list[Release], now: datetime) -> set[str]:
    return {e.reference_month for e in events if (at := _scheduled(e)) and at + _GRACE <= now}


def _holes(events: list[Release], start: str, end: str, now: datetime) -> set[str]:
    # A missing calendar entry proves no exact release date. Flag older unexplained
    # reference months only once a full additional calendar month has passed.
    last = min(end, month_offset(now.astimezone(NEW_YORK).strftime("%Y-%m"), -2))
    seen = {event.reference_month for event in events}
    missing = set()
    while start <= last:
        if start not in seen:
            missing.add(start)
        start = month_offset(start, 1)
    return missing


def _retry(state: CpiSourceStatus, now: datetime) -> datetime:
    interval = timedelta(minutes=15)
    if state.errorCode and state.nextAttemptAt and state.lastAttemptAt:
        previous = state.nextAttemptAt - state.lastAttemptAt
        if previous >= timedelta(hours=1):
            interval = _DAY
        elif previous >= timedelta(minutes=30):
            interval = timedelta(hours=1)
        elif previous >= timedelta(minutes=15):
            interval = timedelta(minutes=30)
    return now + interval


def _capture_interval(instant: datetime, now: datetime) -> datetime:
    if instant - now > _DAY:
        return min(now + _DAY, instant - _DAY)
    if instant - now > _GRACE:
        return min(now + timedelta(hours=1), instant - _GRACE)
    return min(now + timedelta(minutes=5), instant)


def _verified(event: Release) -> bool:
    metrics = {v.metric for v in event.values if v.value_kind == "vintage_derived" and v.value_pp is not None}
    metrics.update(v.metric for v in event.values if v.value_kind == "initial" and v.missing_reason)
    return metrics == set(METRICS)


def _older_ics_version(old: Release, new: Release) -> bool:
    if new.source_url != ICS:
        return False
    try:
        before, after = json.loads(old.evidence), json.loads(new.evidence)
        if not before.get("UID") or before["UID"] != after.get("UID"):
            return False
        def order(info):
            return int(info.get("SEQUENCE") or 0), info.get("LAST-MODIFIED") or ""
        return order(after) < order(before)
    except (AttributeError, TypeError, ValueError):
        return False


class CpiSync:
    def __init__(
        self, store: ResearchStore, sources: Callable[[], ResearchSources], clock: Callable[[], datetime], *,
        offline: bool, provider: ExpectationProvider | None = None,
    ):
        self.store, self.sources, self.clock = store, sources, clock
        self.offline = offline or store.read_only
        self.provider = provider
        self._lock = Lock()

    def _state(self, source: str) -> CpiSourceStatus:
        return self.store.cpi_state(source) or CpiSourceStatus(
            source=source, fetchedAt=None, through=None, status="empty", venue=_VENUES.get(source),
        )

    def statuses(self) -> list[CpiSourceStatus]:
        now = self.clock()
        states = [self._state(source) for source in _VENUES]
        bls = states[0]
        events = self.store.cpi_releases()
        due = _due(events, now)
        previous = _due(events, bls.lastAttemptAt) if bls.lastAttemptAt else set()
        bls.pendingDue += len(due - previous)
        for state in states:
            if state.status == "fresh" and (state.pendingDue or state.missingSessions or not state.fetchedAt
                                            or now - state.fetchedAt >= _DAY):
                state.status = "stale"
            if state.status == "empty" and state.pendingDue:
                state.status = "stale" if state.fetchedAt else "unavailable"
        if self.provider and self.provider.authorized:
            states.append(self._state(f"expectation:{self.provider.name}"))
        return states

    def run(
        self, *, manual: bool = False, start_month: str = "2023-11", end_month: str | None = None,
    ) -> SyncResult:
        if self.offline:
            return "offline"
        if not self._lock.acquire(blocking=False):
            return "busy"
        owner = uuid4().hex
        try:
            now = self.clock()
            if not self._ready(now, manual):
                return "throttled"
            with self.store.connect() as db:
                acquired = db.execute("""
                    INSERT INTO cpi_lease VALUES ('cpi',?,?)
                    ON CONFLICT(id) DO UPDATE SET owner=excluded.owner, expires=excluded.expires
                    WHERE cpi_lease.expires <= ?
                """, (owner, timestamp(now + timedelta(minutes=3)), timestamp(now))).rowcount
            if not acquired:
                return "busy"
            try:
                if not self._ready(now, manual):
                    return "throttled"
                with request_budget(12) as deadline:
                    self._sync(now, manual, start_month, end_month, deadline)
                return "synced"
            finally:
                with self.store.connect() as db:
                    db.execute("DELETE FROM cpi_lease WHERE id='cpi' AND owner=?", (owner,))
        finally:
            self._lock.release()

    def _ready(self, now: datetime, manual: bool) -> bool:
        bls = self._state("bls:cpi")
        if manual:
            return not bls.lastAttemptAt or now - bls.lastAttemptAt >= timedelta(minutes=1)
        if not bls.nextAttemptAt or bls.nextAttemptAt <= now:
            return True
        vintage = self._state("alfred:cpi")
        if vintage.nextAttemptAt and vintage.nextAttemptAt <= now:
            return True
        return bool(self._scheduled_capture(now))

    def _scheduled_capture(self, now: datetime) -> Release | None:
        if not self.provider or not self.provider.authorized:
            return None
        for event in self.store.cpi_releases():
            at = event.scheduled_at
            if event.status != "scheduled" or not at or not now < at <= now + 7 * _DAY:
                continue
            state = self._state(f"expectation:{self.provider.name}:{event.reference_month}")
            if not state.lastAttemptAt or _capture_interval(at, state.lastAttemptAt) <= now:
                return event
        return None

    def _capture(self, event: Release) -> None:
        provider = self.provider
        if not provider or not provider.authorized or not event.scheduled_at:
            return
        state = self._state(f"expectation:{provider.name}:{event.reference_month}")
        state.lastAttemptAt = self.clock()
        try:
            observations = list(provider.observe(event))
            received = self.clock()
            if received >= event.scheduled_at:
                raise ValueError("late_receipt")
            snapshots = []
            for row in observations:
                if row.reference_month != event.reference_month or (row.published_at and row.published_at > received):
                    raise ValueError("invalid_observation")
                snapshots.append(Snapshot(
                    release_id=event.id, provider=provider.name, captured_at=received, known_at=received,
                    quality="live_pre_release", time_precision="instant",
                    source_url=str(_source_url(row.source_url, original=True)),
                    **row.model_dump(exclude={"reference_month", "unit", "source_url"}),
                ))
        except Exception:
            # No untrusted upstream text, URL query or credential enters the persisted status.
            received = self.clock()
            state.status = "stale" if state.fetchedAt else "unavailable"
            state.errorCode = "expectation_unavailable"
        else:
            for snapshot in snapshots:
                self.store.save_cpi_snapshot(snapshot)
            state.fetchedAt = received
            state.through = received if snapshots else state.through
            state.status = "fresh" if snapshots else "empty"
            state.errorCode = None
        state.coverageStart = state.coverageEnd = event.reference_month
        state.nextAttemptAt = _capture_interval(event.scheduled_at, received)
        self.store.save_cpi_state(state)
        self.store.save_cpi_state(state.model_copy(update={"source": f"expectation:{provider.name}"}))

    def _sync(self, now: datetime, manual: bool, start: str, end: str | None, deadline: float) -> None:
        bls = self._state("bls:cpi")
        vintage = self._state("alfred:cpi")
        events = self.store.cpi_releases()
        source = self.sources()  # Credentials may have changed since the last run.
        if manual or not bls.nextAttemptAt or bls.nextAttemptAt <= now:
            self._announcements(source, bls, events, now, start, end, deadline)
            events = self.store.cpi_releases()
        if event := self._scheduled_capture(self.clock()):
            self._capture(event)
        received = self.clock()
        released = [e for e in events if e.status == "released" and e.released_at and e.released_at <= received]
        if released and (manual or not vintage.nextAttemptAt or vintage.nextAttemptAt <= now
                         or (vintage.status == "fresh" and not _verified(released[-1]))):
            self._vintages(source, vintage, released, deadline)

    def _save_plans(self, plans: list[Release], start: str, end: str, received: datetime) -> None:
        # A single ICS download may contain all revisions of the same UID. Only append the
        # unseen suffix. An unchanged schedule must not undo a separate cancellation.
        batches = defaultdict(list)
        for event in plans:
            if start <= event.reference_month <= end:
                batches[event.id, event.source_url].append(event)
        for key, batch in batches.items():
            with self.store.connect() as db:
                row = db.execute("""
                    SELECT data FROM macro_release_version
                    WHERE release_id=? AND source_url=? ORDER BY id DESC LIMIT 1
                """, key).fetchone()
            previous = Release.model_validate_json(row[0]) if row else None
            if previous:
                seen = max((i for i, event in enumerate(batch) if event.content_hash == previous.content_hash),
                           default=-1)
                batch = batch[seen + 1:]
            for event in batch:
                if not previous or not _older_ics_version(previous, event):
                    self.store.save_cpi_release(event, received)
                    previous = event

    def _cursor(self, source: str, last_attempt: str) -> None:
        # Private progress record, separate from public coverage and last-success metadata.
        self.store.save_cpi_state(CpiSourceStatus(source=source + ":cursor", status="empty", fetchedAt=None,
                                                   through=None, coverageEnd=last_attempt))

    def _announcements(
        self, source: ResearchSources, state: CpiSourceStatus, events: list[Release], now: datetime,
        start: str, end: str | None, deadline: float,
    ) -> None:
        today = now.astimezone(NEW_YORK).date()
        last = end or (today + timedelta(days=45)).strftime("%Y-%m")
        first_day = date.fromisoformat(f"{start}-01")
        last_day = min(today + timedelta(days=45), date.fromisoformat(f"{month_offset(last, 2)}-01"))
        if state.fetchedAt and not _holes(events, start, last, now) and not _due(events, now):
            first_day = max(first_day, min(today, last_day) - timedelta(days=90))
        found = discover(source, first_day, last_day)
        received = self.clock()
        self._save_plans(found.plans, start, last, received)
        if found.plans:
            events = self.store.cpi_releases()
        cached = {e.event_date for e in events if e.status == "released" and e.event_date}
        scheduled_today = [at for event in events if (at := _scheduled(event)) and
                           at.astimezone(NEW_YORK).date() == today]
        # The archive normally does not exist before the embargo. The current edition
        # remains eligible if its own header proves that an announcement has happened.
        before_embargo = bool(scheduled_today) and min(scheduled_today) > received
        urls = [url for url in found.urls if (day := archive_day(url)) and day <= today
                and not (day == today and before_embargo) and (day not in cached or day >= today - timedelta(days=90))]
        cursor = self._state("bls:cpi:cursor").coverageEnd if state.errorCode == "bls_backfill_pending" else None
        urls.sort(key=lambda url: (archive_day(url) in cached, cursor is not None and str(archive_day(url)) >= cursor))
        if CURRENT in found.urls:
            urls.insert(len(urls) if cursor else 0, CURRENT)
        confirmed = []
        failed = set()
        limited = False
        last_archive = None
        for index, url in enumerate(urls):
            if index >= 41 or monotonic() >= deadline:
                limited = True
                break
            if url != CURRENT:
                last_archive = archive_day(url)
            try:
                report = fetch_release(source, url)
            except ValueError:
                failed.add(archive_day(url))
                continue
            received = self.clock()
            if report.status != "released" or (report.released_at and report.released_at > received):
                continue
            if not report.released_at and (not report.event_date or report.event_date >= today):
                continue
            if start <= report.reference_month <= last:
                confirmed.append((report, received))
        if limited:
            self._cursor("bls:cpi", str(last_archive or date.max))
        for report, at in sorted(confirmed, key=lambda pair: (pair[0].reference_month, pair[0].source_url == CURRENT)):
            self.store.save_cpi_release(report, at)
        events = self.store.cpi_releases()
        actual = [e for e in events if e.status == "released" and e.released_at and e.released_at <= received]
        gaps = _due(events, now)
        if events:
            gaps |= _holes(events, start, last, now)
        failed.difference_update(e.event_date for e, _ in confirmed if e.event_date)
        if scheduled_today and min(scheduled_today) + _GRACE > received:
            failed.discard(today)
        # A historical page cannot certify coverage of the current publication cycle
        # when both the current edition and calendar evidence are unavailable.
        latest = max((e.released_at for e in actual), default=None)
        current_month = today.strftime("%Y-%m")
        current_covered = latest and latest.astimezone(NEW_YORK).strftime("%Y-%m") == current_month
        expected = month_offset(actual[-1].reference_month, 1) if actual else start
        while any(e.reference_month == expected and e.status == "not_published" for e in events):
            expected = month_offset(expected, 1)
        plan_known = any(e.reference_month == expected and (at := _scheduled(e)) and at + _GRACE > now
                         for e in events)
        unknown = (last >= month_offset(current_month, -1) and not current_covered and not plan_known
                   and (None in failed or {"bls_schedule_unavailable", "bls_ics_unavailable"} <= set(found.errors)))
        if confirmed and not unknown:
            failed.discard(None)
        broken = bool(failed) or (not confirmed and "bls_index_unavailable" in found.errors)
        success = bool(confirmed) or (not broken and not limited)
        error = ("bls_backfill_pending" if limited else "bls_release_unavailable" if broken
                 else "bls_missing_due" if gaps else "bls_coverage_uncertain" if unknown else None)
        next_at = now + timedelta(minutes=1) if limited else _retry(state, now) if error else now + _DAY
        for event in events:
            if at := _scheduled(event):
                if now < at + timedelta(minutes=5):
                    next_at = min(next_at, at + timedelta(minutes=5))
                elif now < at + _GRACE:
                    next_at = min(next_at, now + timedelta(minutes=15), at + _GRACE)
        state.lastAttemptAt, state.nextAttemptAt = now, next_at
        state.errorCode, state.pendingDue = error, len(gaps)
        if success:
            state.fetchedAt = max((at for _, at in confirmed), default=received)
        if actual:
            state.through = max(event.released_at for event in actual)
            state.coverageStart, state.coverageEnd = actual[0].reference_month, actual[-1].reference_month
        state.status = ("stale" if actual else "unavailable") if error else "fresh" if actual else "empty"
        self.store.save_cpi_state(state)

    def _vintages(
        self, source: ResearchSources, state: CpiSourceStatus, releases: list[Release], deadline: float,
    ) -> None:
        now = self.clock()
        missing = [event for event in reversed(releases) if not _verified(event)]
        # Rotate even after failures, so a permanently absent base level cannot starve
        # older months or cause one problematic vintage to be fetched on every pass.
        cursor = self._state("alfred:cpi:cursor").coverageEnd
        if cursor:
            missing.sort(key=lambda e: e.reference_month >= cursor)
        partial = attempted = False
        fetched = None
        for event in (missing or [releases[-1]])[:2]:
            if monotonic() >= deadline:
                break
            attempted = True
            values = verify_vintage(source, event)
            if missing:
                self._cursor("alfred:cpi", event.reference_month)
            if values:
                fetched = self.clock()
                self.store.save_cpi_release(event.model_copy(update={"values": values}), fetched)
                event.values.extend(values)
            if len(values) < len(METRICS) or not _verified(event):
                partial = True
        done = [event for event in releases if _verified(event)]
        pending = len(releases) - len(done)
        if partial:
            state.nextAttemptAt = _retry(state, now)
        else:
            state.nextAttemptAt = now + (timedelta(minutes=1) if pending or not attempted else _DAY)
        if attempted:
            state.lastAttemptAt = now
        state.pendingDue = pending
        state.errorCode = "vintage_unavailable" if partial else "vintage_backfill_pending" if pending else None
        if fetched:
            state.fetchedAt = fetched
        if done:
            state.through = done[-1].released_at
            state.coverageStart, state.coverageEnd = done[0].reference_month, done[-1].reference_month
        state.status = ("stale" if state.fetchedAt else "unavailable") if state.errorCode else "fresh"
        self.store.save_cpi_state(state)
