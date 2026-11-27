"""Plan-mode entry/exit tools — native in-process port of grok's
``enter_plan_mode`` / ``exit_plan_mode``.

The state machine itself lives in ``agent.plan_mode.PlanModeTracker`` (see that
module for the lifecycle and reminder text).  This module is the tool-facing
layer: it registers the two tools, persists one tracker per session as JSON
under ``<hermes home>/plan_mode/`` (thread-safe read-modify-write, atomic
replace, corrupt JSON treated as no state), and seeds/reads the plan file
without ever truncating existing content.

No ``shell=True`` anywhere: every operation is pure Python filesystem work.
The tracker is imported lazily/defensively so this module can be imported even
before ``agent/plan_mode.py`` lands; a missing dependency fails at call time.
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Optional

from hermes_constants import get_hermes_home
from tools.registry import registry

TOOLSET = "plan"

# -- tracker import (defensive: dependency may not exist yet) --------------


def _plan_mode_module() -> Any:
    """Import ``agent.plan_mode`` on demand, with a clear error if absent."""
    from agent import plan_mode as module  # noqa: PLC0415 - lazy on purpose

    return module


def _tracker_class() -> Any:
    """Return the ``PlanModeTracker`` class from the dependency module."""
    return _plan_mode_module().PlanModeTracker


def _new_tracker(plan_file_path: str) -> Any:
    """Construct a tracker, tolerating constructor signatures that take a
    session directory or extra keyword arguments."""
    cls = _tracker_class()
    try:
        return cls(plan_file_path=plan_file_path)
    except TypeError:
        return cls(plan_file_path)


# -- persistence -----------------------------------------------------------

_LOCK = threading.RLock()
_STATE_DIRNAME = "plan_mode"
_SAFE_SESSION_RE = re.compile(r"[^A-Za-z0-9._-]")


def _state_dir() -> Path:
    return Path(get_hermes_home()) / _STATE_DIRNAME


def _safe_session_id(session_id: str) -> str:
    """Sanitize a session id into a single safe filename component."""
    raw = str(session_id or "")
    cleaned = _SAFE_SESSION_RE.sub("_", raw).strip("._") or "default"
    return cleaned[:120]


def _state_path(session_id: str) -> Path:
    return _state_dir() / f"{_safe_session_id(session_id)}.json"


def _atomic_write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def _read_state(session_id: str) -> Optional[dict]:
    """Return the stored snapshot dict, or ``None`` for missing/corrupt data."""
    try:
        with _state_path(session_id).open("r", encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError, TypeError):
        return None
    return payload if isinstance(payload, dict) else None


def _default_plan_path(cwd: Optional[str] = None) -> Path:
    root = Path(cwd) if cwd else Path.cwd()
    return root / ".hermes" / "plans" / "plan.md"


def _plan_path_for(state: Optional[dict], cwd: Optional[str] = None) -> Path:
    stored = (state or {}).get("plan_file_path")
    return Path(stored) if stored else _default_plan_path(cwd)


def _restore_tracker(state: Optional[dict], plan_file_path: Path) -> Any:
    """Rebuild a tracker from a persisted snapshot, defensively."""
    tracker = _new_tracker(str(plan_file_path))
    snapshot = (state or {}).get("snapshot")
    if snapshot is None:
        return tracker
    # Preferred: a classmethod/from_snapshot constructor if the dependency
    # exposes one; otherwise setattr a modest, known set of fields.
    for name in ("from_snapshot", "load_snapshot", "restore_snapshot"):
        factory = getattr(_tracker_class(), name, None)
        if callable(factory):
            try:
                restored = factory(snapshot, str(plan_file_path))
            except TypeError:
                try:
                    restored = factory(snapshot, plan_file_path=str(plan_file_path))
                except TypeError:
                    try:
                        restored = factory(snapshot)
                    except Exception:
                        restored = None
                except Exception:
                    restored = None
            except Exception:
                restored = None
            if restored is not None:
                return restored
    if isinstance(snapshot, dict):
        for key, value in snapshot.items():
            if isinstance(value, (str, int, float, bool, type(None))):
                try:
                    setattr(tracker, key, value)
                except Exception:
                    pass
    return tracker


def _state_value(tracker: Any) -> str:
    """Get the tracker's state as a plain string (works with str enums)."""
    state = getattr(tracker, "state", None)
    value = getattr(state, "value", state)
    return str(value) if value is not None else ""


