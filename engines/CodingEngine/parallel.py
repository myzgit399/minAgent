"""Bounded parallel execution for independent steps (port of Grok Build's subagent fan-out).

A large refactor has independent work: ``lint`` and ``test`` do not wait for each
other, and two unrelated modules can be analysed at once.  Grok Build spawns a
subagent per independent step; minAgent has ``delegate_task`` for that, but the
engine has no way to fan out in-process — every step was strictly sequential.

This module is the in-process fan-out:

* **Bounded.**  ``max_concurrency`` caps how many run at once, so a 40-command
  test plan does not fork 40 processes.
* **Isolated.**  One failing task never cancels its siblings: the failure comes
  back as an :class:`TaskOutcome` and the rest still finish.  A partial result
  beats no result.
* **Bounded in time.**  ``timeout`` applies per task, so one hung command cannot
  hold the whole run open.
* **Cancellable.**  Cancelling the caller cancels every child — nothing is left
  writing into the worktree after the task is abandoned.

Deliberately *not* a subagent: spawning an LLM per step would cost more than the
step saves.  Fan-out is for tool-shaped work (commands, file scans); the model
orchestrates by calling this with the steps it decided are independent.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Iterable, List, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

#: Default fan-out.  Above this the process table, not the CPU, is the limit.
DEFAULT_MAX_CONCURRENCY = 4


@dataclass
class TaskOutcome:
    """What one fan-out branch produced."""

    name: str
    ok: bool
    result: Any = None
    error: str = ""
    duration_ms: int = 0
    timed_out: bool = False
    cancelled: bool = False

    def wire(self) -> dict:
        return {
            "name": self.name,
            "ok": self.ok,
            "error": self.error,
            "duration_ms": self.duration_ms,
            "timed_out": self.timed_out,
            "cancelled": self.cancelled,
            # ``result`` is only serialised when it is JSON-friendly; a caller
            # that needs the object reads the attribute.
            "result": self.result if isinstance(self.result, (str, int, float, bool, list, dict, type(None))) else repr(self.result),
        }


async def run_parallel(
    tasks: Sequence[Tuple[str, Awaitable[Any]]],
    *,
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
    timeout: Optional[float] = None,
) -> List[TaskOutcome]:
    """Await every task in *tasks*, at most ``max_concurrency`` at a time.

    *tasks* is ``[(name, awaitable)]``.  Coroutines are created by the caller, so
    a task that is never started (because a sibling failed fast) is still closed
    by this function — an un-awaited coroutine raises ``RuntimeWarning`` and
    leaks its frame.
    """
    if not tasks:
        return []

    limit = asyncio.Semaphore(max(1, int(max_concurrency)))

    async def run_one(name: str, awaitable: Awaitable[Any]) -> TaskOutcome:
        started = time.monotonic()
        async with limit:
            try:
                if timeout is not None:
                    value = await asyncio.wait_for(awaitable, timeout=timeout)
                else:
                    value = await awaitable
            except asyncio.TimeoutError:
                return TaskOutcome(
                    name=name,
                    ok=False,
                    error=f"timed out after {timeout}s",
                    duration_ms=int((time.monotonic() - started) * 1000),
                    timed_out=True,
                )
            except asyncio.CancelledError:
                # The caller was cancelled: close the coroutine, then unwind.
                _close(awaitable)
                raise
            except Exception as exc:  # noqa: BLE001 - one failure must not sink the run
                logger.debug("parallel task %s failed: %s", name, exc)
                return TaskOutcome(
                    name=name,
                    ok=False,
                    error=f"{type(exc).__name__}: {exc}",
                    duration_ms=int((time.monotonic() - started) * 1000),
                )
            return TaskOutcome(
                name=name,
                ok=True,
                result=value,
                duration_ms=int((time.monotonic() - started) * 1000),
            )

    outcomes = await asyncio.gather(
        *(run_one(name, awaitable) for name, awaitable in tasks), return_exceptions=True
    )

    results: List[TaskOutcome] = []
    for (name, awaitable), outcome in zip(tasks, outcomes):
        if isinstance(outcome, BaseException):
            _close(awaitable)
            if isinstance(outcome, asyncio.CancelledError):
                raise outcome
            results.append(
                TaskOutcome(name=name, ok=False, error=f"{type(outcome).__name__}: {outcome}")
            )
        else:
            results.append(outcome)
    return results


def _close(awaitable: Awaitable[Any]) -> None:
    """Close a coroutine that will never be awaited."""
    close = getattr(awaitable, "close", None)
    if callable(close):
        try:
            close()
        except RuntimeError:
            pass


async def map_parallel(
    items: Iterable[Any],
    func: Callable[[Any], Awaitable[Any]],
    *,
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
    timeout: Optional[float] = None,
    name_of: Callable[[Any], str] = repr,
) -> List[TaskOutcome]:
    """``run_parallel`` over *items*, naming each branch with ``name_of``."""
    return await run_parallel(
        [(name_of(item), func(item)) for item in items],
        max_concurrency=max_concurrency,
        timeout=timeout,
    )


def run_parallel_sync(
    tasks: Sequence[Tuple[str, Awaitable[Any]]],
    *,
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
    timeout: Optional[float] = None,
) -> List[TaskOutcome]:
    """Blocking facade — for callers outside an event loop (CLI, tests)."""
    return asyncio.run(run_parallel(tasks, max_concurrency=max_concurrency, timeout=timeout))


def summarise(outcomes: Sequence[TaskOutcome]) -> dict:
    """Aggregate for a report artifact."""
    return {
        "total": len(outcomes),
        "ok": sum(1 for outcome in outcomes if outcome.ok),
        "failed": sum(
            1 for outcome in outcomes if not outcome.ok and not outcome.cancelled and not outcome.timed_out
        ),
        "timed_out": sum(1 for outcome in outcomes if outcome.timed_out),
        "cancelled": sum(1 for outcome in outcomes if outcome.cancelled),
        "duration_ms": sum(outcome.duration_ms for outcome in outcomes),
    }


__all__ = [
    "DEFAULT_MAX_CONCURRENCY",
    "TaskOutcome",
    "map_parallel",
    "run_parallel",
    "run_parallel_sync",
    "summarise",
]
