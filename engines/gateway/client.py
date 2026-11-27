"""HTTP+SSE client the Gateway uses to talk to one engine.

The transport is injectable so tests drive a real engine through
``httpx.ASGITransport`` — no ports, no sleeps, and the *same* code path that
production uses (a fake client would test the fake).
"""

from __future__ import annotations

import json
import logging
from typing import Any, AsyncIterator, Dict, Optional

import httpx

from engines.protocol.errors import EngineError, EngineUnavailable
from engines.protocol.models import (
    ControlRequest,
    EngineContext,
    EngineInfo,
    TaskEvent,
    TaskState,
)

logger = logging.getLogger(__name__)


class EngineClient:
    """One connection pool per Gateway process; engine URLs are per-call."""

    def __init__(
        self,
        *,
        timeout: float = 30.0,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        trust_env: bool = False,
    ) -> None:
        self._timeout = timeout
        self._transport = transport
        self._trust_env = trust_env
        self._client: Optional[httpx.AsyncClient] = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(
                transport=self._transport,
                timeout=httpx.Timeout(self._timeout),
                trust_env=self._trust_env,
            )
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> "EngineClient":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    # -- calls -----------------------------------------------------------
    async def describe(self, info: EngineInfo) -> Dict[str, Any]:
        """``GET /v1/engine`` — confirm the engine is really the one registered."""
        try:
            response = await self._http().get(_url(info, "/v1/engine"))
            response.raise_for_status()
        except httpx.HTTPError as exc:
            raise EngineUnavailable(
                f"engine {info.engine_id!r} unreachable: {exc}", detail={"endpoint": info.endpoint}
            ) from exc
        return response.json()

    async def control(self, info: EngineInfo, task_id: str, request: ControlRequest) -> Dict[str, Any]:
        """Forward a control verb to the engine that owns *task_id*."""
        try:
            response = await self._http().post(
                _url(info, f"/v1/tasks/{task_id}/control"), json=request.model_dump(mode="json")
            )
        except httpx.HTTPError as exc:
            raise EngineUnavailable(
                f"engine {info.engine_id!r} unreachable: {exc}", detail={"task_id": task_id}
            ) from exc

        if response.status_code == 404:
            # Not running there (finished or never started) — the Gateway's own
            # record is authoritative, so this is not an error for control.
            return {"ok": False, "reason": "not_running", "task_id": task_id}
        if response.status_code >= 400:
            raise EngineError(
                f"engine {info.engine_id!r} rejected {request.action.value}: {response.text}",
                detail={"status_code": response.status_code},
            )
        return response.json()

    async def stream_task(
        self, info: EngineInfo, context: EngineContext
    ) -> AsyncIterator[TaskEvent]:
        """``POST /v1/tasks`` and yield each event as it arrives."""
        try:
            async with self._http().stream(
                "POST", _url(info, "/v1/tasks"), json=context.model_dump(mode="json")
            ) as response:
                if response.status_code >= 400:
                    body = (await response.aread()).decode("utf-8", "replace")
                    raise EngineError(
                        f"engine {info.engine_id!r} refused task {context.task_id}: "
                        f"{response.status_code} {body}",
                        detail={"status_code": response.status_code},
                    )
                async for event in _iter_sse(response):
                    yield event
        except httpx.HTTPError as exc:
            raise EngineUnavailable(
                f"engine {info.engine_id!r} stream failed: {exc}",
                detail={"task_id": context.task_id},
            ) from exc


def _url(info: EngineInfo, path: str) -> str:
    base = (info.endpoint or "").rstrip("/")
    if not base:
        raise EngineUnavailable(f"engine {info.engine_id!r} has no endpoint")
    return f"{base}{path}"


async def _iter_sse(response: httpx.Response) -> AsyncIterator[TaskEvent]:
    """Decode ``text/event-stream`` frames into :class:`TaskEvent`."""
    data_lines: list[str] = []
    async for raw in response.aiter_lines():
        line = raw.rstrip("\r")
        if not line:
            if data_lines:
                event = _decode("".join(data_lines))
                data_lines = []
                if event is not None:
                    yield event
            continue
        if line.startswith(":"):
            continue  # comment / keep-alive
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
        # `id:`/`event:` are redundant with the payload; the body is the truth.
    if data_lines:
        event = _decode("".join(data_lines))
        if event is not None:
            yield event


def _decode(payload: str) -> Optional[TaskEvent]:
    try:
        raw = json.loads(payload)
    except ValueError:
        logger.warning("engine sent a non-JSON SSE frame: %r", payload[:200])
        return None
    try:
        return TaskEvent.model_validate(raw)
    except Exception as exc:  # noqa: BLE001 - a malformed frame must not kill the task
        logger.warning("engine sent an invalid event (%s): %r", exc, payload[:200])
        return None


__all__ = ["EngineClient", "TaskState"]
