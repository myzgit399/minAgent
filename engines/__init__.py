"""In-process engineering library (thin namespace).

The engine process layer, Gateway, `routing/`, and the `code_engine` tool were
retired by the enMinAgent internalization (see `docs/code-engine-session.md`).
What remains is pure computation shared by the native tools:

* :mod:`engines.CodingEngine` — analysis, symbol graph, worktree, diff, checks.
* :mod:`engines.protocol` — value types and the task state machine.
* :mod:`engines.runtime.control` — emitter / control primitives.

No process is spawned, no HTTP is served, and nothing here imports ``agent/``,
``gateway/`` or ``tools/`` at import time.
"""

from __future__ import annotations

__all__ = [
    "protocol",
    "runtime",
    "CodingEngine",
]
