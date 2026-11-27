"""Native git status tool.

Thin wrapper over ``engines.CodingEngine.gitstatus.status`` (in-process,
read-only via ``git status --porcelain=v2``). Entry lists are capped so a
dirty monorepo cannot flood the model's context.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

from tools.registry import registry

TOOLSET = "coding_native"
_MAX_ENTRIES = 200


def _resolve_project(raw: str) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    path = path.resolve()
    if not path.is_dir():
        raise ValueError(f"project_path is not a directory: {path}")
    return path


def git_status_tool(args: Dict[str, Any], **_kwargs: Any) -> str:
    try:
        project = _resolve_project(str(args.get("project_path") or ""))
        from engines.CodingEngine.gitstatus import status

        timeout = float(args.get("timeout_seconds") or 30.0)
        report = status(project, timeout=timeout)
        wire = report.wire()
        total = len(wire["entries"])
        wire["entries"] = wire["entries"][:_MAX_ENTRIES]
        wire["truncated"] = total > _MAX_ENTRIES
        return json.dumps(
            {"success": True, "project": str(project), **wire},
            ensure_ascii=False,
        )
    except Exception as exc:  # noqa: BLE001 - a tool must never crash the agent
        return json.dumps(
            {"success": False, "error": f"{type(exc).__name__}: {exc}"},
            ensure_ascii=False,
        )


registry.register(
    name="git_status",
    toolset=TOOLSET,
    schema={
        "name": "git_status",
        "description": (
            "Structured, read-only git status (porcelain v2). "
            "Reports branch, upstream, ahead/behind and changed entries."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "project_path": {
                    "type": "string",
                    "description": "Absolute path of the existing project directory.",
                },
                "timeout_seconds": {
                    "type": "number",
                    "description": "Timeout for the git subprocess (default 30s).",
                },
            },
            "required": ["project_path"],
        },
    },
    handler=git_status_tool,
    description="Show structured git status",
    emoji="🌿",
    max_result_size_chars=60_000,
)
