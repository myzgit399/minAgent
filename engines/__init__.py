"""PAF engines — the Engine layer of the Personal Agent Framework.

A topic that outgrows its file becomes a folder whose ``__init__.py`` is only a
facade.  This package is the facade for the Engine side of PAF:

* :mod:`engines.protocol` — wire contract shared by every engine and the
  Engine Gateway (tasks, events, artifacts, context, capabilities, state
  machine, error codes).
* :mod:`engines.gateway` — the Engine Gateway: registry, dispatcher, task
  store, event stream, artifact store, HTTP+SSE API.
* :mod:`engines.runtime` — the engine-side ASGI app: serves any
  :class:`engines.runtime.Engine` implementation over the same contract.
* :mod:`engines.CodingEngine` — the Coding Engine (software engineering: Grok
  Build's analysis / symbol graph / worktree / diff capabilities, embedded).
* :mod:`engines.research` — research engine (read-only, cited digests).
* :mod:`engines.automation` — automation engine (allowlist command workflows).
* :mod:`engines.autostart` — starts the engine process (routing decides *when*).
* :mod:`engines.client` — agent-side Gateway client (spawn, submit, collect).

Routing, coordination and fallback are **minAgent's** responsibility and live in
:mod:`routing` (``intent`` / ``task_router`` / ``dispatch``), not here.

The Coding Engine is **independent code**: it imports only ``engines.protocol``
and ``engines.runtime.control`` (both process-local, gateway-free), so it can be
embedded in-process or served over HTTP without changing a line.  Nothing here
imports ``agent/``, ``gateway/`` or ``tools/`` at import time (PAF §14-G).
"""

from __future__ import annotations

__all__ = [
    "protocol",
    "gateway",
    "runtime",
    "CodingEngine",
    "research",
    "automation",
    "intent",
    "autostart",
    "turn_hook",
    "client",
]
