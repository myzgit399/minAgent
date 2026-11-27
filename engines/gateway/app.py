"""Engine Gateway HTTP+SSE API (PAF §6.2, §8.3).

The Agent Layer talks to exactly this app: HTTP for registration, submission,
status, control, artifacts and results; SSE for live progress.  It never
imports an engine — every engine is reached over ``EngineClient`` — which is
what makes the Gateway replaceable and the engines independent (PAF §14-G).
"""

from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator, Dict, List, Optional, Sequence

from fastapi import APIRouter, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from engines.gateway.dispatcher import TaskDispatcher
from engines.gateway.registry import EngineRegistry
from engines.protocol.errors import (
    ArtifactNotFound,
    EngineError,
    EngineNotFound,
    TaskNotFound,
)
from engines.protocol.models import (
    ControlRequest,
    EngineContext,
    EngineInfo,
    EngineStatus,
    Task,
    TaskEvent,
    TaskRequest,
    TaskState,
)
from engines.protocol.schema import contract_document
from engines.protocol.states import is_terminal

logger = logging.getLogger(__name__)

_SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}

#: Idle keep-alive for the SSE stream (seconds).  Proxies and browsers drop a
#: silent stream well before this, and a comment frame keeps it warm.
_KEEPALIVE_SECONDS = 15.0


def format_sse(event: TaskEvent) -> str:
    payload = json.dumps(event.wire(), ensure_ascii=False)
    return f"id: {event.sequence}\nevent: {event.event_type}\ndata: {payload}\n\n"


