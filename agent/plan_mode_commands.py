"""Thin command-layer bridge for structured Plan Mode.

The CLI keeps its existing ``/plan`` behaviour (inject a plan-writing prompt as a
normal turn).  This module adds the *mode* around it: it activates the native
plan-mode tracker via ``tools.tool_plan_mode`` so the plan-mode plugin's hard
edit gate becomes effective, and exposes exit/approval for ``/planmode``.

Every function here is defensive and best-effort: Plan Mode is an optional
overlay, and a failure to activate it must never break ``/plan`` itself.
"""

from __future__ import annotations

from typing import Any, Optional

__all__ = [
    "activate_for_session",
    "exit_for_session",
    "plan_status",
    "show_plan",
]


def _tool_module() -> Any:
    from tools import tool_plan_mode  # noqa: PLC0415 - lazy, optional overlay
    return tool_plan_mode


def activate_for_session(session_id: str, cwd: Optional[str] = None, task: str = "") -> dict:
    """Activate structured plan mode for *session_id*; returns a short status dict.

    Best effort: any error is reported as ``success=False`` without raising so
    the caller can still inject the plain plan-writing prompt.
    """
    try:
        tool = _tool_module()
        result = tool.enter_plan_mode(
            {
                "session_id": session_id or "default",
                "cwd": cwd or "",
                "task": task,
            }
        )
        return {
            "success": bool(result.get("success")),
            "state": str(result.get("state", "")),
            "plan_file_path": str(result.get("plan_file_path", "")),
        }
    except Exception as exc:  # pragma: no cover - defensive overlay
        return {"success": False, "state": "", "plan_file_path": "", "error": str(exc)}


def exit_for_session(session_id: str, outcome: str = "approved", cwd: Optional[str] = None) -> dict:
    """Approve / abandon / fail-closed exit for *session_id* via the native tool.

    This is the CLI's ``/planmode approve`` path, so it passes
    ``require_approval=False``: the person typing the command *is* the approval.
    A model-initiated ``exit_plan_mode`` call still goes through the human gate.
    """
    try:
        tool = _tool_module()
        result = tool.exit_plan_mode(
            {
                "session_id": session_id or "default",
                "outcome": outcome or "approved",
                "cwd": cwd or "",
                "require_approval": False,
            }
        )
        return {
            "success": bool(result.get("success")),
            "state": str(result.get("state", "")),
            "message": str(result.get("message", "")),
        }
    except Exception as exc:  # pragma: no cover - defensive overlay
        return {"success": False, "state": "", "message": str(exc)}


def plan_status(session_id: str, cwd: Optional[str] = None) -> dict:
    """Read the current structured plan-mode status (never activates)."""
    try:
        tool = _tool_module()
        tracker = tool.get_plan_tracker(session_id or "default", cwd)
        if tracker is None:
            return {"state": "inactive", "plan_file_path": ""}
        state = getattr(tracker, "state", None)
        value = getattr(state, "value", state)
        return {
            "state": str(value),
            "plan_file_path": str(getattr(tracker, "plan_file_path", "")),
            "awaiting_approval": bool(
                getattr(tracker, "awaiting_plan_approval", False)
            ),
        }
    except Exception:  # pragma: no cover - defensive overlay
        return {"state": "inactive", "plan_file_path": ""}


def show_plan(session_id: str, cwd: Optional[str] = None) -> str:
    """Return the plan file contents, or an empty string when none exists."""
    status = plan_status(session_id, cwd)
    path = status.get("plan_file_path") or ""
    if not path:
        return ""
    try:
        from pathlib import Path
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""
