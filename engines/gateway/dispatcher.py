"""Task Dispatcher — the Gateway's execution core (PAF §6.1 Task Dispatch).

Owns the whole lifecycle of a task: create the record, emit ``task.created`` /
``task.queued``, stream the engine's events into the durable log while fanning
them out live, then land the terminal state, result and artifacts.

Two invariants worth stating explicitly:

* **The Gateway's record is authoritative.**  An engine's event may arrive after
  a cancel; the state machine rejects the backwards edge and the event is still
  persisted (audit trail), but the task does not resurrect.
* **One run per task.**  ``_runs`` is the only thing keeping the background
  coroutine alive; a retry replaces it, and shutdown cancels it.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional

from engines.gateway.artifacts import ArtifactStore
from engines.gateway.client import EngineClient
from engines.gateway.events import EventBus
from engines.gateway.registry import EngineRegistry
from engines.gateway.store import TaskStore
from engines.protocol.errors import (
    EngineError,
    EngineUnavailable,
    InvalidTransition,
    TaskNotControllable,
    TaskNotFound,
)
from engines.protocol.models import (
    Artifact,
    ControlRequest,
    EngineContext,
    EventType,
    Task,
    TaskControlAction,
    TaskEvent,
    TaskRequest,
    TaskState,
    new_id,
    utcnow,
)
from engines.protocol.states import can_transition, is_terminal

logger = logging.getLogger(__name__)

#: Events that end a run.  The stream is closed right after one of these.
_TERMINAL_EVENTS = {
    EventType.TASK_COMPLETED.value,
    EventType.TASK_FAILED.value,
    EventType.TASK_CANCELLED.value,
    EventType.TASK_INTERRUPTED.value,
}

#: Retrying is only meaningful once a run has stopped.
_RETRYABLE = {TaskState.FAILED, TaskState.CANCELLED, TaskState.INTERRUPTED}


class TaskDispatcher:
    """Create, run, control and recover tasks."""

    def __init__(
        self,
        store: TaskStore,
        bus: EventBus,
        artifacts: ArtifactStore,
        registry: EngineRegistry,
        *,
        client_factory=None,
    ) -> None:
        self.store = store
        self.bus = bus
        self.artifacts = artifacts
        self.registry = registry
        self._client_factory = client_factory or EngineClient
        self._runs: Dict[str, asyncio.Task] = {}
        self._clients: list[EngineClient] = []

    # -- lifecycle -------------------------------------------------------
    async def aclose(self) -> None:
        """Cancel every background run and close engine connections."""
        for run in list(self._runs.values()):
            run.cancel()
        if self._runs:
            await asyncio.gather(*self._runs.values(), return_exceptions=True)
        self._runs.clear()
        for client in self._clients:
            await client.aclose()
        self._clients.clear()

    def _new_client(self) -> EngineClient:
        client = self._client_factory()
        self._clients.append(client)
        return client

    # -- submission ------------------------------------------------------
    async def submit(self, request: TaskRequest) -> Task:
        """Create and start a task.  Re-submitting a live ``task_id`` is idempotent."""
        info = self.registry.get(request.engine_id)  # raises EngineNotFound

        task_id = request.task_id or new_id("task")
        existing = self.store.get_task(task_id)
        if existing is not None:
            if not is_terminal(existing.state) and existing.state is not TaskState.CREATED:
                return existing
            raise EngineError(
                f"task {task_id} already exists in state {existing.state.value}",
                detail={"task_id": task_id, "state": existing.state.value},
            )

        context = EngineContext(
            task_id=task_id,
            objective=request.objective,
            project=request.project,
            knowledge=request.knowledge,
            model=request.model,
            permissions=request.permissions,
            history=request.history,
            options=request.options,
        )
        task = Task(
            task_id=task_id,
            engine_id=info.engine_id,
            state=TaskState.CREATED,
            objective=request.objective,
            context=context,
        )
        self.store.create_task(task)
        await self._emit(task, EventType.TASK_CREATED, TaskState.CREATED, {"engine_id": info.engine_id})
        await self._transition(task, TaskState.QUEUED, EventType.TASK_QUEUED)
        self._spawn(task.task_id)
        return task

    def _spawn(self, task_id: str) -> None:
        previous = self._runs.get(task_id)
        if previous is not None and not previous.done():  # pragma: no cover - guarded by state
            previous.cancel()
        self.bus.reopen(task_id)
        self._runs[task_id] = asyncio.create_task(self._run(task_id), name=f"paf-task-{task_id}")

    # -- run loop --------------------------------------------------------
    async def _run(self, task_id: str) -> None:
        task = self.store.get_task(task_id)
        if task is None:  # pragma: no cover - deleted between submit and run
            return
        client = self._new_client()
        try:
            info = self.registry.get(task.engine_id)
            async for event in client.stream_task(info, task.context or EngineContext(task_id=task_id, objective=task.objective)):
                await self._ingest(task, event)
                if event.event_type in _TERMINAL_EVENTS:
                    break
        except EngineUnavailable as exc:
            await self._fail(task, exc.to_dict())
        except asyncio.CancelledError:
            await self._interrupt(task, "gateway shutdown")
            raise
        except Exception as exc:  # noqa: BLE001 - a broken engine must not wedge the task
            logger.exception("task %s failed in the gateway", task_id)
            await self._fail(task, {"code": "engine_error", "message": f"{type(exc).__name__}: {exc}"})
        finally:
            await self._finish(task_id)

    async def _finish(self, task_id: str) -> None:
        self.bus.close(task_id)
        self._runs.pop(task_id, None)

    async def _ingest(self, task: Task, event: TaskEvent) -> None:
        """Persist one engine event and fold its state into the task record.

        The engine numbers its own events from 1; the Gateway's log is the
        single monotonic sequence a client resumes from, so the incoming
        sequence is *replaced* rather than trusted (two spaces would collide on
        the primary key and silently overwrite ``task.created``).
        """
        event.sequence = self.store.last_sequence(task.task_id) + 1
        self.store.append_event(event)

        artifact_payload = event.data.get("artifact") if isinstance(event.data, dict) else None
        if artifact_payload:
            artifact = self.artifacts.record(Artifact.model_validate(artifact_payload))
            if artifact.artifact_id not in task.artifact_ids:
                task.artifact_ids.append(artifact.artifact_id)

        if event.status is not None:
            self._apply_state(task, event.status)

        if isinstance(event.data, dict):
            if event.data.get("error"):
                task.error = event.data["error"]
            # Everything the engine reports as result data round-trips, except
            # the two keys that have their own columns/events.
            for key, value in event.data.items():
                if key in {"error", "artifact"}:
                    continue
                task.result[key] = value

        task.updated_at = utcnow()
        self.store.save_task(task)
        self.bus.publish(event)

    def _apply_state(self, task: Task, state: TaskState) -> bool:
        """Move *task* to *state* when the edge is legal; never regress a terminal state."""
        if state is task.state:
            return True
        if not can_transition(task.state, state):
            logger.warning(
                "task %s: ignoring illegal transition %s -> %s",
                task.task_id,
                task.state.value,
                state.value,
            )
            return False
        try:
            task.state = state
        except InvalidTransition:  # pragma: no cover - can_transition already checked
            return False
        return True

    # -- terminal helpers ------------------------------------------------
    async def _emit(
        self,
        task: Task,
        event_type: EventType,
        status: Optional[TaskState] = None,
        data: Optional[Dict[str, Any]] = None,
    ) -> TaskEvent:
        event = TaskEvent(
            task_id=task.task_id,
            engine_id=task.engine_id,
            event_type=event_type.value,
            status=status,
            sequence=self.store.last_sequence(task.task_id) + 1,
            data=data or {},
        )
        self.store.append_event(event)
        self.bus.publish(event)
        return event

    async def _transition(
        self, task: Task, state: TaskState, event_type: EventType, data: Optional[Dict[str, Any]] = None
    ) -> None:
        task.state = state
        task.updated_at = utcnow()
        self.store.save_task(task)
        await self._emit(task, event_type, state, data)

    async def _fail(self, task: Task, error: Dict[str, Any]) -> None:
        task.error = error
        await self._transition(task, TaskState.FAILED, EventType.TASK_FAILED, {"error": error})

    async def _interrupt(self, task: Task, reason: str) -> None:
        if is_terminal(task.state):
            return
        task.error = {"code": "interrupted", "message": reason}
        await self._transition(
            task, TaskState.INTERRUPTED, EventType.TASK_INTERRUPTED, {"error": task.error}
        )

    # -- control ---------------------------------------------------------
    async def control(self, task_id: str, request: ControlRequest) -> Task:
        task = self.store.get_task(task_id)
        if task is None:
            raise TaskNotFound(f"task {task_id} not found")
        if request.if_revision is not None and request.if_revision != task.revision:
            raise TaskNotControllable(
                f"task {task_id} moved to revision {task.revision}",
                detail={"expected": request.if_revision, "actual": task.revision},
            )

        action = request.action
        if action is TaskControlAction.RETRY:
            return await self._retry(task)

        info = self.registry.get(task.engine_id)
        client = self._new_client()
        try:
            await client.control(info, task_id, request)
        finally:
            await client.aclose()
            if client in self._clients:
                self._clients.remove(client)

        # The run loop may have persisted a terminal state (and its error)
        # while the control call was in flight.  Re-read so this bookkeeping
        # never writes a stale snapshot over it.
        task = self.store.get_task(task_id) or task

        if action is TaskControlAction.CANCEL:
            # The engine answers 404 once it has finished; cancel is still the
            # user's intent, so land it locally when nothing is running.
            if task_id not in self._runs and not is_terminal(task.state):
                await self._interrupt(task, "cancelled before the engine reported")
            await self._emit(
                task,
                EventType.TASK_CANCELLED,
                TaskState.CANCELLED,
                {"requested": True, "reason": request.payload.get("reason", "")},
            )
            if not is_terminal(task.state):
                task.state = TaskState.CANCELLED
                self.store.save_task(task)
        elif action is TaskControlAction.PAUSE:
            await self._emit(task, EventType.TASK_PROGRESS, task.state, {"paused": True})
        elif action is TaskControlAction.RESUME:
            await self._emit(task, EventType.TASK_PROGRESS, task.state, {"paused": False})
        elif action is TaskControlAction.APPROVE:
            task.state = TaskState.RUNNING if task.state is TaskState.WAITING_APPROVAL else task.state
            task.updated_at = utcnow()
            self.store.save_task(task)
            await self._emit(task, EventType.TASK_APPROVED, task.state, request.payload)
        elif action is TaskControlAction.REJECT and not is_terminal(task.state):
            # The engine reports the failure itself; this only covers an engine
            # that died between the approval request and the answer.
            task.error = {"code": "approval_denied", "message": "approval rejected"}
            await self._transition(
                task, TaskState.FAILED, EventType.TASK_REJECTED, {"error": task.error}
            )
        return task

    async def _retry(self, task: Task) -> Task:
        if task.state not in _RETRYABLE:
            raise TaskNotControllable(
                f"task {task.task_id} in state {task.state.value} cannot be retried",
                detail={"state": task.state.value},
            )
        task.error = None
        task.result = {}
        await self._transition(task, TaskState.QUEUED, EventType.TASK_QUEUED, {"retry": True})
        self._spawn(task.task_id)
        return task

    # -- recovery --------------------------------------------------------
    def recover(self) -> list[Task]:
        """Mark tasks that were mid-flight when the process died as ``INTERRUPTED``.

        Called once at startup: a ``RUNNING`` record with no engine behind it
        would otherwise hang every client that polls it.
        """
        recovered: list[Task] = []
        for task in self.store.unfinished_tasks():
            if task.state is TaskState.CREATED:
                continue
            task.error = {"code": "interrupted", "message": "gateway restarted"}
            task.state = TaskState.INTERRUPTED
            task.updated_at = utcnow()
            self.store.save_task(task)
            event = TaskEvent(
                task_id=task.task_id,
                engine_id=task.engine_id,
                event_type=EventType.TASK_INTERRUPTED.value,
                status=TaskState.INTERRUPTED,
                sequence=self.store.last_sequence(task.task_id) + 1,
                data={"error": task.error},
            )
            self.store.append_event(event)
            recovered.append(task)
        return recovered

    def running(self) -> list[str]:
        return [task_id for task_id, run in self._runs.items() if not run.done()]

    async def wait(self, task_id: str) -> None:
        """Await the background run for *task_id*.

        The Gateway itself never blocks on this (submission is fire-and-forget);
        it exists for shutdown and for tests, which must not poll with sleeps.
        """
        run = self._runs.get(task_id)
        if run is None:
            return
        await asyncio.gather(run, return_exceptions=True)
