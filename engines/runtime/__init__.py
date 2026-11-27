"""Engine-side execution primitives (thin library namespace).

Only :mod:`engines.runtime.control` remains after the engine process layer was
removed: ``Emitter`` (progress reporting) and ``ControlHandle`` (pause / resume /
cancel / approval). The HTTP+SSE app and the Gateway are gone — capability now
lives in native tools registered straight in-process.
"""

from __future__ import annotations

from engines.runtime.control import (
    ControlHandle,
    Emitter,
    TaskCancelled,
    TaskRejected,
    cancelled_result,
    summarise_artifacts,
)

__all__ = [
    "ControlHandle",
    "Emitter",
    "TaskCancelled",
    "TaskRejected",
    "cancelled_result",
    "summarise_artifacts",
]
