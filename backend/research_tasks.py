"""Persistent background lifecycle with priority, retries and SQLite queue leases."""

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import logging
from math import isfinite
import os
import sqlite3
from uuid import uuid4

from . import research_autonomy as autonomy
from .research_models import (
    AgentAutomationPolicy, AgentProbeRequest, AgentProbeResult, AgentQueueMetrics, AgentTaskMonitor, AgentTaskRequest,
    AgentTaskResult, AgentTopicFilter,
)
from .research_store import ResearchConflict, _iso, _LEASE_TIME
from .vendor_config import demo_data_enabled
from .research_orchestrator import ResearchTaskExecutor
from .research_tools import build_research_tool_registry


LOGGER = logging.getLogger(__name__)
TERMINAL = frozenset({"completed", "failed", "needs_review", "cancelled"})


class AgentUnavailable(Exception):
    pass


class AgentRetryRejected(Exception):
    pass


class _ServiceBlocked(Exception):
    """Another assignment observed a cooldown between two requests of this one."""

    def __init__(self, until: datetime):
        self.until = until


@dataclass
class _TaskJob:
    request: AgentTaskRequest
    state: AgentTaskResult
    worker_id: str
    cancel_event: asyncio.Event
    cancelled: bool = False
    service: str | None = None
    review_service: str | None = None


