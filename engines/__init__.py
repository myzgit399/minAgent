"""In-process shared library (thin namespace).

The engine process layer, Gateway, `routing/`, the `code_engine` tool and the
CodingEngine implementation were retired by the enMinAgent internalization
(see `docs/code-engine-session.md` and `C:\\Users\\z7203\\grok\\enMinAgent.md`).
CodingEngine's still-needed library code now lives natively under
`tools/coding_lib/`. What remains here is value types and control primitives
shared by the native tools:

* :mod:`engines.protocol` — value types and the task state machine.
* :mod:`engines.runtime.control` — emitter / control primitives.

No process is spawned, no HTTP is served, and nothing here imports ``agent/``,
``gateway/`` or ``tools/`` at import time.
"""

from __future__ import annotations

__all__ = [
    "protocol",
    "runtime",
]
