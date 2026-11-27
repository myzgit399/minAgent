"""Native fuzzy file-path search.

Thin wrapper over ``engines.CodingEngine.fuzzy.fuzzy_search`` (in-process,
read-only). The engine library walks the project and ranks paths with the
nucleo-style scorer; this module only resolves the project, validates args,
caps the result and returns JSON.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

from tools.registry import registry

TOOLSET = "coding_native"
_DEFAULT_LIMIT = 20
_MAX_LIMIT = 100


def _resolve_project(raw: str) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    path = path.resolve()
    if not path.is_dir():
        raise ValueError(f"project_path is not a directory: {path}")
    return path


def fuzzy_files_tool(args: Dict[str, Any], **_kwargs: Any) -> str:
    try:
        project = _resolve_project(str(args.get("project_path") or ""))
        query = str(args.get("query") or "").strip()
        if not query:
            return json.dumps({"success": False, "error": "query is required"})
        limit = min(max(1, int(args.get("limit") or _DEFAULT_LIMIT)), _MAX_LIMIT)

        from engines.CodingEngine.fuzzy import fuzzy_search
        from engines.CodingEngine.project import index_files

        candidates = [info.path for info in index_files(project)]
        matches = fuzzy_search(project, query, limit=limit, candidates=candidates)
        return json.dumps(
            {
                "success": True,
                "project": str(project),
                "query": query,
                "limit": limit,
                "files": [match.wire() for match in matches],
            },
            ensure_ascii=False,
        )
    except Exception as exc:  # noqa: BLE001 - a tool must never crash the agent
        return json.dumps(
            {"success": False, "error": f"{type(exc).__name__}: {exc}"},
            ensure_ascii=False,
        )


registry.register(
    name="fuzzy_files",
    toolset=TOOLSET,
    schema={
        "name": "fuzzy_files",
        "description": (
            "Fuzzy-search file paths in a project (read-only, in-process). "
            "Ranks subsequence matches with word-boundary/camelCase bonuses."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "project_path": {
                    "type": "string",
                    "description": "Absolute path of the existing project directory.",
                },
                "query": {
                    "type": "string",
                    "description": "Fuzzy path query, e.g. 'apihndlr' finds src/http_api_handler.py.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum results (default 20, max 100).",
                },
            },
            "required": ["project_path", "query"],
        },
    },
    handler=fuzzy_files_tool,
    description="Fuzzy-search project file paths",
    emoji="🗂",
    max_result_size_chars=40_000,
)
