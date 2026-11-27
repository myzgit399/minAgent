"""Agent-side client for the PAF Engine Gateway.

The Coding Engine runs as its own process (PAF §14-G), so the agent needs a
small client that can:

1. **Start it if it is not running** — health-check, then spawn
   ``python -m engines.cli gateway`` / ``... engine coding`` detached with the
   same ``HERMES_HOME``, and wait for ``/health``.  A second call attaches to
   the running instance instead of spawning a duplicate.
2. **Submit a task and follow it** — POST, then poll status (bounded), so a
   long build never blocks the caller's event loop.
3. **Fetch the result and artifacts** — the plan, the diff, the test report.

Everything returns plain dicts so a tool handler can JSON-serialise it without
knowing the wire models.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

import httpx

logger = logging.getLogger(__name__)

DEFAULT_HOST = "127.0.0.1"
DEFAULT_GATEWAY_PORT = 8765
DEFAULT_CODING_PORT = 8766

#: How long a cold start may take before we give up (seconds).
STARTUP_TIMEOUT = 45.0
#: Health poll interval during startup (seconds).
STARTUP_POLL = 0.25
#: Per-request timeout for control-plane calls (seconds).
REQUEST_TIMEOUT = 30.0


class EngineClientError(RuntimeError):
    """Any failure the tool layer should report verbatim."""


def _hermes_home() -> Path:
    from hermes_constants import get_hermes_home

    return Path(get_hermes_home())


def _repo_root() -> Path:
    """Repo root (the directory holding the ``engines`` package)."""
    return Path(__file__).resolve().parent.parent


def _config_ports() -> tuple[int, int]:
    """``engines.gateway.port`` / ``engines.CodingEngine.port`` from config.yaml, with defaults."""
    try:
        from hermes_cli.config import load_config_readonly

        config = load_config_readonly() or {}
    except Exception:  # noqa: BLE001 - a missing config is the default
        return DEFAULT_GATEWAY_PORT, DEFAULT_CODING_PORT

    section = config.get("engines") if isinstance(config, dict) else None
    if not isinstance(section, dict):
        return DEFAULT_GATEWAY_PORT, DEFAULT_CODING_PORT

    def port(*path: str, default: int) -> int:
        node: Any = section
        for key in path:
            if not isinstance(node, dict):
                return default
            node = node.get(key)
        try:
            value = int(node)
        except (TypeError, ValueError):
            return default
        return value if 0 < value < 65536 else default

    return port("gateway", "port", default=DEFAULT_GATEWAY_PORT), port(
        "coding", "port", default=DEFAULT_CODING_PORT
    )


def _python() -> str:
    """The interpreter to spawn the engine with — the running one, never a PATH guess."""
    return sys.executable or shutil.which("python") or "python"


class EngineClient:
    """HTTP client for one Gateway + its Coding Engine."""

    def __init__(
        self,
        *,
        host: str = DEFAULT_HOST,
        gateway_port: Optional[int] = None,
        coding_port: Optional[int] = None,
        autostart: bool = True,
        timeout: float = REQUEST_TIMEOUT,
    ) -> None:
        default_gateway, default_coding = _config_ports()
        self.host = host
        self.gateway_port = gateway_port or default_gateway
        self.coding_port = coding_port or default_coding
        self.autostart = autostart
        self._timeout = timeout
        self._client: Optional[httpx.AsyncClient] = None

    # -- urls ------------------------------------------------------------
    @property
    def gateway_url(self) -> str:
        return f"http://{self.host}:{self.gateway_port}"

    @property
    def coding_url(self) -> str:
        return f"http://{self.host}:{self.coding_port}"

    def _http(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout, trust_env=False)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> "EngineClient":
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.aclose()

    # -- lifecycle -------------------------------------------------------
    async def _healthy(self, url: str) -> bool:
        try:
            response = await self._http().get(f"{url}/health", timeout=2.0)
        except httpx.HTTPError:
            return False
        return response.status_code == 200

    def _spawn(self, args: Sequence[str], log_name: str) -> None:
        """Start an engine process detached, logging to ``<home>/logs``."""
        log_dir = _hermes_home() / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / log_name
        env = {**os.environ, "HERMES_HOME": str(_hermes_home())}
        # The engine imports the repo's packages; make that explicit rather than
        # relying on cwd being inherited correctly by the child.
        env["PYTHONPATH"] = os.pathsep.join(
            [item for item in (str(_repo_root()), env.get("PYTHONPATH", "")) if item]
        )

        with log_path.open("ab") as log:
            subprocess.Popen(  # noqa: S603 - fixed argv, no shell
                [_python(), "-m", "engines.cli", *args],
                cwd=str(_repo_root()),
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=env,
                start_new_session=True,
            )

    async def _wait_healthy(self, url: str, *, timeout: float = STARTUP_TIMEOUT) -> None:
        import asyncio

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if await self._healthy(url):
                return
            await asyncio.sleep(STARTUP_POLL)
        raise EngineClientError(
            f"engine did not become healthy at {url} within {timeout:.0f}s "
            f"(see {_hermes_home() / 'logs'})"
        )

    async def ensure_running(self) -> Dict[str, Any]:
        """Start what is missing and register the Coding Engine.  Idempotent."""
        started: List[str] = []

        if not await self._healthy(self.gateway_url):
            self._spawn(["gateway", "--port", str(self.gateway_port)], "paf-gateway.log")
            started.append("gateway")
            await self._wait_healthy(self.gateway_url)

        if not await self._healthy(self.coding_url):
            self._spawn(
                ["engine", "coding", "--port", str(self.coding_port)], "paf-coding-engine.log"
            )
            started.append("coding")
            await self._wait_healthy(self.coding_url)

        # Registration is cheap and idempotent; do it on every ensure so a
        # restarted gateway still knows about an already-running engine.
        info = (await self._http().get(f"{self.coding_url}/v1/engine")).json()
        info = {**info, "endpoint": self.coding_url}
        await self._http().post(f"{self.gateway_url}/v1/engines", json=info)

        return {"started": started, "gateway": self.gateway_url, "engine": self.coding_url}

    # -- tasks -----------------------------------------------------------
    async def submit(self, request: Dict[str, Any]) -> Dict[str, Any]:
        """``POST /v1/tasks``; returns the created task."""
        response = await self._http().post(f"{self.gateway_url}/v1/tasks", json=request)
        if response.status_code >= 400:
            raise EngineClientError(_error_text(response))
        return response.json()

    async def status(self, task_id: str) -> Dict[str, Any]:
        response = await self._http().get(f"{self.gateway_url}/v1/tasks/{task_id}")
        if response.status_code >= 400:
            raise EngineClientError(_error_text(response))
        return response.json()

    async def wait(
        self,
        task_id: str,
        *,
        timeout: float = 900.0,
        poll: float = 0.5,
    ) -> Dict[str, Any]:
        """Poll until the task reaches a terminal state (or *timeout*)."""
        import asyncio

        terminal = {"COMPLETED", "FAILED", "CANCELLED", "INTERRUPTED"}
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            task = await self.status(task_id)
            if str(task.get("state")) in terminal:
                return task
            await asyncio.sleep(poll)
        raise EngineClientError(f"task {task_id} did not finish within {timeout:.0f}s")

    async def artifacts(self, task_id: str) -> List[Dict[str, Any]]:
        response = await self._http().get(f"{self.gateway_url}/v1/tasks/{task_id}/artifacts")
        if response.status_code >= 400:
            raise EngineClientError(_error_text(response))
        return response.json()

    async def artifact_body(self, task_id: str, artifact_id: str) -> Dict[str, Any]:
        response = await self._http().get(
            f"{self.gateway_url}/v1/tasks/{task_id}/artifacts/{artifact_id}"
        )
        if response.status_code >= 400:
            raise EngineClientError(_error_text(response))
        return response.json()

    async def control(self, task_id: str, action: str, **payload: Any) -> Dict[str, Any]:
        response = await self._http().post(
            f"{self.gateway_url}/v1/tasks/{task_id}/control",
            json={"action": action, "payload": payload},
        )
        if response.status_code >= 400:
            raise EngineClientError(_error_text(response))
        return response.json()

    # -- high level ------------------------------------------------------
    async def run_task(
        self,
        *,
        objective: str,
        project_path: str,
        permissions: str = "read_only",
        task_id: str = "",
        options: Optional[Dict[str, Any]] = None,
        timeout: float = 900.0,
        include_artifacts: bool = True,
    ) -> Dict[str, Any]:
        """Ensure → submit → wait → collect.  The one call a tool needs."""
        await self.ensure_running()

        request: Dict[str, Any] = {
            "engine_id": "coding",
            "objective": objective,
            "project": {"path": project_path, "name": Path(project_path).name},
            "permissions": permissions,
            "options": options or {},
        }
        if task_id:
            request["task_id"] = task_id

        task = await self.submit(request)
        finished = await self.wait(str(task["task_id"]), timeout=timeout)

        result: Dict[str, Any] = {
            "task_id": finished.get("task_id"),
            "state": finished.get("state"),
            "summary": (finished.get("result") or {}).get("summary", ""),
            "error": finished.get("error"),
            "result": finished.get("result") or {},
        }

        if include_artifacts:
            collected = []
            for artifact in await self.artifacts(str(finished.get("task_id"))):
                body = await self.artifact_body(str(finished.get("task_id")), artifact["artifact_id"])
                collected.append(
                    {
                        "kind": artifact["kind"],
                        "title": artifact.get("title", ""),
                        "media_type": artifact.get("media_type", ""),
                        "size": artifact.get("size", 0),
                        "metadata": artifact.get("metadata") or {},
                        "body": body.get("body", ""),
                    }
                )
            result["artifacts"] = collected

        return result


def _error_text(response: httpx.Response) -> str:
    """``{code, message}`` from the wire, or the raw body."""
    try:
        payload = response.json()
    except ValueError:
        return f"HTTP {response.status_code}: {response.text[:400]}"
    if isinstance(payload, dict):
        code = payload.get("code") or payload.get("detail") or ""
        message = payload.get("message") or ""
        return f"HTTP {response.status_code} {code}: {message}".strip()
    return f"HTTP {response.status_code}: {json.dumps(payload)[:400]}"


__all__ = [
    "DEFAULT_CODING_PORT",
    "DEFAULT_GATEWAY_PORT",
    "EngineClient",
    "EngineClientError",
    "STARTUP_TIMEOUT",
]
