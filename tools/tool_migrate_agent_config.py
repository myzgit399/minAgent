"""Read-only preview of importable Claude/Codex agent configuration.

Native port of grok build's ``xai-grok-external-agent-migration`` crate, reduced
to the *preview* half: it scans the usual on-disk config locations for items
Hermes can import (permissions, env vars, MCP servers, hooks, skills/rules) and
returns a structured plan. **It never writes anything** — no config is mutated,
no files are created, and secrets are never echoed verbatim.

Supported sources (all optional; missing/unreadable files are skipped):
  * ``~/.claude/settings.json`` and ``~/.claude/settings.local.json``
  * ``~/.claude.json``  (user + project MCP servers)
  * ``<project>/.claude/settings.json`` and ``<project>/.mcp.json``
  * ``~/.claude/skills``, ``~/.claude/rules`` and their project counterparts
  * ``~/.codex/config.toml``  (MCP server names via ``[mcp_servers.*]``)
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Optional

__all__ = ["preview_importable_config"]

# Only these values are surfaced for an "allow"/"ask" permission rule; a "deny"
# rule is reported without its pattern text in case it encodes a sensitive path.
_PERMISSION_ACTIONS = {"allow", "deny", "ask"}
# Env keys whose values are redacted even in a read-only preview.
_SECRET_KEY_RE = re.compile(r"(token|secret|key|password|credential|auth)", re.IGNORECASE)
_MCP_SECTION_RE = re.compile(r"^\s*\[mcp_servers\.(?:\"([^\"]+)\"|'([^']+)'|([^\]\s.]+))\]")


def _home() -> Path:
    return Path(os.path.expanduser("~"))


def _read_json(path: Path) -> Optional[dict[str, Any]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None
    return data if isinstance(data, dict) else None


def _redact(key: str, value: Any) -> str:
    return "<redacted>" if _SECRET_KEY_RE.search(key) else str(value)


def _scan_settings(path: Path, is_global: bool) -> dict[str, list[dict[str, Any]]]:
    """Extract permissions, env vars and hooks from a Claude settings JSON file."""
    items: dict[str, list[dict[str, Any]]] = {
        "permissions": [], "env": [], "hooks": []
    }
    data = _read_json(path)
    if data is None:
        return items
    scope = "global" if is_global else "project"
    for rule in (data.get("permissions") or {}).get("allow", []) or []:
        if isinstance(rule, str):
            items["permissions"].append({"scope": scope, "action": "allow", "rule": rule,
                                         "source": str(path)})
    for rule in (data.get("permissions") or {}).get("deny", []) or []:
        if isinstance(rule, str):
            items["permissions"].append({"scope": scope, "action": "deny",
                                         "rule": "<redacted>", "source": str(path)})
    for key, value in (data.get("env") or {}).items():
        if isinstance(value, (str, int, float, bool)):
            items["env"].append({"scope": scope, "key": str(key),
                                 "value": _redact(str(key), value), "source": str(path)})
    for event, hooks in (data.get("hooks") or {}).items():
        if not isinstance(hooks, list):
            continue
        for hook in hooks:
            if not isinstance(hook, dict):
                continue
            for entry in hook.get("hooks", []) or []:
                command = entry.get("command") if isinstance(entry, dict) else None
                if isinstance(command, str):
                    items["hooks"].append({"scope": scope, "event": str(event),
                                           "command": command, "source": str(path)})
    return items


def _scan_mcp_servers(data: Optional[dict[str, Any]], scope: str,
                      source: str) -> list[dict[str, Any]]:
    if not data:
        return []
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        return []
    out = []
    for name, config in servers.items():
        entry: dict[str, Any] = {"scope": scope, "name": str(name), "source": source}
        if isinstance(config, dict):
            entry["transport"] = ("sse" if config.get("url") else
                                  "stdio" if config.get("command") else "unknown")
            entry["has_credentials"] = bool(config.get("headers") or config.get("env"))
        out.append(entry)
    return out


def _scan_codex_config(path: Path) -> list[dict[str, Any]]:
    """Parse only ``[mcp_servers.<name>]`` section names from config.toml."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return []
    names: list[str] = []
    seen: set[str] = set()
    for line in text.splitlines():
        m = _MCP_SECTION_RE.match(line)
        if m:
            name = next((g for g in m.groups() if g), None)
            if name and name not in seen:
                seen.add(name)
                names.append(name)
    return [{"scope": "global", "name": name, "transport": "unknown",
             "source": str(path)} for name in names]


def _scan_path_entries(root: Path, scope: str) -> list[dict[str, Any]]:
    """Discover ``.claude/skills`` and ``.claude/rules`` directories."""
    out = []
    for kind, sub in (("skill", "skills"), ("rule", "rules")):
        directory = root / ".claude" / sub
        if directory.is_dir():
            out.append({"scope": scope, "kind": kind, "path": str(directory)})
    return out


def preview_importable_config(
    *,
    project_dir: Optional[str | Path] = None,
    home_dir: Optional[str | Path] = None,
) -> dict[str, Any]:
    """Return a structured, read-only import plan for Claude/Codex configs.

    Args:
        project_dir: Project root to scan for ``.claude/`` and ``.mcp.json``.
            Defaults to the current working directory.
        home_dir: Home directory to scan. Defaults to ``~``. Overridable so
            tests can point at a fixture tree without touching the real home.

    Returns:
        A JSON-serializable dict with ``permissions``, ``env``, ``mcp_servers``,
        ``hooks`` and ``paths`` lists, plus a ``summary`` of counts. No file is
        written and no secret value is emitted.
    """
    home = Path(home_dir) if home_dir is not None else _home()
    project = Path(project_dir) if project_dir is not None else Path.cwd()

    plan: dict[str, list[dict[str, Any]]] = {
        "permissions": [], "env": [], "mcp_servers": [], "hooks": [], "paths": []
    }

    # Global Claude settings.
    for name in ("settings.json", "settings.local.json"):
        path = home / ".claude" / name
        if path.is_file():
            scanned = _scan_settings(path, is_global=True)
            for key in ("permissions", "env", "hooks"):
                plan[key].extend(scanned[key])

    # ~/.claude.json holds user + project MCP servers together (global scope).
    plan["mcp_servers"].extend(
        _scan_mcp_servers(_read_json(home / ".claude.json"), "global", str(home / ".claude.json"))
    )

    # Project-local settings and .mcp.json.
    project_settings = project / ".claude" / "settings.json"
    if project_settings.is_file():
        scanned = _scan_settings(project_settings, is_global=False)
        for key in ("permissions", "env", "hooks"):
            plan[key].extend(scanned[key])
    mcp_json = project / ".mcp.json"
    plan["mcp_servers"].extend(
        _scan_mcp_servers(_read_json(mcp_json), "project", str(mcp_json))
    )

    # Codex MCP servers (names only — config.toml values are not echoed).
    codex_config = home / ".codex" / "config.toml"
    if codex_config.is_file():
        plan["mcp_servers"].extend(_scan_codex_config(codex_config))

    # Skills/rules directories, global and project.
    plan["paths"].extend(_scan_path_entries(home, "global"))
    proj_paths = _scan_path_entries(project, "project")
    global_real = {Path(p["path"]).resolve() for p in plan["paths"]}
    for entry in proj_paths:
        if Path(entry["path"]).resolve() not in global_real:
            plan["paths"].append(entry)

    summary = {"total": sum(len(v) for v in plan.values())}
    for key, values in plan.items():
        summary[key] = len(values)
    return {**plan, "summary": summary, "read_only": True}
