"""Warm start for the Coding Engine process.

The Coding Engine is a separate process (PAF §14-G).  Starting it lazily on the
first tool call works, but pays a cold start inside the turn.  This module
starts it as soon as the turn is routed to the engine — the *routing* decision
lives in :mod:`routing.dispatch`, never here (an engine that decides whether it
should run can also decide it is never at fault).

Properties that matter:

* **Never blocks the turn** — the work happens on a daemon thread, so a slow
  spawn cannot delay the model call.
* **Single-flight** — a burst of messages produces one spawn, not one per turn.
* **Cooldown / backoff** — a successful start is not retried for
  ``cooldown`` seconds; a failed one waits ``backoff``.
* **Fail-soft** — every failure is logged and reported, never raised into the
  conversation.
* **Opt-out** — ``engines.autostart: false`` in ``config.yaml`` or
  ``HERMES_CODE_ENGINE_AUTOSTART=0`` disables it entirely.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Optional



logger = logging.getLogger(__name__)

ENV_GATE = "HERMES_CODE_ENGINE_AUTOSTART"

#: A successful start is not repeated for this long (seconds).
DEFAULT_COOLDOWN = 600.0
#: A failed start is not retried for this long (seconds).
DEFAULT_BACKOFF = 60.0


def autostart_enabled() -> bool:
    """Config gate (``engines.autostart``) with an env override."""
    override = os.environ.get(ENV_GATE, "").strip().lower()
    if override in {"0", "false", "no", "off"}:
        return False
    if override in {"1", "true", "yes", "on"}:
        return True
    try:
        from hermes_cli.config import load_config_readonly

        config = load_config_readonly() or {}
    except Exception:  # noqa: BLE001 - a broken config keeps the default behaviour
        return True
    if not isinstance(config, dict):
        return True
    section = config.get("engines")
    if not isinstance(section, dict):
        return True
    return bool(section.get("autostart", True))


@dataclass
class AutostartState:
    """What the last attempt did.  Mutable, guarded by the owner's lock."""

    last_reason: str = ""
    last_started_at: float = 0.0
    last_error: str = ""
    attempts: int = 0
    running: bool = False
    endpoints: Dict[str, str] = field(default_factory=dict)


class CodeEngineAutostart:
    """Warm-start driver.  One instance per process (see :data:`autostart`)."""

    def __init__(
        self,
        *,
        cooldown: float = DEFAULT_COOLDOWN,
        backoff: float = DEFAULT_BACKOFF,
        client_factory: Optional[Callable[[], Any]] = None,
        enabled: Optional[Callable[[], bool]] = None,
    ) -> None:
        self.cooldown = cooldown
        self.backoff = backoff
        self._client_factory = client_factory
        self._enabled = enabled or autostart_enabled
        # Re-entrant: ``maybe_start`` holds this while deciding, and the
        # bookkeeping helpers take it again.
        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None
        self._state = AutostartState()

    # -- introspection ---------------------------------------------------
    def snapshot(self) -> dict:
        with self._lock:
            return {
                "running": self._state.running,
                "attempts": self._state.attempts,
                "reason": self._state.last_reason,
                "error": self._state.last_error,
                "endpoints": dict(self._state.endpoints),
            }

    def reset(self) -> None:
        """Forget cooldown/backoff state (tests, or an operator forcing a retry)."""
        with self._lock:
            self._state = AutostartState()

    # -- decision --------------------------------------------------------
    def _in_cooldown(self, now: float) -> bool:
        if not self._state.last_started_at:
            return False
        window = self.cooldown if not self._state.last_error else self.backoff
        return (now - self._state.last_started_at) < window

    def maybe_start(self, *, block: bool = False) -> dict:
        """Start the engine now.

        The *decision* belongs to minAgent (:mod:`routing.dispatch`); this driver
        only knows how to start a process, honour the cooldown, and report.  A
        caller that reaches this method has already routed the turn to the Code
        Engine.

        Returns a small status dict — never raises, never blocks unless
        ``block=True`` (tests use that to await the outcome deterministically).
        """
        if not self._enabled():
            return self._record(False, "disabled")

        with self._lock:
            if self._state.running:
                return self._record(False, "already-starting")
            if self._in_cooldown(time.time()):
                return self._record(False, "cooldown")
            self._state.running = True
            self._state.attempts += 1
            self._state.last_reason = "starting"

        if block:
            self._run()
            return self._record(True, self._state.last_reason)

        self._thread = threading.Thread(
            target=self._run, name="coding-engine-autostart", daemon=True
        )
        self._thread.start()
        return self._record(True, "starting")

    # -- execution -------------------------------------------------------
    def _run(self) -> None:
        try:
            import asyncio

            factory = self._client_factory or _default_client_factory
            client = factory()

            async def _ensure() -> dict:
                try:
                    return await client.ensure_running()
                finally:
                    close = getattr(client, "aclose", None)
                    if close is not None:
                        await close()

            status = asyncio.run(_ensure())
            with self._lock:
                self._state.last_error = ""
                self._state.last_started_at = time.time()
                self._state.last_reason = "started"
                self._state.endpoints = dict(status or {})
            logger.info("Coding Engine warm-started for software engineering work: %s", status)
        except Exception as exc:  # noqa: BLE001 - warm start must never break a turn
            with self._lock:
                self._state.last_error = f"{type(exc).__name__}: {exc}"
                self._state.last_started_at = time.time()
                self._state.last_reason = "failed"
            logger.warning("Coding Engine warm start failed: %s", exc)
        finally:
            with self._lock:
                self._state.running = False

    # -- bookkeeping -----------------------------------------------------
    def _record(self, started: bool, reason: str) -> dict:
        with self._lock:
            if reason not in {"starting", "started", "failed"}:
                self._state.last_reason = reason
            return {
                "started": started,
                "reason": reason,
                "error": self._state.last_error,
                "endpoints": dict(self._state.endpoints),
            }


def _default_client_factory():
    from engines.client import EngineClient

    return EngineClient()


#: Process-wide driver.  The turn loop calls :func:`maybe_start`.
autostart = CodeEngineAutostart()


def maybe_start(*, block: bool = False) -> dict:
    """Start the Coding Engine (routing already decided it should run)."""
    return autostart.maybe_start(block=block)


def status() -> dict:
    """Last autostart outcome — exposed for diagnostics and tests."""
    return autostart.snapshot()


__all__ = [
    "AutostartState",
    "CodeEngineAutostart",
    "DEFAULT_BACKOFF",
    "DEFAULT_COOLDOWN",
    "ENV_GATE",
    "autostart",
    "autostart_enabled",
    "maybe_start",
    "status",
]
