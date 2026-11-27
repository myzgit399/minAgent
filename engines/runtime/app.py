"""Engine-side ASGI app: serve any :class:`Engine` over the PAF contract.

One app per engine process.  The Gateway talks to it with plain HTTP+SSE, so
an engine can be started, stopped, replaced or written in another language
without the Gateway knowing anything about its internals (PAF §14-G).

Routes (see :data:`engines.protocol.schema.API_CONTRACT`):

    GET  /v1/engine                  engine identity + capabilities
    GET  /v1/health                  liveness probe
    POST /v1/tasks                   run a task, streaming events as SSE
    POST /v1/tasks/{task_id}/control pause/resume/cancel/approve/answer
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, AsyncIterator, Dict, Optional, Protocol, runtime_checkable

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse

from engines.protocol.models import (
    ControlRequest,
    EngineContext,
    EngineInfo,
    EngineResult,
    EventType,
    TaskControlAction,
    TaskEvent,
    TaskState,
)
from engines.runtime.control import (
    ControlHandle,
    Emitter,
    TaskCancelled,
    TaskRejected,
)

logger = logging.getLogger(__name__)

_SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}

_TERMINAL_EVENT: Dict[TaskState, EventType] = {
    TaskState.COMPLETED: EventType.TASK_COMPLETED,
    TaskState.FAILED: EventType.TASK_FAILED,
    TaskState.CANCELLED: EventType.TASK_CANCELLED,
    TaskState.INTERRUPTED: EventType.TASK_INTERRUPTED,
}


@runtime_checkable
class Engine(Protocol):
    """What an engine must implement.  Nothing else is required."""

    info: EngineInfo

    async def run(
        self, context: EngineContext, emit: Emitter, control: ControlHandle
    ) -> EngineResult:
        """Execute one task, reporting through *emit* and honouring *control*."""


def format_sse(event: TaskEvent) -> str:
    """Serialize one event as an SSE frame (``id`` carries the resume cursor)."""
    payload = json.dumps(event.wire(), ensure_ascii=False)
    return f"id: {event.sequence}\nevent: {event.event_type}\ndata: {payload}\n\n"


def create_engine_app(engine: Engine, *, title: Optional[str] = None) -> FastAPI:
    """Build the ASGI app for *engine*."""
    info = engine.info
    app = FastAPI(title=title or info.name, version=info.version)
    handles: Dict[str, ControlHandle] = {}
    running: Dict[str, asyncio.Task] = {}

    @app.get("/v1/engine")
    async def engine_info() -> dict:
        return info.model_dump(mode="json")

    @app.get("/health")
    @app.get("/v1/health")
    async def health() -> dict:
        return {"status": "ok", "engine_id": info.engine_id, "version": info.version}

    @app.post("/v1/tasks")
    async def run_task(context: EngineContext, request: Request) -> StreamingResponse:
        task_id = context.task_id
        if task_id in running and not running[task_id].done():
            raise HTTPException(status_code=409, detail=f"task {task_id} already running")

        queue: "asyncio.Queue[Optional[TaskEvent]]" = asyncio.Queue()
        control = ControlHandle()
        emitter = Emitter(task_id, info.engine_id, sink=queue.put)
        handles[task_id] = control

        async def runner() -> None:
            try:
                await emitter.emit(
                    EventType.TASK_STARTED, status=TaskState.RUNNING, data={"objective": context.objective}
                )
                result = await engine.run(context, emitter, control)
                await emitter.emit(
                    _TERMINAL_EVENT.get(result.state, EventType.TASK_COMPLETED),
                    status=result.state,
                    data={
                        "summary": result.summary,
                        **result.data,
                        **({"error": result.error} if result.error else {}),
                    },
                )
            except TaskCancelled as exc:
                await emitter.emit(
                    EventType.TASK_CANCELLED,
                    status=TaskState.CANCELLED,
                    data={"error": {"code": "cancelled", "message": exc.reason}},
                )
            except TaskRejected as exc:
                await emitter.emit(
                    EventType.TASK_REJECTED,
                    status=TaskState.FAILED,
                    data={"error": {"code": "approval_denied", "message": exc.reason}},
                )
            except asyncio.CancelledError:
                await emitter.emit(
                    EventType.TASK_INTERRUPTED,
                    status=TaskState.INTERRUPTED,
                    data={"error": {"code": "interrupted", "message": "engine run cancelled"}},
                )
                raise
            except Exception as exc:  # noqa: BLE001 - the engine must never take the process down
                logger.exception("engine %s failed on task %s", info.engine_id, task_id)
                await emitter.emit(
                    EventType.TASK_FAILED,
                    status=TaskState.FAILED,
                    data={
                        "error": {
                            "code": "engine_error",
                            "message": f"{type(exc).__name__}: {exc}",
                        }
                    },
                )
            finally:
                handles.pop(task_id, None)
                await queue.put(None)

        async def stream() -> AsyncIterator[str]:
            task = asyncio.create_task(runner())
            running[task_id] = task
            try:
                while True:
                    item = await queue.get()
                    if item is None:
                        break
                    yield format_sse(item)
            finally:
                # A disconnected client must not leave the run going forever.
                if not task.done():
                    control.cancel("client disconnected")
                    task.cancel()
                running.pop(task_id, None)

        return StreamingResponse(stream(), media_type="text/event-stream", headers=_SSE_HEADERS)

    @app.post("/v1/tasks/{task_id}/control")
    async def control_task(task_id: str, body: ControlRequest) -> dict:
        control = handles.get(task_id)
        if control is None:
            raise HTTPException(status_code=404, detail=f"task {task_id} is not running here")

        action = body.action
        if action is TaskControlAction.PAUSE:
            control.pause()
        elif action is TaskControlAction.RESUME:
            control.resume()
        elif action is TaskControlAction.CANCEL:
            control.cancel(str(body.payload.get("reason") or ""))
        elif action in {
            TaskControlAction.APPROVE,
            TaskControlAction.REJECT,
            TaskControlAction.PROVIDE_INPUT,
        }:
            control.answer({"action": action.value, **body.payload})
        else:  # pragma: no cover - enum exhaustive today
            raise HTTPException(status_code=400, detail=f"unsupported action {action}")
        return {"ok": True, "task_id": task_id, "action": action.value}

    @app.exception_handler(Exception)
    async def _unhandled(_request: Request, exc: Exception) -> JSONResponse:  # pragma: no cover
        logger.exception("unhandled engine error")
        return JSONResponse(
            status_code=500, content={"code": "engine_error", "message": f"{type(exc).__name__}: {exc}"}
        )

    app.state.engine = engine
    app.state.handles = handles
    return app


__all__ = ["Engine", "create_engine_app", "format_sse"]
