"""plan-mode plugin — hard edit gate + user-turn reminder injection.

Two hooks, both deliberately fail-open: a plugin bug must never take down the
agent. The *only* way this plugin interferes with a turn is an explicit refusal
from ``tools.tool_plan_mode.plan_edit_gate`` (plan mode's hard edit gate), or a
non-empty reminder from ``plan_reminder_for_session`` (injected as user context).

Dependency: ``tools.tool_plan_mode`` (built separately) exposes

* ``plan_edit_gate(tool_name, args, session_id) -> (bool, rejection_message)``
* ``plan_reminder_for_session(session_id, cwd=None, **kw) -> str | None``
* ``get_plan_tracker(session_id, cwd=None) -> tracker | None``

The module is imported lazily inside the hooks so importing this plugin never
depends on that module being present at import time.
"""

from __future__ import annotations

import importlib
from typing import Any, Dict, Mapping, Optional

__all__ = ["register", "_on_pre_tool_call", "_on_pre_llm_call"]

_PLAN_MODE_MODULE = "tools.tool_plan_mode"
_DEFAULT_BLOCK_MESSAGE = "Blocked in plan mode: edits are not allowed while a plan is active."


def _plan_mode_module():
    """Resolve the dependency at call time (monkeypatchable / optional at import)."""
    return importlib.import_module(_PLAN_MODE_MODULE)


def _session_id(session_id: Any, args: Any, extra: Mapping[str, Any]) -> str:
    """Prefer the explicit hook kwarg, then args, then sibling kwargs."""
    for candidate in (
        session_id,
        args.get("session_id") if isinstance(args, Mapping) else None,
        args.get("parent_session_id") if isinstance(args, Mapping) else None,
        extra.get("session_id"),
        extra.get("parent_session_id"),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate
    return ""


def register(ctx: Any) -> None:
    """Register the two plan-mode hooks with the plugin host."""
    ctx.register_hook("pre_tool_call", _on_pre_tool_call)
    ctx.register_hook("pre_llm_call", _on_pre_llm_call)


def _on_pre_tool_call(
    tool_name: str = "", args: Optional[Dict[str, Any]] = None, session_id: str = "", **_: Any
) -> Optional[Dict[str, Any]]:
    """Veto tool calls that would edit files while plan mode is active.

    Returns ``{"action": "block", "message": ...}`` only for an explicit denial
    from ``plan_edit_gate``; everything else (missing session, missing module,
    exceptions, malformed results) fails open with ``None``.
    """
    try:
        sid = _session_id(session_id, args, _)
        if not sid:
            return None  # Cannot attribute the call to a session: never guess.
        allowed, rejection_message = _plan_mode_module().plan_edit_gate(tool_name, args or {}, sid)
        if allowed:
            return None
        message = rejection_message if isinstance(rejection_message, str) and rejection_message.strip() \
            else _DEFAULT_BLOCK_MESSAGE
        return {"action": "block", "message": message}
    except Exception:
        return None  # Fail open: a plugin crash must never block the agent.


def _on_pre_llm_call(session_id: str = "", **_: Any) -> Optional[Dict[str, str]]:
    """Inject the plan-mode reminder into the user message for an active plan.

    ``{"context": ...}`` is the repo's `pre_llm_call` injection directive (see
    ``agent/turn_context.py::_collect_pre_llm_call_context``). No reminder means
    plan mode is inactive, so there is nothing to inject.
    """
    try:
        sid = _session_id(session_id, None, _)
        if not sid:
            return None
        cwd = _.get("cwd")
        reminder_fn = _plan_mode_module().plan_reminder_for_session
        reminder = reminder_fn(sid, **({"cwd": cwd} if cwd else {}))
        if not isinstance(reminder, str) or not reminder.strip():
            return None
        return {"context": reminder}
    except Exception:
        return None  # Fail open.
