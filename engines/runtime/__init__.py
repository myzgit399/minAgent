"""Engine-side runtime: the contract an engine implements and the app that serves it.

Modules:
    control — ``Emitter`` (event reporting) and ``ControlHandle`` (pause/resume/cancel/approval)
    app     — ``create_engine_app``: FastAPI + SSE adapter for any engine

``app`` is imported lazily: an in-process engine only needs ``control``, and
pulling FastAPI (and its Pydantic model build) into every ``from
engines.runtime.control import ...`` would make applying an edit depend on an
HTTP stack — and on the profile home that stack resolves at import time.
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

#: Names served by :mod:`engines.runtime.app`, imported on first access.
_LAZY_EXPORTS = ("Engine", "create_engine_app", "format_sse")


def __getattr__(name: str):
    if name in _LAZY_EXPORTS:
        from engines.runtime import app as _app

        return getattr(_app, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(__all__)


__all__ = [
    *_LAZY_EXPORTS,
    "ControlHandle",
    "Emitter",
    "TaskCancelled",
    "TaskRejected",
    "cancelled_result",
    "summarise_artifacts",
]
