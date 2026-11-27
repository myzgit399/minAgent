"""Read-only fine-grained permission-rule and sandbox-preflight helper.

The agent's command gate (``tools.approval`` + ``approval_detection``) answers
"is this *dangerous command* approved in this session?" It is deliberately
command-string based and has no model for *path-level read/write allowlists*,
token-boundary command-argument constraints, or an explicit
``allow``/``deny``/``ask`` rule whose most-specific match wins.
``engines/CodingEngine/permissions.py`` already implements exactly that pure,
side-effect-free rule model, and ``sandbox.py`` exposes the environment scrub
used to keep credentials and build droppings out of a verification run.

This module bridges those two in-process libraries to the agent as a READ-ONLY
tool.  It does not replace or wrap the approval gates: nothing here prompts a
human, changes session state, spawns a process or writes a byte.  Callers keep
using ``terminal`` / file tools for real execution and ``approval`` for human
consent; this tool only lets the model *pre-flight* an operation against an
operator-supplied rule set ("may I edit vendor/?", "is ``pytest-evil`` covered
by the ``pytest`` rule?", "which of my API keys would a test run inherit?").

Two actions:

* ``check``  — evaluate one ``(tool, target)`` against ``rules`` using the
  engine's ``PermissionPolicy`` (specificity: literal-char count; ties: deny >
  ask > allow, then later rule wins; no match -> ``default``, never a silent
  allow).  ``tool`` is ``read``/``edit``/``command``/``*``; path rules are
  globs where ``*`` stays in a segment and ``**`` crosses, command rules are
  token-boundary prefixes.
* ``scrub_env`` — show what ``engines.CodingEngine.sandbox.scrub_environment``
  would inherit from the current process (allowlisted, non-secret variables
  plus the forced build-hygiene variables).  Keys only, read-only.
"""

from __future__ import annotations

import json
import os
from typing import Any, Dict

from tools.registry import registry

TOOLSET = "coding_native"

_VALID_TOOLS = {"read", "edit", "command", "*"}
_VALID_ACTIONS = {"allow", "deny", "ask"}
_MAX_RULES = 500


def _payload_error(exc: Exception) -> str:
    return json.dumps(
        {"success": False, "error": f"{type(exc).__name__}: {exc}"},
        ensure_ascii=False,
    )


def _parse_rules(raw: Any) -> list:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ValueError("rules must be a list of {tool, pattern, action, reason} objects")
    if len(raw) > _MAX_RULES:
        raise ValueError(f"too many rules (max {_MAX_RULES})")
    parsed = []
    for index, entry in enumerate(raw):
        if not isinstance(entry, dict):
            raise ValueError(f"rules[{index}] must be an object")
        tool = str(entry.get("tool") or "*").strip().lower()
        pattern = str(entry.get("pattern") or "").strip()
        action = str(entry.get("action") or "ask").strip().lower()
        if tool not in _VALID_TOOLS:
            raise ValueError(f"rules[{index}].tool must be one of {sorted(_VALID_TOOLS)}")
        if not pattern:
            raise ValueError(f"rules[{index}].pattern is required")
        if action not in _VALID_ACTIONS:
            raise ValueError(f"rules[{index}].action must be one of {sorted(_VALID_ACTIONS)}")
        parsed.append({
            "tool": tool,
            "pattern": pattern,
            "action": action,
            "reason": str(entry.get("reason") or ""),
        })
    return parsed


