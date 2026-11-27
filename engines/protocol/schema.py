"""The eight-API contract (PAF §8.3), as data.

The Gateway and every engine are written against this table, and
``tests/engines/test_contract.py`` fails when an implemented route drifts from
it.  Keeping the contract *here* — instead of only in prose — is what lets
Coding Engine and Gateway be built in parallel without either side inventing a
shape the other does not speak.
"""

from __future__ import annotations

from typing import Any, Dict, List, get_args, get_origin

from engines.protocol.models import (
    Artifact,
    ControlRequest,
    EngineContext,
    EngineInfo,
    EngineResult,
    Task,
    TaskEvent,
    TaskRequest,
)

#: ``name -> {method, path, request, response, description}``.
#: ``request``/``response`` name a model, or ``None`` for an empty body.
API_CONTRACT: Dict[str, Dict[str, Any]] = {
    "engine.register": {
        "method": "POST",
        "path": "/v1/engines",
        "request": EngineInfo,
        "response": EngineInfo,
        "description": "Register (or refresh) an engine's identity and capabilities.",
    },
    "engine.list": {
        "method": "GET",
        "path": "/v1/engines",
        "request": None,
        "response": List[EngineInfo],
        "description": "Discover registered engines and their status.",
    },
    "task.submit": {
        "method": "POST",
        "path": "/v1/tasks",
        "request": TaskRequest,
        "response": Task,
        "description": "Create a task, snapshot its context and hand it to an engine.",
    },
    "task.status": {
        "method": "GET",
        "path": "/v1/tasks/{task_id}",
        "request": None,
        "response": Task,
        "description": "Current state, revision and last known error of a task.",
    },
    "task.control": {
        "method": "POST",
        "path": "/v1/tasks/{task_id}/control",
        "request": ControlRequest,
        "response": Task,
        "description": "Pause, resume, cancel, retry, approve/reject or answer a task.",
    },
    "task.events": {
        "method": "GET",
        "path": "/v1/tasks/{task_id}/events",
        "request": None,
        "response": TaskEvent,
        "description": (
            "Server-Sent Events stream of task events.  Honours ``Last-Event-ID`` "
            "so a dropped connection resumes without losing or duplicating events."
        ),
        "sse": True,
    },
    "task.artifacts": {
        "method": "GET",
        "path": "/v1/tasks/{task_id}/artifacts",
        "request": None,
        "response": List[Artifact],
        "description": "Artifacts produced by the task (plan, diff, logs, reports).",
    },
    "task.artifact": {
        "method": "GET",
        "path": "/v1/tasks/{task_id}/artifacts/{artifact_id}",
        "request": None,
        "response": Artifact,
        "description": "Fetch one artifact body.",
    },
    "task.result": {
        "method": "GET",
        "path": "/v1/tasks/{task_id}/result",
        "request": None,
        "response": EngineResult,
        "description": "Final result once the task reaches a terminal state.",
    },
    "context.resolve": {
        "method": "POST",
        "path": "/v1/context/resolve",
        "request": EngineContext,
        "response": EngineContext,
        "description": (
            "Hydrate/validate a context (knowledge refs, model requirement, "
            "permission ceiling) before submission."
        ),
    },
}


def _schema_for(model: Any) -> Any:
    """JSON Schema for a model, or a list-of-model schema."""
    if model is None:
        return None
    origin = get_origin(model)
    if isinstance(model, list) or origin is list:
        inner = get_args(model)[0] if origin is list else (model[0] if model else None)
        return {"type": "array", "items": _schema_for(inner)} if inner is not None else {"type": "array"}
    if hasattr(model, "model_json_schema"):
        return model.model_json_schema()
    return {"type": "string"}


def contract_document() -> Dict[str, Any]:
    """The full contract with resolved JSON Schemas — served at ``GET /v1/contract``."""
    return {
        name: {
            "method": entry["method"],
            "path": entry["path"],
            "description": entry["description"],
            "sse": bool(entry.get("sse")),
            "request_schema": _schema_for(entry["request"]),
            "response_schema": _schema_for(entry["response"]),
        }
        for name, entry in API_CONTRACT.items()
    }


def routes() -> List[tuple]:
    """``[(method, path)]`` for every contract route — used to diff against the app."""
    return [(entry["method"], entry["path"]) for entry in API_CONTRACT.values()]
