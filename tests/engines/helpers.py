"""Shared helpers for the PAF engine suite.

The Gateway and the engines are separate processes in production, so the tests
run them as such: a real ``uvicorn`` server on an ephemeral loopback port for
the engine, and the real ``EngineClient`` over TCP for the Gateway.

``httpx.ASGITransport`` is deliberately *not* used for streaming paths — it
buffers the whole response body, which would make a paused or approval-waiting
engine look like an engine that never reports anything, and hide real
streaming bugs.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
from typing import AsyncIterator

import httpx
import uvicorn

from engines.gateway import EngineClient, TaskDispatcher, create_gateway_app


@contextlib.asynccontextmanager
async def engine_server(app, *, timeout: float = 10.0) -> AsyncIterator[str]:
    """Serve *app* on a loopback port; yields its base URL."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 0))
    sock.listen(128)
    port = sock.getsockname()[1]

    config = uvicorn.Config(app, log_level="warning", access_log=False, lifespan="off")
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve(sockets=[sock]), name="engine-server")

    async def _started() -> None:
        while not server.started:
            if task.done():
                task.result()  # surface the startup failure
            await asyncio.sleep(0.01)

    try:
        await asyncio.wait_for(_started(), timeout=timeout)
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        with contextlib.suppress(asyncio.CancelledError, TimeoutError):
            await asyncio.wait_for(task, timeout=timeout)


def build_gateway(store, bus, artifacts, registry, *, recover: bool = False):
    """Wire a Gateway whose engine client speaks real HTTP."""

    def factory() -> EngineClient:
        return EngineClient(trust_env=False)

    dispatcher = TaskDispatcher(store, bus, artifacts, registry, client_factory=factory)
    app = create_gateway_app(dispatcher, registry=registry, recover_on_startup=recover)
    return app, dispatcher


def gateway_client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://gateway.test", timeout=30.0
    )


def engine_info(engine, endpoint: str) -> dict:
    """Engine registration body pointing at the live server."""
    info = engine.info.model_dump(mode="json")
    info["endpoint"] = endpoint
    return info


def task_body(engine_id: str, *, task_id: str = "", objective: str = "do the thing", **extra) -> dict:
    body = {
        "engine_id": engine_id,
        "objective": objective,
        "project": {"path": "/tmp/project", "name": "project"},
        "task_id": task_id,
    }
    body.update(extra)
    return body


__all__ = [
    "build_gateway",
    "engine_info",
    "engine_server",
    "gateway_client",
    "task_body",
]