def permissions_tool(args: Dict[str, Any], **_kwargs: Any) -> str:
    """Evaluate a permission rule or preview an environment scrub (read-only)."""
    try:
        from engines.CodingEngine.permissions import PermissionPolicy
        from engines.CodingEngine.sandbox import scrub_environment

        action = str(args.get("action") or "check").strip().lower()

        if action == "scrub_env":
            # Prefer an explicit source mapping when supplied, else the current
            # process environment. Keys only: values may themselves be secrets.
            source = args.get("env")
            if source is not None and not isinstance(source, dict):
                raise ValueError("env must be an object of name -> value when provided")
            scrubbed = scrub_environment(dict(source) if source is not None else None)
            return json.dumps({
                "success": True,
                "action": "scrub_env",
                "inherited_keys": sorted(
                    key for key in scrubbed
                    if key not in {"PYTHONDONTWRITEBYTECODE", "PYTEST_ADDOPTS", "NO_COLOR"}
                ),
                "forced": {
                    key: scrubbed[key]
                    for key in ("PYTHONDONTWRITEBYTECODE", "PYTEST_ADDOPTS", "NO_COLOR")
                    if key in scrubbed
                },
                "note": (
                    "read-only preview: no process was spawned and no file was written; "
                    "secret-marked and non-allowlisted variables are dropped"
                ),
            }, ensure_ascii=False)

        if action != "check":
            raise ValueError("action must be 'check' or 'scrub_env'")

        tool = str(args.get("tool") or "").strip().lower()
        target = str(args.get("target") or "").strip()
        if tool not in _VALID_TOOLS:
            raise ValueError(f"tool must be one of {sorted(_VALID_TOOLS)}")
        if not target:
            raise ValueError("target is required")

        default = str(args.get("default") or "ask").strip().lower()
        if default not in _VALID_ACTIONS:
            raise ValueError(f"default must be one of {sorted(_VALID_ACTIONS)}")

        policy = PermissionPolicy.from_config(_parse_rules(args.get("rules")), default=default)
        verdict = policy.evaluate(tool, target)
        return json.dumps({
            "success": True,
            "action": "check",
            "verdict": verdict.wire(),
            "policy": policy.wire(),
            "note": (
                "most-specific matching rule wins (specificity = literal characters); "
                "deny > ask > allow at equal specificity, then the later rule wins; "
                "no match falls back to the default (never a silent allow)"
            ),
        }, ensure_ascii=False)
    except Exception as exc:  # noqa: BLE001 - a tool must never crash the agent
        return _payload_error(exc)


registry.register(
    name="permissions_preflight",
    toolset=TOOLSET,
    schema={
        "name": "permissions_preflight",
        "description": (
            "Read-only permission-rule preflight. 'check' evaluates a read/edit/command "
            "operation against path-glob/command-prefix allow/deny/ask rules (most-specific "
            "wins, no silent allow). 'scrub_env' previews which environment variables a "
            "sandboxed verification run would inherit. Does not approve, prompt, spawn or write."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ["check", "scrub_env"],
                    "description": "check (default): evaluate a rule; scrub_env: preview env scrubbing.",
                },
                "tool": {
                    "type": "string",
                    "enum": ["read", "edit", "command", "*"],
                    "description": "Operation class to evaluate (check only).",
                },
                "target": {
                    "type": "string",
                    "description": "Path or command string to evaluate (check only).",
                },
                "rules": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "tool": {"type": "string", "enum": ["read", "edit", "command", "*"]},
                            "pattern": {"type": "string"},
                            "action": {"type": "string", "enum": ["allow", "deny", "ask"]},
                            "reason": {"type": "string"},
                        },
                        "required": ["tool", "pattern", "action"],
                    },
                    "description": "Ordered rules; most specific match decides (check only).",
                },
                "default": {
                    "type": "string",
                    "enum": ["allow", "deny", "ask"],
                    "description": "Verdict when no rule matches (default: ask).",
                },
                "env": {
                    "type": "object",
                    "description": "Optional name->value map to scrub instead of the process env (scrub_env only).",
                },
            },
            "required": [],
        },
    },
    handler=permissions_tool,
    description="Read-only permission-rule and sandbox-environment preflight",
    emoji="🔒",
    max_result_size_chars=40_000,
)

__all__ = ["TOOLSET", "permissions_tool"]
