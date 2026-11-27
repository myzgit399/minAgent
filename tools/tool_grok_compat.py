"""Agent-facing discovery tools for the migrated grok-build compatibility helpers.

The three helpers below were ported into the repo as libraries.  This module
exposes *read-only* views of them as discovery-only tools so the agent can use
the capability on demand without inflating every request's schema:

* ``list_agent_defs``   — named custom agent definitions (.grok/.claude agents/*.md)
* ``preview_agent_config`` — read-only import plan for Claude/Codex config
* ``list_hook_specs``   — Claude/grok on-disk hook files parsed to native specs

Pure strategy/algorithm ports (``tool_origin_policy``, ``tool_mmr``) stay as
libraries: their consumers are the proxy Decider and the retrieval layer, not
the model, so they are deliberately *not* registered as tools.
"""

from __future__ import annotations

import json
from typing import Any, Dict

from tools.registry import registry

TOOLSET = "coding_native"


def _list_agent_defs_tool(args: Dict[str, Any], **_kwargs: Any) -> str:
    try:
        from tools.tool_agent_defs import list_agents_json
        project = str(args.get("project_path") or "").strip() or None
        return list_agents_json(cwd=project)
    except Exception as exc:  # noqa: BLE001 - a tool must never crash the agent
        return json.dumps({"success": False, "error": f"{type(exc).__name__}: {exc}"})


def _preview_agent_config_tool(args: Dict[str, Any], **_kwargs: Any) -> str:
    try:
        from tools.tool_migrate_agent_config import preview_importable_config
        project = str(args.get("project_path") or "").strip() or None
        return json.dumps(
            preview_importable_config(project_dir=project), ensure_ascii=False
        )
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"success": False, "error": f"{type(exc).__name__}: {exc}"})


def _list_hook_specs_tool(args: Dict[str, Any], **_kwargs: Any) -> str:
    try:
        from tools.tool_hooks import discover_hook_files, load_hook_specs
        from pathlib import Path
        project = str(args.get("project_path") or "").strip() or None
        specs, errors = load_hook_specs(cwd=Path(project) if project else None)
        payload = [
            {
                "event": getattr(s, "event", None),
                "matcher": getattr(s, "matcher", None),
                "command": getattr(s, "command", None),
                "fail_closed": getattr(s, "fail_closed", None),
            }
            for s in specs
        ]
        # Include discovered file paths for transparency (read-only).
        files = [str(p) for p in discover_hook_files(cwd=Path(project) if project else None)]
        return json.dumps(
            {"success": True, "specs": payload, "discovered_files": files, "errors": errors},
            ensure_ascii=False,
        )
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"success": False, "error": f"{type(exc).__name__}: {exc}"})


registry.register(
    name="list_agent_defs",
    toolset=TOOLSET,
    schema={
        "name": "list_agent_defs",
        "description": (
            "List named custom agent definitions. Reads project and user "
            "scope .grok/agents and .claude/agents directories. Read-only."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "project_path": {
                    "type": "string",
                    "description": "Project root (default: current directory).",
                }
            },
            "required": [],
        },
    },
    handler=_list_agent_defs_tool,
    description="List named custom agent definitions",
    emoji="🤖",
    max_result_size_chars=20_000,
)

registry.register(
    name="preview_agent_config",
    toolset=TOOLSET,
    schema={
        "name": "preview_agent_config",
        "description": (
            "Preview a read-only import plan for Claude/Codex config. "
            "No files written; secrets redacted."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "project_path": {
                    "type": "string",
                    "description": "Project root (default: current directory).",
                }
            },
            "required": [],
        },
    },
    handler=_preview_agent_config_tool,
    description="Preview Claude/Codex config import plan",
    emoji="📋",
    max_result_size_chars=30_000,
)

registry.register(
    name="list_hook_specs",
    toolset=TOOLSET,
    schema={
        "name": "list_hook_specs",
        "description": (
            "List Claude/grok on-disk hook specs. Read-only; does not run hooks."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "project_path": {
                    "type": "string",
                    "description": "Project root (default: current directory).",
                }
            },
            "required": [],
        },
    },
    handler=_list_hook_specs_tool,
    description="List discovered Claude/grok hook specs",
    emoji="🪝",
    max_result_size_chars=20_000,
)

__all__ = ["TOOLSET"]