def _positive_int(name: str, default: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        return default
    return min(max(value, 1), maximum)


def _nonnegative_float(name: str, default: float, maximum: float) -> float:
    try:
        value = float(os.getenv(name, str(default)))
    except ValueError:
        return default
    return min(max(value, 0.0), maximum) if isfinite(value) else default


class ResearchTaskManager:
    def __init__(
        self,
        engine_getter: Callable[[], object],
        markets_getter: Callable[[], object | None],
        store,
        *,
        clock: Callable[[], datetime] | None = None,
        model_getter: Callable[[], object | None] | None = None,
        max_concurrency: int | None = None,
        heartbeat_seconds: int | float | None = None,
        lease_seconds: int | float | None = None,
        retry_backoff_seconds: int | float | None = None,
    ):
        self.engine_getter = engine_getter
        self.markets_getter = markets_getter
        self.store = store
        self.clock = clock or (lambda: datetime.now(UTC))
        self.model_getter = model_getter or (lambda: self.engine_getter().local_model
                                              or getattr(self.engine_getter(), "acp_agent_model", None))
        self.max_concurrency = max_concurrency or _positive_int("RICHMAN_AGENT_MAX_CONCURRENCY", 2, 16)
        self.heartbeat_seconds = heartbeat_seconds or _positive_int("RICHMAN_AGENT_SSE_HEARTBEAT_SECONDS", 15, 300)
        self.lease_seconds = lease_seconds or _positive_int("RICHMAN_AGENT_LEASE_SECONDS", 120, 3600)
        self.retry_backoff_seconds = (
            retry_backoff_seconds
            if retry_backoff_seconds is not None
            else _nonnegative_float("RICHMAN_AGENT_RETRY_BACKOFF_SECONDS", 1.0, 300.0)
        )
        self._wake = asyncio.Event()
        self._scan = asyncio.Event()
        self._collector: asyncio.Task | None = None
        self._supervisor: asyncio.Task | None = None
        self._degraded = False
        self._next_scan = None
        self._jobs: dict[str, _TaskJob] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._workers: set[asyncio.Task] = set()
        self._worker_ids: set[str] = set()
        self._unavailable_workers: set[str] = set()
        self._subscribers: dict[str, set[asyncio.Queue[AgentTaskResult]]] = {}
        self._store_lock = asyncio.Lock()
        self._lifecycle = asyncio.Lock()
        self._checking = asyncio.Lock()
        self._started = False
        self._closing = False

    async def start(self) -> None:
        async with self._lifecycle:
            await self._start()

    async def _start(self) -> None:
        if self._started or self.store.read_only:
            return
        engine = self.engine_getter()
        self._closing = False
        recovered = await self._store_call(
            self.store.recover_unleased_agent_tasks, self.clock().astimezone(UTC),
        )
        for state in recovered:
            await self._publish(state)
        self._workers = {asyncio.create_task(self._worker()) for _ in range(self.max_concurrency)}
        self._wake.set()
        if hasattr(engine, "on_research_update"):
            engine.on_research_update = self._scan.set
            self._supervisor = asyncio.create_task(self._plan(), name="research-agent-planner")
        self._started = True

    async def _plan(self) -> None:
        while not self._closing:
            self._scan.clear()
            try:
                engine = self.engine_getter()
                if engine.automatic and autonomy.provider_for(engine):
                    queued = await self._store_call(
                        autonomy.scan, engine, self.clock(), self.max_concurrency * 2, demo=demo_data_enabled(),
                    )
                    if queued is None:
                        continue
                    if queued:
                        self._wake.set()
                collector = getattr(engine, "acquisition", None)
                if self._collector and self._collector.done():
                    finished, self._collector = self._collector, None
                    finished.result()
                if collector and not self._collector and not self._closing:
                    self._collector = asyncio.create_task(asyncio.to_thread(collector.scan))
                self._degraded = False
            except Exception as exc:
                self._degraded = True
                LOGGER.warning("Research planner will retry (%s)", type(exc).__name__)
            self._next_scan = self.clock().astimezone(UTC) + timedelta(seconds=autonomy.SCAN_SECONDS)
            try:
                await asyncio.wait_for(self._scan.wait(), timeout=autonomy.SCAN_SECONDS)
            except TimeoutError:
                pass

    async def automation(self):
        engine = self.engine_getter()
        if hasattr(engine, "automatic"):
            return await self._store_call(autonomy.status, engine, self.clock().astimezone(UTC),
                                          degraded=self._degraded or bool(self._unavailable_workers),
                                          next_scan=self._next_scan)
        return None

    async def configure(self, edit: AgentAutomationPolicy):
        await self._store_call(autonomy.configure, self.engine_getter(), edit)
        self._scan.set()
        self._wake.set()
        return await self.automation()

    def _approval(self, provider: str, service: str, model, job: _TaskJob | None = None):
        """Recheck the shared queue and in-memory credentials before each automatic request."""
        # Never use key material in persisted service identifiers, logs or API responses.
        key = getattr(model, "api_key", None)
        environment = dict(getattr(model, "provider_env", {}) or {})
        review_service = autonomy.service_id(model, reviewer=True)

        def check_control():
            with self.store.connect() as db:
                db.execute("BEGIN")
                at = _iso(self.clock())
                if job and not db.execute(f"""
                    SELECT 1 FROM research_agent_task WHERE id=? AND worker_id=? AND status='running'
                        AND attempts=? AND lease_until>? AND {_LEASE_TIME}
                """, (job.state.id, job.worker_id, job.state.attempts, at)).fetchone():
                    # A cancellation or a new owner in another process is authoritative.
                    raise asyncio.CancelledError
                if provider == "acp":
                    policy = autonomy.policy(db, self.engine_getter())
                    if not policy.allowAcp or policy.acpRoute != service:
                        return False
                blocked = db.execute("""
                    SELECT until FROM research_agent_backoff WHERE service IN (?, ?) AND until>?
                    ORDER BY until DESC LIMIT 1
                """, (service, review_service, at)).fetchone()
                if blocked and job:
                    raise _ServiceBlocked(datetime.fromisoformat(blocked[0]))
                return not blocked

        async def approved():
            if not await self._store_call(check_control):
                return False
            current = self.model_getter()
            return (autonomy.provider_for(self.engine_getter()) == provider
                    and autonomy.service_id(current) == service
                    and autonomy.service_id(current, reviewer=True) == review_service
                    and getattr(current, "api_key", None) == key
                    and (getattr(current, "provider_env", {}) or {}) == environment
                    and getattr(current, "max_tokens", None) == getattr(model, "max_tokens", None))
        return approved

    async def probe(self, edit: AgentProbeRequest) -> AgentProbeResult:
        from .research_agent_probe import check_model

        if self._checking.locked():
            raise ResearchConflict("agent_probe_busy")
        async with self._checking:
            model = self.model_getter()
            state = await self.automation()
            if (self.store.read_only or not state or not model or self.model_getter() is not model
                    or edit.policy != state.policy or edit.provider != state.provider or edit.model != state.model
                    or edit.reviewModel != state.reviewModel
                    or edit.provider == "acp" and not state.policy.allowAcp):
                raise ResearchConflict("agent_automation_changed")
            if state.blockedUntil:
                raise ResearchConflict("agent_probe_cooldown")
            return await check_model(model, self._approval(edit.provider, autonomy.service_id(model), model))

    async def _ensure_started(self) -> None:
        if not self._started:
            await self.start()

    async def _store_call(self, function, *args, **kwargs):
        async with self._store_lock:
            # Cancelling the await does not stop a SQLite worker. Keep the lock
            # until its transaction finishes, including during lifespan shutdown.
            operation = asyncio.create_task(asyncio.to_thread(function, *args, **kwargs))
            try:
                return await asyncio.shield(operation)
            except asyncio.CancelledError:
                await asyncio.gather(operation, return_exceptions=True)
                raise

    async def submit(self, request: AgentTaskRequest) -> AgentTaskResult:
        await self._ensure_started()
        model = self.model_getter()
        if model is None or self.store.read_only:
            raise AgentUnavailable
        task_id = uuid4().hex
        created = self.clock().astimezone(UTC)
        state = AgentTaskResult(
            id=task_id,
            createdAt=created,
            question=request.question,
            status="queued",
            model=model.name,
            template=request.template,
            priority=request.priority,
            rounds=0,
            toolCalls=0,
        )
        await self._store_call(self.store.save_agent_task, state, request, available_at=created, attempts=0)
        self._wake.set()
        await self._publish(state)
        return state

    async def _worker(self) -> None:
        worker_id = uuid4().hex
        self._worker_ids.add(worker_id)
        delay = 1
        try:
            while not self._closing:
                try:
                    now = self.clock().astimezone(UTC)
                    engine = self.engine_getter()
                    provider = autonomy.provider_for(engine) if getattr(engine, "automatic", False) else None
                    model = self.model_getter() if provider else None
                    service = autonomy.service_id(model)
                    review_service = autonomy.service_id(model, reviewer=True)
                    claimed = await self._store_call(
                        self.store.claim_next_agent_task, worker_id, now,
                        now + timedelta(seconds=self.lease_seconds), provider, service, self.max_concurrency, review_service,
                    )
                except Exception as exc:
                    # A transient configuration lookup or queue failure must not
                    # permanently retire a worker. Never log connection details.
                    self._unavailable_workers.add(worker_id)
                    LOGGER.warning("Research worker will retry in %ds (%s)", delay, type(exc).__name__)
                    await asyncio.sleep(delay)
                    delay = min(delay * 2, 30)
                    continue
                self._unavailable_workers.discard(worker_id)
                delay = 1
                if claimed is None:
                    self._wake.clear()
                    try:
                        await asyncio.wait_for(self._wake.wait(), timeout=0.25)
                    except TimeoutError:
                        pass
                    continue
                state, request = claimed
                job = _TaskJob(request, state, worker_id, asyncio.Event(), review_service=review_service)
                self._jobs[state.id] = job
                runner = asyncio.create_task(self._run(job, provider, service))
                self._tasks[state.id] = runner
                try:
                    await runner
                except asyncio.CancelledError:
                    if self._closing or asyncio.current_task().cancelling():
                        return
                except Exception as exc:
                    LOGGER.warning("Research worker interrupted (%s), lease will expire", type(exc).__name__)
                finally:
                    if self._jobs.get(state.id) is job:
                        self._tasks.pop(state.id, None)
                        self._jobs.pop(state.id, None)
                if self._closing:
                    return
        except asyncio.CancelledError:
            return
        finally:
            self._worker_ids.discard(worker_id)
            self._unavailable_workers.discard(worker_id)

    async def _run(self, job: _TaskJob, provider: str | None, service: str | None) -> None:
        initial = job.state
        task_id = initial.id
        if job.cancelled or initial.status in TERMINAL:
            return
        running = initial
        await self._publish(running)

        async def update(state: AgentTaskResult) -> None:
            state = state.model_copy(update={
                "priority": job.state.priority,
                "attempts": job.state.attempts,
                "automaticRetries": initial.automaticRetries,
                "modelCalls": [*initial.modelCalls, *state.modelCalls],
                "nextRetryAt": None,
            })
            job.state = state
            await self._save_publish(job, state)

        async def renew_lease() -> None:
            interval = self.lease_seconds / 3
            while True:
                await asyncio.sleep(interval)
                now = self.clock().astimezone(UTC)
                try:
                    held = await self._store_call(
                        self.store.renew_agent_lease, task_id, job.worker_id, initial.attempts,
                        now + timedelta(seconds=self.lease_seconds), lease_clock=self.clock,
                    )
                except sqlite3.Error:
                    held = False
                if not held:
                    job.cancel_event.set()
                    runner.cancel()
                    return

        runner = asyncio.current_task()
        lease_task = asyncio.create_task(renew_lease())
        try:
            engine = self.engine_getter()
            model = self.model_getter()
            job.service = autonomy.service_id(model)
            if initial.origin and (not engine.automatic or not model or service != job.service
                                   or job.review_service != autonomy.service_id(model, reviewer=True)
                                   or autonomy.provider_for(engine) != provider):
                await self._save_publish(job, initial.model_copy(update={"status": "queued"}))
                return
            if model is None:
                final = running.model_copy(update={"status": "failed", "limitations": ["本地研究模型不可用。"]})
            else:
                executor = ResearchTaskExecutor(
                    model,
                    build_research_tool_registry(engine),
                    engine,
                    prediction_markets=self.markets_getter(),
                    clock=self.clock,
                )
                final = await executor.run(
                    job.request.question,
                    max_rounds=job.request.maxRounds,
                    max_tool_calls=job.request.maxToolCalls,
                    scopes=set(job.request.scopes),
                    task_id=task_id,
                    created_at=initial.createdAt,
                    attempt=initial.attempts,
                    template=job.request.template,
                    origin=initial.origin,
                    approved=self._approval(provider, service, model, job) if initial.origin else None,
                    cancel_event=job.cancel_event,
                    on_update=update,
                )
                final = final.model_copy(update={
                    "priority": initial.priority,
                    "attempts": initial.attempts,
                    "automaticRetries": initial.automaticRetries,
                    "modelCalls": [*initial.modelCalls, *final.modelCalls],
                    "nextRetryAt": None,
                    "limitations": [*initial.limitations, *final.limitations],
                })
            if (final.status == "failed" and initial.automaticRetries < job.request.maxRetries
                    and (not final.failure or final.failure.retryable)):
                await self._retry(job, final)
                return
        except _ServiceBlocked as pending:
            # This worker received no failure. Release its slot without charging
            # a retry. The existing deadline must not be extended by this wait.
            queued = job.state.model_copy(update={
                "status": "queued", "nextRetryAt": pending.until, "failure": None,
                "limitations": [*job.state.limitations, "同一模型暂缓调用，等待服务恢复。"],
            })
            await self._save_publish(job, queued, available_at=pending.until)
            return
        except asyncio.CancelledError:
            if not self._closing:
                # User cancellation and lost ownership are already authoritative in SQLite.
                return
            current = await self._store_call(self.store.agent_task, task_id)
            if current and current.status == "running" and current.attempts == initial.attempts:
                queued = (current or running).model_copy(update={
                    "status": "queued",
                    "nextRetryAt": self.clock().astimezone(UTC),
                    "limitations": [*((current or running).limitations), "进程关闭后等待恢复。"],
                })
                await self._save_publish(job, queued, available_at=queued.nextRetryAt)
            return
        except Exception:
            current = await self._store_call(self.store.agent_task, task_id)
            failed = (current or running).model_copy(update={
                "status": "failed",
                "nextRetryAt": None,
                "limitations": [*((current or running).limitations), "后台任务执行失败。"],
            })
            if failed.automaticRetries < job.request.maxRetries:
                await self._retry(job, failed)
                return
            final = failed
        finally:
            lease_task.cancel()
            await asyncio.gather(lease_task, return_exceptions=True)
        job.state = final
        await self._save_publish(job, final)

    async def _retry(self, job: _TaskJob, failed: AgentTaskResult) -> None:
        # Claim numbers track audit history, including restarts. Only actual
        # failure retries consume the allowance of this submission.
        delay = self.retry_backoff_seconds * (2 ** failed.automaticRetries)
        if failed.failure:
            delay = max(delay, failed.failure.retryAfterSeconds)
        retry_at = self.clock().astimezone(UTC) + timedelta(seconds=delay)
        queued = failed.model_copy(update={
            "status": "queued",
            "automaticRetries": failed.automaticRetries + 1,
            "nextRetryAt": retry_at,
            "limitations": [*failed.limitations, f"第 {failed.attempts} 次执行失败，等待自动重试。"],
        })
        job.state = queued
        await self._save_publish(job, queued, available_at=retry_at)
        self._wake.set()

    async def _save_publish(
        self,
        job: _TaskJob,
        state: AgentTaskResult,
        *,
        available_at: datetime | None = None,
    ) -> None:
        # Never look up the owner by task ID here. An immediate retry may already
        # have claimed this ID on another local worker.
        kwargs = {"attempts": state.attempts}
        if state.status == "running":
            kwargs.update({"worker_id": job.worker_id})
            now = self.clock().astimezone(UTC)
            kwargs["lease_until"] = now + timedelta(seconds=self.lease_seconds)
        if job.service and state.origin and state.failure and state.status in ("queued", "failed"):
            failure = state.failure
            delay = max(failure.retryAfterSeconds, 300 if not failure.retryable else 30 if state.status == "failed" else 0)
            now = self.clock().astimezone(UTC)
            until = max(available_at or now, now + timedelta(seconds=delay))
            if until > now:
                in_review = state.modelCalls and state.modelCalls[-1].phase == "challenge"
                service = job.review_service if job.review_service and in_review else job.service
                kwargs["backoff"] = (service, until, failure.code)
        saved = await self._store_call(
            self.store.save_agent_task, state, job.request,
            available_at=available_at, owner=job.worker_id, lease_clock=self.clock, **kwargs,
        )
        if not saved:
            raise asyncio.CancelledError
        await self._publish(state)
        if state.origin and state.status in TERMINAL:
            self._scan.set()

    async def _publish(self, state: AgentTaskResult) -> None:
        if not self._subscribers.get(state.id):
            return
        snapshot = state.model_copy(deep=True)
        for queue in tuple(self._subscribers.get(state.id, ())):
            if queue.full():
                queue.get_nowait()
            queue.put_nowait(snapshot)

    def get(self, task_id: str) -> AgentTaskResult | None:
        return self.store.agent_task(task_id)

    async def monitor(self, *, limit: int = 40, status: str | None = None, compact: bool = False,
                      topic_filter: AgentTopicFilter = "all", topic_page: int = 1,
                      topic_history: str | None = None, topic_report: str | None = None) -> AgentTaskMonitor:
        await self._ensure_started()
        now = self.clock().astimezone(UTC)
        metrics = await self._store_call(
            self.store.agent_task_metrics, now, self.max_concurrency,
        )
        tasks = await self._store_call(self.store.agent_tasks, status, limit, compact=compact)
        metrics["needsReview"] = metrics.pop("needs_review")
        topics = finding = quality = None
        if compact:
            quality = await self._store_call(autonomy.run_quality, self.store)
            topics = await self._store_call(autonomy.topic_page, self.store, topic_filter, topic_page,
                                            topic_history, topic_report)
            if topic_report is None:
                finding = await self._store_call(self.store.latest_agent_finding)
        return AgentTaskMonitor(metrics=AgentQueueMetrics(**metrics), tasks=tasks, compact=compact,
                                quality=quality, topics=topics, latestFinding=finding, automation=await self.automation())

    async def retry(self, task_id: str) -> AgentTaskResult | None:
        if self.store.read_only:
            raise ResearchConflict("agent_read_only")
        await self._ensure_started()
        state = await self._store_call(self.store.agent_task, task_id)
        if state is None:
            return None
        if state.retryBlocked or state.status not in {"failed", "needs_review", "cancelled"}:
            raise AgentRetryRejected
        try:
            request = await self._store_call(self.store.agent_task_request, task_id)
        except (ValueError, TypeError, sqlite3.DatabaseError):
            raise AgentRetryRejected from None
        if request is None:
            if state.origin:
                raise AgentRetryRejected
            request = AgentTaskRequest(question=state.question, priority=state.priority, template=state.template)
        if (request.question != state.question or request.template != state.template
                or state.origin and request.scopes != ["public"]):
            raise AgentRetryRejected
        now = self.clock().astimezone(UTC)
        queued = state.model_copy(update={
            "status": "queued",
            "nextRetryAt": None,
            "automaticRetries": 0,
            "failure": None,
            "waitingForEvidence": False,
            "limitations": [*state.limitations, "管理员已手动重新排队任务。"],
        })
        if not await self._store_call(
            self.store.save_agent_task, queued, request, available_at=now,
            lease_until=None, worker_id=None, attempts=state.attempts, expected=(state.status, state.attempts),
        ):
            raise AgentRetryRejected
        await self._publish(queued)
        self._wake.set()
        return queued

    async def cancel(self, task_id: str) -> AgentTaskResult | None:
        if self.store.read_only:
            raise ResearchConflict("agent_read_only")
        await self._ensure_started()
        while True:
            state = await self._store_call(self.store.agent_task, task_id)
            if state is None or state.status in TERMINAL:
                return state
            cancelled = state.model_copy(update={
                "status": "cancelled", "nextRetryAt": None,
                "limitations": [*state.limitations, "任务已由用户取消。"],
            })
            if await self._store_call(self.store.save_agent_task, cancelled, expected=(state.status, state.attempts)):
                break
        job = self._jobs.get(task_id)
        if job is not None and job.state.attempts == state.attempts:
            job.cancelled = True
            job.cancel_event.set()
            task = self._tasks.get(task_id)
            if task is not None and not task.done():
                task.cancel()
        await self._publish(cancelled)
        if state.origin:
            self._scan.set()
        self._wake.set()
        return cancelled

    async def stream(self, task_id: str) -> AsyncIterator[AgentTaskResult | None]:
        queue: asyncio.Queue[AgentTaskResult] = asyncio.Queue(maxsize=8)
        self._subscribers.setdefault(task_id, set()).add(queue)
        try:
            current = await self._store_call(self.store.agent_task, task_id)
            if current is None:
                return
            yield current
            if current.status in TERMINAL:
                return
            while True:
                try:
                    state = await asyncio.wait_for(queue.get(), timeout=self.heartbeat_seconds)
                except TimeoutError:
                    # Another process may own the lease. Its updates cannot reach this in-process queue.
                    state = await self._store_call(self.store.agent_task, task_id)
                    if state is None or state == current:
                        yield None
                        continue
                if state == current or state.attempts < current.attempts:
                    continue
                current = state
                yield state
                if state.status in TERMINAL:
                    return
        finally:
            subscribers = self._subscribers.get(task_id)
            if subscribers is not None:
                subscribers.discard(queue)
                if not subscribers:
                    self._subscribers.pop(task_id, None)

    async def close(self) -> None:
        async with self._lifecycle:
            await self._close()

    async def _close(self) -> None:
        self._closing = True
        if self._supervisor:
            self.engine_getter().on_research_update = None
            self._supervisor.cancel()
            await asyncio.gather(self._supervisor, return_exceptions=True)
            self._supervisor = None
        if self._collector:
            await asyncio.gather(self._collector, return_exceptions=True)
            self._collector = None
        tasks = tuple(self._tasks.values())
        workers = tuple(self._workers)
        worker_ids = tuple(self._worker_ids)
        if tasks:
            try:
                await asyncio.wait_for(asyncio.gather(*tasks, return_exceptions=True), timeout=0.1)
            except TimeoutError:
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
        for worker in workers:
            if not worker.done():
                worker.cancel()
        if workers:
            await asyncio.gather(*workers, return_exceptions=True)
        now = self.clock().astimezone(UTC)
        for worker_id in worker_ids:
            try:
                await self._store_call(self.store.release_agent_leases, worker_id, now)
            except sqlite3.Error:
                # The database may already be offline or corrupt. A surviving process
                # can reclaim the bounded lease once the archive is healthy again.
                LOGGER.warning("Cannot release research leases during shutdown. Waiting for expiry")
        self._tasks.clear()
        self._workers.clear()
        self._jobs.clear()
        self._worker_ids.clear()
        self._started = False
