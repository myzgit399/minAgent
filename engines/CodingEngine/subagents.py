"""Subagent fan-out for independent plan steps (Grok Build's ``task`` tool).

Two kinds of parallelism exist and they are not interchangeable:

* **Tool-shaped** — run ``pytest`` and ``ruff`` at once.  No model, no context,
  just processes.  That is :mod:`engines.CodingEngine.parallel`.
* **Reasoning-shaped** — "port module A" and "port module B" at once.  Each
  needs its own context window, its own tool calls and its own summary.  That is
  a *subagent*, and minAgent already has one: ``delegate_task``.

The engine must not own the agent runtime (it would drag the whole conversation
loop into the process, and PAF §14-G keeps engines independent).  So this module
is only the **protocol plus the scheduling**: a caller that has an agent runtime
injects a :class:`AgentDispatcher`, and :func:`fan_out` runs the ready todo
items through it with bounded concurrency.

Wire-up is one line in the caller:

```python
from engines.CodingEngine.subagents import DelegateTaskDispatcher

engine = CodingEngine(
    edit_provider=CallbackEditProvider(),
    agents=DelegateTaskDispatcher(delegate_task),   # minAgent's tool
)
```
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, List, Optional, Protocol, Sequence, runtime_checkable

from engines.CodingEngine.parallel import DEFAULT_MAX_CONCURRENCY, TaskOutcome, run_parallel
from engines.CodingEngine.todos import TodoItem, TodoList, TodoStatus

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SubagentRequest:
    """One unit of delegated reasoning."""

    name: str
    prompt: str
    #: Files the subagent may touch — the caller's isolation boundary.
    files: Sequence[str] = ()
    #: Extra instructions (conventions, the parent plan's summary).
    context: str = ""
    #: Toolset names the subagent may use, when the runtime supports it.
    toolsets: Sequence[str] = ()

    def wire(self) -> dict:
        return {
            "name": self.name,
            "prompt": self.prompt,
            "files": list(self.files),
            "context": self.context,
            "toolsets": list(self.toolsets),
        }


@runtime_checkable
class AgentDispatcher(Protocol):
    """What the engine needs from an agent runtime."""

    async def dispatch(self, request: SubagentRequest) -> str:
        """Run *request* to completion and return its summary."""


@dataclass
class DelegateTaskDispatcher:
    """Adapts minAgent's ``delegate_task`` tool to :class:`AgentDispatcher`.

    ``delegate_task`` is a tool function, not a transport: it takes a goal plus
    context and returns a summary string.  This adapter shapes a
    :class:`SubagentRequest` into that call so the engine can fan out without
    importing the agent loop.
    """

    delegate: Callable[..., Awaitable[Any]]
    #: Passed through to the tool; ``None`` keeps the tool's own default.
    max_concurrent: Optional[int] = None

    async def dispatch(self, request: SubagentRequest) -> str:
        context_parts = [part for part in (request.context, _files_note(request.files)) if part]
        kwargs: Dict[str, Any] = {}
        if request.toolsets:
            kwargs["toolsets"] = list(request.toolsets)
        result = await self.delegate(
            goal=request.prompt,
            context="\n\n".join(context_parts),
            **kwargs,
        )
        if isinstance(result, str):
            return result
        # The tool returns a dict-ish payload in some versions; keep its summary.
        if isinstance(result, dict):
            return str(result.get("summary") or result.get("result") or result)
        return str(result)


def _files_note(files: Sequence[str]) -> str:
    if not files:
        return ""
    return "Files in scope: " + ", ".join(str(path) for path in files)


@dataclass
class FanOutReport:
    """What the fan-out did, for the plan artifact."""

    outcomes: List[TaskOutcome] = field(default_factory=list)
    started: List[str] = field(default_factory=list)
    skipped: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(outcome.ok for outcome in self.outcomes) if self.outcomes else True

    def wire(self) -> dict:
        return {
            "ok": self.ok,
            "started": list(self.started),
            "skipped": list(self.skipped),
            "outcomes": [outcome.wire() for outcome in self.outcomes],
        }


async def fan_out(
    todos: TodoList,
    dispatcher: AgentDispatcher,
    *,
    context: str = "",
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY,
    timeout: Optional[float] = None,
    limit: Optional[int] = None,
) -> FanOutReport:
    """Dispatch every **ready** todo item as a subagent, bounded.

    "Ready" is the todo list's own answer (dependencies satisfied), so the
    caller never has to reason about ordering twice.  A successful branch marks
    its item completed — the list is the single source of truth for progress.
    """
    ready = todos.ready()
    if limit is not None:
        skipped = [item.id for item in ready[limit:]]
        ready = ready[:limit]
    else:
        skipped = []

    if not ready:
        return FanOutReport(started=[], skipped=skipped)

    for item in ready:
        todos.set_status(item.id, TodoStatus.IN_PROGRESS)

    tasks = [
        (
            item.id,
            dispatcher.dispatch(
                SubagentRequest(
                    name=item.id,
                    prompt=item.title,
                    files=item.files,
                    context=context or item.note,
                )
            ),
        )
        for item in ready
    ]

    outcomes = await run_parallel(tasks, max_concurrency=max_concurrency, timeout=timeout)

    by_id = {item.id: item for item in ready}
    for outcome in outcomes:
        item = by_id.get(outcome.name)
        if item is None:
            continue
        if outcome.ok:
            todos.complete(item.id)
        else:
            todos.block(item.id, note=outcome.error[:200])

    return FanOutReport(outcomes=outcomes, started=[item.id for item in ready], skipped=skipped)


def fan_out_sync(todos: TodoList, dispatcher: AgentDispatcher, **kwargs) -> FanOutReport:
    """Blocking facade — for callers outside an event loop."""
    return asyncio.run(fan_out(todos, dispatcher, **kwargs))


__all__ = [
    "AgentDispatcher",
    "DelegateTaskDispatcher",
    "FanOutReport",
    "SubagentRequest",
    "fan_out",
    "fan_out_sync",
]