def _is_active(tracker: Any) -> bool:
    value = _state_value(tracker).strip().lower()
    # Handle both plain values ("active", "ACTIVE") and qualifiers such as
    # "PlanModeState.ACTIVE" from a str() of an enum.
    tail = value.rsplit(".", 1)[-1]
    return tail == "active"


def _call(tracker: Any, name: str, *args: Any, **kwargs: Any) -> Any:
    """Call a tracker method if present; return ``None`` otherwise."""
    method = getattr(tracker, name, None)
    if not callable(method):
        return None
    try:
        return method(*args, **kwargs)
    except TypeError:
        # Tolerate a slightly different signature (e.g. positional args).
        try:
            return method(*args)
        except Exception:
            return None
    except Exception:
        return None


def _snapshot(tracker: Any) -> dict:
    snap = _call(tracker, "to_snapshot")
    if isinstance(snap, dict):
        return snap
    return {"state": _state_value(tracker)}


def save_plan_tracker(session_id: str, tracker: Any) -> None:
    """Persist ``tracker`` for ``session_id`` (thread-safe atomic write)."""
    plan_path = getattr(tracker, "plan_file_path", None)
    payload = {
        "plan_file_path": str(plan_path) if plan_path else str(_default_plan_path()),
        "snapshot": _snapshot(tracker),
    }
    with _LOCK:
        _atomic_write_json(_state_path(session_id), payload)


def get_plan_tracker(session_id: str, cwd: Optional[str] = None) -> Optional[Any]:
    """Load the tracker for ``session_id`` from disk; ``None`` when absent."""
    with _LOCK:
        state = _read_state(session_id)
    if state is None:
        return None
    return _restore_tracker(state, _plan_path_for(state, cwd))


# -- plan file helpers -----------------------------------------------------


