"""Engine-side execution primitives: the emitter and the control handle.

An engine never touches HTTP.  It receives an :class:`Emitter` (how to report
progress) and a :class:`ControlHandle` (how to observe pause / resume / cancel
/ approval) and returns an :class:`~engines.protocol.models.EngineResult`.

Long-running engines must call ``await control.checkpoint()`` between every
unit of work: that is the *only* suspension point, so pause and cancel take
effect within one step instead of after the whole build finishes (PAF §6.3
"必须支持长任务").
"""

from __future__ import annotations

import asyncio
from typing import Any, Awaitable, Callable, Dict, Optional, Sequence

from engines.protocol.models import (
    Artifact,
    EventType,
    TaskEvent,
    TaskState,
    utcnow,
)


class TaskCancelled(Exception):
    """Raised by :meth:`ControlHandle.checkpoint` when the task was cancelled."""

    def __init__(self, reason: str = "") -> None:
        super().__init__(reason or "task cancelled")
        self.reason = reason or "task cancelled"


class TaskRejected(Exception):
    """Raised when a user rejects a pending approval."""

    def __init__(self, reason: str = "") -> None:
        super().__init__(reason or "approval rejected")
        self.reason = reason or "approval rejected"


class Emitter:
    """Sequence-and-dispatch task events for one run.

    ``sequence`` is per task and monotonic; the Gateway persists it as the
    resume cursor.  The emitter is deliberately synchronous-callable from
    either world via :meth:`emit` (async) — engines are async, so that is the
    only public form.
    """

    def __init__(
        self,
        task_id: str,
        engine_id: str,
        *,
        sink: Optional[Callable[[TaskEvent], Awaitable[None]]] = None,
    ) -> None:
        self.task_id = task_id
        self.engine_id = engine_id
        self._sequence = 0
        self._sink = sink
        self.events: list[TaskEvent] = []

    async def emit(
        self,
        event_type: str | EventType,
        *,
        status: Optional[TaskState] = None,
        data: Optional[Dict[str, Any]] = None,
    ) -> TaskEvent:
        self._sequence += 1
        event = TaskEvent(
            task_id=self.task_id,
            engine_id=self.engine_id,
            event_type=str(getattr(event_type, "value", event_type)),
            status=status,
            sequence=self._sequence,
            timestamp=utcnow(),
            data=data or {},
        )
        self.events.append(event)
        if self._sink is not None:
            await self._sink(event)
        return event

    async def progress(self, message: str, **data: Any) -> TaskEvent:
        return await self.emit(
            EventType.TASK_PROGRESS, status=TaskState.RUNNING, data={"message": message, **data}
        )

    async def artifact(self, artifact: Artifact) -> TaskEvent:
        return await self.emit(
            EventType.ARTIFACT_CREATED,
            data={"artifact": artifact.wire()},
        )


class ControlHandle:
    """Pause / resume / cancel / approval / input channel for one task.

    ``pause`` clears the resume event, ``cancel`` sets both so a task parked in
    ``checkpoint()`` wakes immediately and unwinds.
    """

    def __init__(self) -> None:
        self._running = asyncio.Event()
        self._running.set()
        self._cancelled = asyncio.Event()
        self._answers: "asyncio.Queue[Dict[str, Any]]" = asyncio.Queue()
        self.cancel_reason = ""

    # -- state -----------------------------------------------------------
    @property
    def cancelled(self) -> bool:
        return self._cancelled.is_set()

    @property
    def paused(self) -> bool:
        return not self._running.is_set()

    # -- verbs -----------------------------------------------------------
    def pause(self) -> None:
        self._running.clear()

    def resume(self) -> None:
        self._running.set()

    def cancel(self, reason: str = "") -> None:
        self.cancel_reason = reason
        self._cancelled.set()
        # Wake anything parked in checkpoint() so it can unwind.
        self._running.set()

    def answer(self, payload: Dict[str, Any]) -> None:
        """Deliver an approval/input answer to a waiting engine."""
        self._answers.put_nowait(payload)

    # -- suspension points ----------------------------------------------
    async def checkpoint(self) -> None:
        """Suspend while paused; raise :class:`TaskCancelled` once cancelled."""
        if self._cancelled.is_set():
            raise TaskCancelled(self.cancel_reason)
        await self._running.wait()
        if self._cancelled.is_set():
            raise TaskCancelled(self.cancel_reason)

    async def request_approval(
        self,
        emit: Emitter,
        *,
        prompt: str,
        details: Optional[Dict[str, Any]] = None,
        timeout: Optional[float] = None,
    ) -> None:
        """Park in ``WAITING_APPROVAL`` until approved; raise on reject/timeout."""
        await emit.emit(
            EventType.TASK_APPROVAL_REQUIRED,
            status=TaskState.WAITING_APPROVAL,
            data={"prompt": prompt, **(details or {})},
        )
        answer = await self._wait_answer(timeout)
        action = str(answer.get("action") or "").lower()
        if action in {"reject", "rejected", "deny", "denied"}:
            raise TaskRejected(str(answer.get("reason") or ""))
        if action not in {"approve", "approved", "accept", "accepted"}:
            raise TaskRejected(f"unexpected approval action: {action!r}")
        await emit.emit(EventType.TASK_APPROVED, status=TaskState.RUNNING, data=answer)

    async def request_input(
        self,
        emit: Emitter,
        *,
        prompt: str,
        timeout: Optional[float] = None,
    ) -> Dict[str, Any]:
        """Park in ``WAITING_INPUT`` until the client supplies an answer."""
        await emit.emit(
            EventType.TASK_WAITING_INPUT,
            status=TaskState.WAITING_INPUT,
            data={"prompt": prompt},
        )
        return await self._wait_answer(timeout)

    async def _wait_answer(self, timeout: Optional[float]) -> Dict[str, Any]:
        if timeout is None:
            return await self._answers.get()
        return await asyncio.wait_for(self._answers.get(), timeout=timeout)


def cancelled_result(reason: str, *, state: TaskState = TaskState.CANCELLED) -> Dict[str, Any]:
    """Standard ``error`` payload for a cancelled/interrupted run."""
    return {"code": state.value.lower(), "message": reason}


def summarise_artifacts(artifacts: Sequence[Artifact]) -> list[dict]:
    return [artifact.wire() for artifact in artifacts]