def create_gateway_app(
    dispatcher: TaskDispatcher,
    *,
    registry: Optional[EngineRegistry] = None,
    recover_on_startup: bool = True,
    title: str = "PAF Engine Gateway",
    version: str = "0.1.0",
    extra_routers: Sequence[APIRouter] = (),
) -> FastAPI:
    """Build the Gateway ASGI app around *dispatcher*.

    ``extra_routers`` lets the composition root mount sibling layers (the
    Knowledge API) on the same app without the Gateway depending on them.
    """
    engines = registry or dispatcher.registry

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        if recover_on_startup:
            recovered = dispatcher.recover()
            if recovered:
                logger.info("recovered %d interrupted task(s) on startup", len(recovered))
        try:
            yield
        finally:
            await dispatcher.aclose()

    app = FastAPI(title=title, version=version, lifespan=lifespan)

    # -- infrastructure ---------------------------------------------------
    @app.exception_handler(EngineError)
    async def _engine_error(_request: Request, exc: EngineError) -> JSONResponse:
        return JSONResponse(status_code=_status_for(exc), content=exc.to_dict())

    @app.get("/health")
    async def health() -> dict:
        return {
            "status": "ok",
            "engines": len(engines),
            "running_tasks": len(dispatcher.running()),
        }

    @app.get("/v1/contract")
    async def contract() -> dict:
        return contract_document()

    # -- engine registry --------------------------------------------------
    @app.post("/v1/engines", response_model=EngineInfo)
    async def register_engine(info: EngineInfo) -> dict:
        stored = engines.register(info, endpoint=info.endpoint or None)
        return stored.public()

    @app.get("/v1/engines", response_model=List[EngineInfo])
    async def list_engines() -> list:
        return [info.public() for info in engines.list()]

    @app.post("/v1/engines/{engine_id}/heartbeat", response_model=EngineInfo)
    async def engine_heartbeat(engine_id: str, status: Optional[EngineStatus] = None) -> dict:
        return engines.heartbeat(engine_id, status=status).public()

    @app.delete("/v1/engines/{engine_id}")
    async def unregister_engine(engine_id: str) -> dict:
        if not engines.unregister(engine_id):
            raise EngineNotFound(f"engine {engine_id!r} is not registered")
        return {"ok": True, "engine_id": engine_id}

    # -- tasks ------------------------------------------------------------
    @app.post("/v1/tasks", response_model=Task, status_code=201)
    async def submit_task(request: TaskRequest) -> dict:
        task = await dispatcher.submit(request)
        return task.wire()

    @app.get("/v1/tasks", response_model=List[Task])
    async def list_tasks(
        engine_id: Optional[str] = None,
        state: Optional[TaskState] = None,
        limit: int = Query(default=100, ge=1, le=500),
    ) -> list:
        return [task.wire() for task in dispatcher.store.list_tasks(engine_id=engine_id, state=state, limit=limit)]

    @app.get("/v1/tasks/{task_id}", response_model=Task)
    async def task_status(task_id: str) -> dict:
        return _require_task(dispatcher, task_id).wire()

    @app.post("/v1/tasks/{task_id}/control", response_model=Task)
    async def task_control(task_id: str, body: ControlRequest) -> dict:
        task = await dispatcher.control(task_id, body)
        return task.wire()

    @app.get("/v1/tasks/{task_id}/result")
    async def task_result(task_id: str) -> dict:
        task = _require_task(dispatcher, task_id)
        return {
            "task_id": task.task_id,
            "state": task.state.value,
            "summary": task.result.get("summary", ""),
            "data": task.result,
            "error": task.error,
        }

    # -- artifacts --------------------------------------------------------
    @app.get("/v1/tasks/{task_id}/artifacts")
    async def list_artifacts(task_id: str) -> list:
        _require_task(dispatcher, task_id)
        return [artifact.wire() for artifact in dispatcher.artifacts.list_for_task(task_id)]

    @app.get("/v1/tasks/{task_id}/artifacts/{artifact_id}")
    async def get_artifact(task_id: str, artifact_id: str) -> dict:
        artifact = dispatcher.artifacts.get(artifact_id)
        if artifact is None or artifact.task_id != task_id:
            raise ArtifactNotFound(f"artifact {artifact_id} not found for task {task_id}")
        payload = artifact.wire()
        payload["body"] = dispatcher.artifacts.read_body(artifact)
        return payload

    # -- context ----------------------------------------------------------
    @app.post("/v1/context/resolve", response_model=EngineContext)
    async def resolve_context(context: EngineContext) -> dict:
        """Validate a context and echo it; knowledge hydration happens upstream.

        Present so a client can fail fast on an over-permissioned or
        malformed context before spending a task id.
        """
        return context.model_dump(mode="json")

    # -- event stream -----------------------------------------------------
    @app.get("/v1/tasks/{task_id}/events")
    async def task_events(
        task_id: str,
        request: Request,
        last_event_id: Optional[str] = Header(default=None, alias="Last-Event-ID"),
        since: Optional[int] = Query(default=None, ge=0),
    ) -> StreamingResponse:
        task = _require_task(dispatcher, task_id)
        cursor = _parse_cursor(last_event_id, since)

        # Subscribe before replaying so an event published during the replay is
        # not lost; duplicates are filtered by the sequence cursor below.
        queue = dispatcher.bus.subscribe(task_id)
        replay = dispatcher.store.events_after(task_id, cursor)
        finished = is_terminal(task.state) and not replay_has_more(dispatcher, task_id, replay)

        async def stream() -> AsyncIterator[str]:
            try:
                sent = cursor
                for event in replay:
                    sent = max(sent, event.sequence)
                    yield format_sse(event)
                if finished:
                    return
                while True:
                    if await request.is_disconnected():
                        return
                    try:
                        item = await asyncio.wait_for(queue.get(), timeout=_KEEPALIVE_SECONDS)
                    except asyncio.TimeoutError:
                        yield ": keep-alive\n\n"
                        continue
                    if item is None:
                        return
                    if item.sequence <= sent:
                        continue
                    sent = item.sequence
                    yield format_sse(item)
                    if item.status is not None and is_terminal(item.status):
                        return
            finally:
                dispatcher.bus.unsubscribe(task_id, queue)

        return StreamingResponse(stream(), media_type="text/event-stream", headers=_SSE_HEADERS)

    for router in extra_routers:
        app.include_router(router)

    app.state.dispatcher = dispatcher
    app.state.registry = engines
    return app


def _require_task(dispatcher: TaskDispatcher, task_id: str) -> Task:
    task = dispatcher.store.get_task(task_id)
    if task is None:
        raise TaskNotFound(f"task {task_id} not found")
    return task


def _parse_cursor(last_event_id: Optional[str], since: Optional[int]) -> int:
    """``Last-Event-ID`` wins over ``?since=``; both are best-effort integers."""
    for candidate in (last_event_id, since):
        if candidate is None:
            continue
        try:
            return max(0, int(str(candidate).strip()))
        except (TypeError, ValueError):
            continue
    return 0


def replay_has_more(dispatcher: TaskDispatcher, task_id: str, replay: List[TaskEvent]) -> bool:
    """Whether the durable log holds events past the replayed window."""
    return dispatcher.store.last_sequence(task_id) > (replay[-1].sequence if replay else 0)


def _status_for(exc: EngineError) -> int:
    """Map an error code onto an HTTP status (the wire contract for clients)."""
    code = exc.code.value
    return {
        "engine_not_found": 404,
        "task_not_found": 404,
        "artifact_not_found": 404,
        "invalid_request": 400,
        "invalid_transition": 409,
        "task_not_controllable": 409,
        "permission_denied": 403,
        "engine_unavailable": 503,
        "engine_timeout": 504,
    }.get(code, 400 if code != "engine_error" else 500)


__all__ = ["create_gateway_app", "format_sse"]