def _seed_plan_file(path: Path) -> None:
    """Create the plan file's parent and an empty/titled file; never truncate."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text("# Implementation Plan\n", encoding="utf-8")


def _read_plan_file(path: Path) -> str:
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ""


def _reminder(tracker: Any, **kwargs: Any) -> str:
    text = _call(tracker, "plan_mode_reminder", **kwargs)
    return str(text) if text else ""


# -- tool handlers ---------------------------------------------------------


def enter_plan_mode(args: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    """Enter read-only plan mode for a session and seed its plan file."""
    session_id = str(args.get("session_id") or "default")
    cwd = args.get("cwd") or args.get("workspace_root") or None
    plan_path = _default_plan_path(cwd)
    task = str(args.get("task") or "").strip()

    tracker = _new_tracker(str(plan_path))
    _call(tracker, "stage_enter")
    # The tracker stages PENDING first; an agent-initiated entry should be
    # ACTIVE immediately (the tool result itself is the in-context signal).
    _call(tracker, "activate_on_first_prompt")
    _seed_plan_file(plan_path)

    plan_content = _read_plan_file(plan_path)
    reminder = _reminder(tracker, plan_has_content=bool(plan_content.strip()))
    save_plan_tracker(session_id, tracker)

    message = "Entered plan mode. Write your implementation plan to the plan file."
    if task:
        message += f" Task: {task}"
    return {
        "success": True,
        "state": _state_value(tracker),
        "plan_file_path": str(plan_path),
        "reminder": reminder,
        "message": message,
    }


def exit_plan_mode(args: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    """Exit plan mode after approval, or stay fail-closed if not approved.

    An ``approved`` outcome from the model still needs a human: unless the caller
    passes ``require_approval=False`` (the CLI's ``/planmode approve``, where the
    person already decided), the exit is escalated to the human approval gate and
    **fails closed** when nobody can answer — the plan cannot be self-approved by
    the model, mirroring grok's ``exit_plan_mode`` approval UI.
    """
    session_id = str(args.get("session_id") or "default")
    cwd = args.get("cwd") or args.get("workspace_root") or None
    outcome = str(args.get("outcome") or "approved").strip().lower()
    require_approval = bool(args.get("require_approval", True))

    tracker = get_plan_tracker(session_id, cwd)
    if tracker is None:
        return {
            "success": False,
            "error": "no active plan mode",
            "state": "INACTIVE",
        }

    state = _read_state(session_id)
    plan_path = _plan_path_for(state, cwd)
    plan_content = _read_plan_file(plan_path)

    # Human gate: only an explicit programmatic caller may skip it.
    if outcome == "approved" and require_approval:
        try:
            from tools.approval import request_tool_approval

            preview = plan_content.strip()
            if len(preview) > 1200:
                preview = preview[:1200] + "\n… (truncated)"
            verdict = request_tool_approval(
                "exit_plan_mode",
                f"Approve this plan and leave plan mode? Plan file: {plan_path}\n\n{preview or '(the plan file is empty)'}",
            )
            human_approved = bool(verdict.get("approved"))
        except Exception:
            human_approved = False  # fail closed: no gate, no exit
        if not human_approved:
            _call(tracker, "set_awaiting_plan_approval", True)
            save_plan_tracker(session_id, tracker)
            return {
                "success": False,
                "error": "plan approval declined or no human available to approve",
                "state": _state_value(tracker) or "ACTIVE",
                "plan_file_path": str(plan_path),
                "message": "Still in plan mode — the plan has not been approved.",
            }

    decision = _call(tracker, "exit_decision", outcome)
    if decision is None:
        decision = _call(_plan_mode_module(), "exit_decision", outcome)
    token = str(getattr(decision, "value", decision)).strip().lower() if decision is not None else ""
    # The tracker's exit_decision() already performs stage_exit(in_flight=False)
    # on approval and returns "exited".  Some implementations return the raw
    # "approved" outcome instead; accept both, and also make sure that an
    # approval token is honoured when the method itself did not transition.
    approved = token in ("exited", "approved") or outcome == "approved"
    if approved and not _state_value(tracker).strip().lower().endswith("inactive"):
        _call(tracker, "stage_exit", in_flight=False)

    if approved:
        _call(tracker, "set_awaiting_plan_approval", False)
        save_plan_tracker(session_id, tracker)
        reminder = _call(tracker, "exit_reminder")
        return {
            "success": True,
            "state": _state_value(tracker),
            "plan_file_path": str(plan_path),
            "plan_content": plan_content,
            "message": "Your plan has been approved. You can now start coding.",
            "reminder": str(reminder) if reminder else "",
        }

    if token == "abandoned":
        # grok clears plan mode on abandon too — the person gave the plan up.
        _call(tracker, "set_awaiting_plan_approval", False)
        save_plan_tracker(session_id, tracker)
        return {
            "success": False,
            "error": "plan abandoned",
            "state": _state_value(tracker),
            "plan_file_path": str(plan_path),
            "message": "Plan abandoned — you are back in normal mode.",
        }

    _call(tracker, "set_awaiting_plan_approval", True)
    save_plan_tracker(session_id, tracker)
    reminder = plan_reminder_for_session(session_id, cwd)
    return {
        "success": False,
        "error": f"exit plan mode not approved (outcome={outcome!r})",
        "state": _state_value(tracker) or "ACTIVE",
        "message": "Still in plan mode.",
        "reminder": reminder or "",
    }


# -- reusable library functions (not registered as tools) ------------------


def plan_edit_gate(tool_name: str, args: dict[str, Any], session_id: str) -> tuple[bool, str]:
    """Return ``(allowed, rejection_message)`` for an edit attempt.

    Only an ACTIVE plan mode gates edits; anything else allows them.  The
    dependency's ``is_edit_allowed`` decides what counts as the plan file.
    Fast path: a session with no state file (the common case) pays one ``stat``
    and nothing else.
    """
    if not session_id or not _state_path(session_id).exists():
        return True, ""
    tracker = get_plan_tracker(session_id)
    if tracker is None or not _is_active(tracker):
        return True, ""
    allowed = _call(tracker, "is_edit_allowed", tool_name, args)
    if allowed is True:
        return True, ""
    message = _call(tracker, "edit_rejection_message")
    return False, str(message) if message else "Edits are disabled while plan mode is active."


def plan_turn_reminder(session_id: str, cwd: Optional[str] = None) -> Optional[str]:
    """Reminder for a fresh turn when plan mode is ACTIVE; advances full/sparse alternation.

    Called once per turn by the core prompt path (``agent/turn_context.py``), so it
    mirrors grok's per-turn reminder injection: the first turn gets the full
    template, the next the sparse one, and so on.  Returns ``None`` when plan mode
    is not active for *session_id*.
    """
    if not session_id or not _state_path(session_id).exists():
        return None
    tracker = get_plan_tracker(session_id, cwd)
    if tracker is None or not _is_active(tracker):
        return None
    kwargs: dict[str, Any] = {
        "plan_has_content": bool(
            _read_plan_file(getattr(tracker, "plan_file_path", "")).strip()
        ),
        # A per-turn reminder is never the "Returning to Plan Mode" notice; that one
        # is delivered once by the enter_plan_mode tool result.
        "reentry": False,
    }
    text = _reminder(tracker, **kwargs)
    # Advance the alternation so the following turn gets the sparse reminder.
    _call(tracker, "record_reminder_injected")
    save_plan_tracker(session_id, tracker)
    return text or None


def plan_reminder_for_session(
    session_id: str, cwd: Optional[str] = None, **kwargs: Any
) -> Optional[str]:
    """Return the active plan-mode reminder for a session, if it is ACTIVE."""
    tracker = get_plan_tracker(session_id, cwd)
    if tracker is None or not _is_active(tracker):
        return None
    kwargs.setdefault(
        "plan_has_content", bool(_read_plan_file(getattr(tracker, "plan_file_path", "")).strip())
    )
    return _reminder(tracker, **kwargs)


# -- schemas & registration ------------------------------------------------

ENTER_SCHEMA = {
    "name": "enter_plan_mode",
    "description": (
        "Enter read-only plan mode to write an implementation plan. "
        "Seeds a session plan file and returns a reminder; edits are gated to that file."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "session_id": {"type": "string", "description": "Session id whose state is stored."},
            "cwd": {"type": "string", "description": "Workspace root (defaults to the current directory)."},
            "workspace_root": {"type": "string", "description": "Alias for cwd."},
            "task": {"type": "string", "description": "Optional task description echoed in the result."},
        },
        "required": ["session_id"],
    },
}

EXIT_SCHEMA = {
    "name": "exit_plan_mode",
    "description": (
        "Exit plan mode and present your plan to the user for approval. "
        "Reads the plan file from disk; an unapproved outcome stays in plan mode."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "session_id": {"type": "string", "description": "Session id whose plan mode is exited."},
            "outcome": {
                "type": "string",
                "enum": ["approved", "abandoned", "rejected", "unknown"],
                "default": "approved",
                "description": (
                    "'approved' asks the user to approve and leaves plan mode; 'abandoned' "
                    "drops the plan and leaves plan mode; anything else stays in plan mode."
                ),
            },
            "require_approval": {
                "type": "boolean",
                "default": True,
                "description": (
                    "Ask the user before leaving plan mode (default). Only pass false when the "
                    "user has already approved out of band."
                ),
            },
            "cwd": {"type": "string", "description": "Workspace root (defaults to the current directory)."},
            "workspace_root": {"type": "string", "description": "Alias for cwd."},
        },
        "required": ["session_id"],
    },
}

registry.register(
    name="enter_plan_mode", toolset=TOOLSET, schema=ENTER_SCHEMA,
    handler=enter_plan_mode, emoji="🗺️",
)
registry.register(
    name="exit_plan_mode", toolset=TOOLSET, schema=EXIT_SCHEMA,
    handler=exit_plan_mode, emoji="✅",
)

__all__ = [
    "TOOLSET", "enter_plan_mode", "exit_plan_mode", "get_plan_tracker",
    "save_plan_tracker", "plan_edit_gate", "plan_reminder_for_session",
    "ENTER_SCHEMA", "EXIT_SCHEMA",
]
