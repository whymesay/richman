"""Persistent background lifecycle with priority, retries and SQLite queue leases."""

import asyncio
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import os
from uuid import uuid4

from .research_models import AgentQueueMetrics, AgentTaskMonitor, AgentTaskRequest, AgentTaskResult
from .research_orchestrator import ResearchTaskExecutor
from .research_tools import build_research_tool_registry


TERMINAL = frozenset({"completed", "failed", "needs_review", "cancelled"})


class AgentUnavailable(Exception):
    pass


class AgentRetryRejected(Exception):
    pass


@dataclass
class _TaskJob:
    request: AgentTaskRequest
    state: AgentTaskResult
    worker_id: str
    cancel_event: asyncio.Event
    cancelled: bool = False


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
    return min(max(value, 0.0), maximum)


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
        self.model_getter = model_getter or (lambda: self.engine_getter().local_model)
        self.max_concurrency = max_concurrency or _positive_int("RICHMAN_AGENT_MAX_CONCURRENCY", 2, 16)
        self.heartbeat_seconds = heartbeat_seconds or _positive_int("RICHMAN_AGENT_SSE_HEARTBEAT_SECONDS", 15, 300)
        self.lease_seconds = lease_seconds or _positive_int("RICHMAN_AGENT_LEASE_SECONDS", 120, 3600)
        self.retry_backoff_seconds = (
            retry_backoff_seconds
            if retry_backoff_seconds is not None
            else _nonnegative_float("RICHMAN_AGENT_RETRY_BACKOFF_SECONDS", 1.0, 300.0)
        )
        self._wake = asyncio.Event()
        self._jobs: dict[str, _TaskJob] = {}
        self._tasks: dict[str, asyncio.Task] = {}
        self._workers: set[asyncio.Task] = set()
        self._worker_ids: set[str] = set()
        self._subscribers: dict[str, set[asyncio.Queue[AgentTaskResult]]] = {}
        self._store_lock = asyncio.Lock()
        self._started = False
        self._closing = False

    async def start(self) -> None:
        if self._started or self.store.read_only:
            return
        self._started = True
        self._closing = False
        recovered = await self._store_call(
            self.store.recover_unleased_agent_tasks, self.clock().astimezone(UTC),
        )
        for state in recovered:
            await self._publish(state)
        self._workers = {asyncio.create_task(self._worker()) for _ in range(self.max_concurrency)}
        self._wake.set()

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
        try:
            while True:
                now = self.clock().astimezone(UTC)
                claimed = await self._store_call(
                    self.store.claim_next_agent_task,
                    worker_id,
                    now,
                    now + timedelta(seconds=self.lease_seconds),
                )
                if claimed is None:
                    self._wake.clear()
                    try:
                        await asyncio.wait_for(self._wake.wait(), timeout=0.25)
                    except TimeoutError:
                        pass
                    continue
                state, request = claimed
                job = _TaskJob(request, state, worker_id, asyncio.Event())
                self._jobs[state.id] = job
                runner = asyncio.create_task(self._run(job))
                self._tasks[state.id] = runner
                try:
                    await runner
                finally:
                    self._tasks.pop(state.id, None)
                    self._jobs.pop(state.id, None)
                if self._closing:
                    return
        except asyncio.CancelledError:
            return
        finally:
            self._worker_ids.discard(worker_id)

    async def _run(self, job: _TaskJob) -> None:
        initial = job.state
        task_id = initial.id
        if job.cancelled or initial.status in TERMINAL:
            return
        running = initial.model_copy(update={"status": "running", "nextRetryAt": None})
        job.state = running
        await self._save_publish(running)

        async def update(state: AgentTaskResult) -> None:
            state = state.model_copy(update={
                "priority": job.state.priority,
                "attempts": job.state.attempts,
                "nextRetryAt": None,
            })
            job.state = state
            await self._save_publish(state)

        async def renew_lease() -> None:
            interval = max(0.5, self.lease_seconds / 3)
            while True:
                await asyncio.sleep(interval)
                now = self.clock().astimezone(UTC)
                await self._store_call(
                    self.store.save_agent_task,
                    job.state,
                    job.request,
                    lease_until=now + timedelta(seconds=self.lease_seconds),
                    worker_id=job.worker_id,
                    attempts=job.state.attempts,
                )

        lease_task = asyncio.create_task(renew_lease())
        try:
            engine = self.engine_getter()
            model = self.model_getter()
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
                    template=job.request.template,
                    cancel_event=job.cancel_event,
                    on_update=update,
                )
                final = final.model_copy(update={
                    "priority": initial.priority,
                    "attempts": initial.attempts,
                    "nextRetryAt": None,
                    "limitations": [*initial.limitations, *final.limitations],
                })
            if final.status == "failed" and initial.attempts <= job.request.maxRetries:
                await self._retry(job, final)
                return
        except asyncio.CancelledError:
            current = await self._store_call(self.store.agent_task, task_id)
            if self._closing:
                queued = (current or running).model_copy(update={
                    "status": "queued",
                    "nextRetryAt": self.clock().astimezone(UTC),
                    "limitations": [*((current or running).limitations), "进程关闭后等待恢复。"],
                })
                await self._save_publish(queued, available_at=queued.nextRetryAt, clear_lease=True)
                return
            final = current if current is not None and current.status == "cancelled" else (
                current or running
            ).model_copy(update={
                "status": "cancelled",
                "nextRetryAt": None,
                "limitations": [*((current or running).limitations), "任务已由用户取消。"],
            })
        except Exception:
            current = await self._store_call(self.store.agent_task, task_id)
            failed = (current or running).model_copy(update={
                "status": "failed",
                "nextRetryAt": None,
                "limitations": [*((current or running).limitations), "后台任务执行失败。"],
            })
            if failed.attempts <= job.request.maxRetries:
                await self._retry(job, failed)
                return
            final = failed
        finally:
            lease_task.cancel()
            await asyncio.gather(lease_task, return_exceptions=True)
        job.state = final
        await self._save_publish(final, clear_lease=True)

    async def _retry(self, job: _TaskJob, failed: AgentTaskResult) -> None:
        delay = self.retry_backoff_seconds * (2 ** max(failed.attempts - 1, 0))
        retry_at = self.clock().astimezone(UTC) + timedelta(seconds=delay)
        queued = failed.model_copy(update={
            "status": "queued",
            "nextRetryAt": retry_at,
            "limitations": [*failed.limitations, f"第 {failed.attempts} 次执行失败，等待自动重试。"],
        })
        job.state = queued
        await self._save_publish(queued, available_at=retry_at, clear_lease=True)
        self._wake.set()

    async def _save_publish(
        self,
        state: AgentTaskResult,
        *,
        available_at: datetime | None = None,
        clear_lease: bool = False,
    ) -> None:
        job = self._jobs.get(state.id)
        kwargs = {"attempts": state.attempts}
        if job is not None and state.status == "running" and not clear_lease:
            kwargs.update({"worker_id": job.worker_id})
            now = self.clock().astimezone(UTC)
            kwargs["lease_until"] = now + timedelta(seconds=self.lease_seconds)
        elif clear_lease:
            kwargs.update({"lease_until": None, "worker_id": None})
        await self._store_call(
            self.store.save_agent_task, state, job.request if job else None,
            available_at=available_at, **kwargs,
        )
        await self._publish(state)

    async def _publish(self, state: AgentTaskResult) -> None:
        snapshot = state.model_copy(deep=True)
        for queue in tuple(self._subscribers.get(state.id, ())):
            queue.put_nowait(snapshot)

    def get(self, task_id: str) -> AgentTaskResult | None:
        return self.store.agent_task(task_id)

    async def monitor(self, *, limit: int = 40, status: str | None = None) -> AgentTaskMonitor:
        await self._ensure_started()
        now = self.clock().astimezone(UTC)
        metrics = await self._store_call(
            self.store.agent_task_metrics, now, self.max_concurrency,
        )
        tasks = await self._store_call(self.store.agent_tasks, status, limit)
        metrics["needsReview"] = metrics.pop("needs_review")
        return AgentTaskMonitor(metrics=AgentQueueMetrics(**metrics), tasks=tasks)

    async def retry(self, task_id: str) -> AgentTaskResult | None:
        await self._ensure_started()
        state = await self._store_call(self.store.agent_task, task_id)
        if state is None:
            return None
        if state.status not in {"failed", "needs_review", "cancelled"}:
            raise AgentRetryRejected
        request = await self._store_call(self.store.agent_task_request, task_id)
        request = request or AgentTaskRequest(question=state.question, priority=state.priority)
        now = self.clock().astimezone(UTC)
        queued = state.model_copy(update={
            "status": "queued",
            "nextRetryAt": None,
            "limitations": [*state.limitations, "管理员已手动重新排队任务。"],
        })
        await self._store_call(
            self.store.save_agent_task, queued, request, available_at=now,
            lease_until=None, worker_id=None, attempts=state.attempts,
        )
        await self._publish(queued)
        self._wake.set()
        return queued

    async def cancel(self, task_id: str) -> AgentTaskResult | None:
        await self._ensure_started()
        state = await self._store_call(self.store.agent_task, task_id)
        if state is None:
            return None
        if state.status in TERMINAL:
            return state
        cancelled = state.model_copy(update={
            "status": "cancelled", "nextRetryAt": None,
            "limitations": [*state.limitations, "任务已由用户取消。"],
        })
        job = self._jobs.get(task_id)
        if job is not None:
            job.cancelled = True
            job.cancel_event.set()
        await self._save_publish(cancelled, clear_lease=True)
        task = self._tasks.get(task_id)
        if task is not None and not task.done():
            task.cancel()
        self._wake.set()
        return cancelled

    async def stream(self, task_id: str) -> AsyncIterator[AgentTaskResult | None]:
        queue: asyncio.Queue[AgentTaskResult] = asyncio.Queue()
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
                    yield None
                    continue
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
        self._closing = True
        for job in self._jobs.values():
            job.cancel_event.set()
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
            await self._store_call(self.store.release_agent_leases, worker_id, now)
        self._tasks.clear()
        self._workers.clear()
        self._jobs.clear()
        self._worker_ids.clear()
        self._started = False
