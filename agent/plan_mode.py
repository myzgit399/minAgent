"""Pure-Python plan-mode state machine, ported from grok's ``PlanModeTracker``.

Source: ``xai-grok-shell/src/session/plan_mode.rs``.  This module deliberately
has **no I/O and no dependency on any other project module**: it is a state
machine plus prompt-text generation, so it can be exercised in isolation.

The tracker owns the full lifecycle::

    INACTIVE --stage_enter--> PENDING --activate_on_first_prompt--> ACTIVE
                                |                                     |
                          (withdraw)                          stage_exit(in_flight=True)
                                |                                     |
                             INACTIVE                           EXIT_PENDING
                                                                      |
                                                         finish_turn_after_exit
                                                                      |
                                                                   INACTIVE

``pending_activation`` holds a *rendered* reminder that has been buffered but
not delivered yet.  ``activate_on_first_prompt`` consumes and returns it;
``activate_mid_turn`` buffers it for ``take_pending_activation``.
"""

from __future__ import annotations

from enum import Enum
from pathlib import Path
from typing import Any, Dict, Optional

__all__ = ["PlanModeState", "PlanModeTracker", "from_snapshot"]


class PlanModeState(str, Enum):
    """Plan-mode states.  A ``str`` enum keeps snapshots JSON-serializable."""

    INACTIVE = "inactive"
    PENDING = "pending"
    ACTIVE = "active"
    EXIT_PENDING = "exit_pending"


# Tools whose *only* purpose is reading/inspection.  They stay available while
# plan mode is active.  Checked before the write hints, case-insensitively.
_READ_ALLOWED = frozenset(
    {
        "read",
        "read_file",
        "search_files",
        "grep",
        "glob",
        "list",
        "ls",
        "list_dir",
        "outline",
        "symbol_search",
        "find_references",
        "fuzzy_files",
        "git_status",
        "structured_diff",
        "vision_analyze",
        "session_search",
        "skills_list",
        "skill_view",
        "delegate_task",
        "run_checks",
        "enter_plan_mode",
        "exit_plan_mode",
    }
)

# Substring hints: a tool name containing any of these is a write/mutating
# tool.  In plan mode it is allowed only when its target is the plan file.
_WRITE_TOOL_HINTS = frozenset(
    {
        "patch",
        "write_file",
        "hashline_edit",
        "apply_patch",
        "terminal",
        "shell",
        "execute",
        "delete",
        "remove",
        "move",
        "copy",
        "edit",
        "write",
        "create",
        "rename",
        "replace",
        "insert",
        "save",
        "mkdir",
        "touch",
        "commit",
        "push",
        "upload",
    }
)

# Keys a tool may use to name the file it is about to mutate.
_TARGET_KEYS = ("path", "file_path", "target")

_EXIT_REMINDER = (
    "You have exited plan mode. You can now make edits, run tools, and take actions."
)

_STATE_ALIASES = {
    "inactive": PlanModeState.INACTIVE,
    "pending": PlanModeState.PENDING,
    "active": PlanModeState.ACTIVE,
    "exit_pending": PlanModeState.EXIT_PENDING,
    # Rust serde spelling, accepted for snapshot interoperability.
    "exitpending": PlanModeState.EXIT_PENDING,
}


def _coerce_state(value: Any) -> PlanModeState:
    if isinstance(value, PlanModeState):
        return value
    text = str(value).strip()
    direct = _STATE_ALIASES.get(text) or _STATE_ALIASES.get(text.lower())
    if direct is not None:
        return direct
    # e.g. "PlanModeState.ACTIVE" or "ACTIVE"
    tail = text.rsplit(".", 1)[-1].lower()
    return _STATE_ALIASES.get(tail, PlanModeState.INACTIVE)


class PlanModeTracker:
    """Session-scoped, I/O-free plan-mode state machine."""

    def __init__(
        self,
        plan_file_path: str,
        *,
        reminder_count: int = 0,
        was_previously_active: bool = False,
        awaiting_plan_approval: bool = False,
        pending_exit_reminder: bool = False,
    ) -> None:
        self.state: PlanModeState = PlanModeState.INACTIVE
        self.plan_file_path: str = str(plan_file_path)
        self.was_previously_active: bool = bool(was_previously_active)
        self.reminder_count: int = int(reminder_count)
        self.awaiting_plan_approval: bool = bool(awaiting_plan_approval)
        self.pending_exit_reminder: bool = bool(pending_exit_reminder)
        self.pending_activation: Optional[str] = None
        # Internal bookkeeping (not serialized): state captured before a
        # mid-turn activation, needed to roll it back on withdrawal.
        self._prior_was_previously_active: Optional[bool] = None
        self._reentry_hint: bool = False

    # ------------------------------------------------------------------
    # Activation / entry
    # ------------------------------------------------------------------
    def stage_enter(self) -> bool:
        """Client toggled plan mode ON.  Returns True when state changed.

        ``INACTIVE``/``PENDING`` -> ``PENDING`` with a buffered activation
        reminder.  A tracker with history (``was_previously_active`` or a
        non-zero ``reminder_count``) is treated as a re-entry.  Calling this
        while ``ACTIVE`` is a no-op: it never rolls an active session back.
        Re-entering from ``EXIT_PENDING`` cancels the deferred exit and goes
        straight back to ``ACTIVE`` (the model already has plan context).
        """
        if self.state == PlanModeState.ACTIVE:
            return False  # idempotent: never roll back an active turn
        if self.state == PlanModeState.EXIT_PENDING:
            self.state = PlanModeState.ACTIVE
            self.pending_exit_reminder = False
            self.pending_activation = None
            return True
        if self.state not in (PlanModeState.INACTIVE, PlanModeState.PENDING):
            return False

        if self._prior_was_previously_active is None:
            self._prior_was_previously_active = self.was_previously_active
        self._reentry_hint = bool(self.was_previously_active or self.reminder_count > 0)
        if self.pending_activation is None:
            self.pending_activation = self.plan_mode_reminder(plan_has_content=False)
        self.state = PlanModeState.PENDING
        self.pending_exit_reminder = False
        return True

    def activate_on_first_prompt(self) -> Optional[str]:
        """``PENDING`` -> ``ACTIVE``; return the reminder to inject.

        The buffered activation reminder is consumed here.  Once ``ACTIVE``
        there is nothing new to inject, so this returns ``None``.
        """
        if self.state != PlanModeState.PENDING:
            return None
        self._begin_activation()
        text = self.take_pending_activation()
        if text is None:
            text = self.plan_mode_reminder(plan_has_content=False)
        return text

    def activate_mid_turn(self) -> bool:
        """``PENDING`` -> ``ACTIVE``, buffering the reminder.  True on change."""
        if self.state != PlanModeState.PENDING:
            return False
        self._begin_activation()
        if self.pending_activation is None:
            self.pending_activation = self.plan_mode_reminder(plan_has_content=False)
        return True

    def _begin_activation(self) -> None:
        if self._prior_was_previously_active is None:
            self._prior_was_previously_active = self.was_previously_active
        self.state = PlanModeState.ACTIVE
        self.was_previously_active = True
        self._reentry_hint = False

    def withdraw_pending_activation(self) -> None:
        """Undo a mid-turn activation that was never delivered.

        Drops the buffered reminder and rolls the state back to ``INACTIVE``
        if this tracker had never been active, or to ``ACTIVE`` if it had.
        """
        self.pending_activation = None
        self._reentry_hint = False
        if self.state == PlanModeState.ACTIVE:
            prior = self._prior_was_previously_active
            self.was_previously_active = bool(prior)
            self.state = PlanModeState.ACTIVE if prior else PlanModeState.INACTIVE
        self._prior_was_previously_active = None
        self.awaiting_plan_approval = False

    def take_pending_activation(self) -> Optional[str]:
        """Consume the buffered activation reminder, if any."""
        text = self.pending_activation
        self.pending_activation = None
        return text

    # ------------------------------------------------------------------
    # Exit
    # ------------------------------------------------------------------
    def stage_exit(self, *, in_flight: bool) -> Optional[str]:
        """Client toggled plan mode OFF.

        ``ACTIVE`` + ``in_flight`` -> ``EXIT_PENDING`` (no text yet).  Every
        other case finishes at ``INACTIVE`` and returns the exit reminder.
        """
        if self.state == PlanModeState.ACTIVE and in_flight:
            self.state = PlanModeState.EXIT_PENDING
            return None
        self.state = PlanModeState.INACTIVE
        self.awaiting_plan_approval = False
        self.pending_activation = None
        self.pending_exit_reminder = False
        self._prior_was_previously_active = None
        self._reentry_hint = False
        return self.exit_reminder()

    def finish_turn_after_exit(self) -> Optional[str]:
        """Current turn completed while ``EXIT_PENDING``: cleanly exit."""
        if self.state != PlanModeState.EXIT_PENDING:
            return None
        self.state = PlanModeState.INACTIVE
        self.pending_exit_reminder = False
        self._prior_was_previously_active = None
        self._reentry_hint = False
        return self.exit_reminder()

    # ------------------------------------------------------------------
    # Approval / reminder bookkeeping
    # ------------------------------------------------------------------
    def set_awaiting_plan_approval(self, awaiting: bool) -> None:
        self.awaiting_plan_approval = bool(awaiting)

    def is_awaiting_plan_approval(self) -> bool:
        return self.awaiting_plan_approval

    def should_use_full_reminder(self) -> bool:
        """Even reminder counts (0, 2, 4, ...) use the full template."""
        return self.reminder_count % 2 == 0

    def record_reminder_injected(self) -> None:
        self.reminder_count += 1

    # ------------------------------------------------------------------
    # Prompt text
    # ------------------------------------------------------------------
    def plan_mode_reminder(
        self,
        *,
        plan_has_content: bool,
        edit_tool: str = "patch",
        ask_user_tool: str = "clarify",
        exit_plan_tool: str = "exit_plan_mode",
        reentry: Optional[bool] = None,
    ) -> str:
        """Render the plan-mode reminder for the current tracker state.

        ``reentry`` forces the "Returning to Plan Mode" variant (``True``) or the
        regular full/sparse template (``False``).  ``None`` (default) keeps the
        heuristic: history before this activation, or a restored snapshot with no
        reminder delivered yet, means a re-entry.  Per-turn reminders pass
        ``reentry=False`` — the returning notice belongs to the entry turn, which
        the ``enter_plan_mode`` tool result already delivers.
        """
        path = self.plan_file_path
        if reentry is None:
            reentry = bool(
                self._reentry_hint
                or (self.was_previously_active and self.reminder_count == 0)
            )
        if reentry:
            return (
                "## Returning to Plan Mode\n\n"
                "You are entering plan mode again after having previously exited it. "
                f"A plan file exists at {path} from your previous planning session.\n\n"
                f"Your turn should only end with either {ask_user_tool} to clarify "
                f"requirements or {exit_plan_tool} to present your plan to the user."
            )
        if not self.should_use_full_reminder():
            return (
                "Plan mode is still active. Do not make any edits or writes to "
                "the system except for the plan file."
            )
        if plan_has_content:
            plan_block = (
                f"A plan file exists at {path}. You can read it and make edits "
                f"using the {edit_tool} tool."
            )
        else:
            plan_block = (
                f"No plan written yet. Write your plan to {path} "
                f"using the {edit_tool} tool."
            )
        return (
            "Plan mode is active. Do not make any edits or writes to the system.\n\n"
            f"## Plan File:\n{plan_block}\n\n"
            "You should build your plan by writing to or editing this file. "
            "Note that this is the only file you are allowed to edit.\n\n"
            f"Your turn should only end with either {ask_user_tool} to clarify "
            f"requirements or {exit_plan_tool} to present your plan to the user."
        )

    def edit_rejection_message(self) -> str:
        return (
            "Rejected: file edits are not allowed in plan mode - the only "
            f"editable file is the plan file ({self.plan_file_path})."
        )

    def exit_reminder(self) -> str:
        return _EXIT_REMINDER

    # ------------------------------------------------------------------
    # The edit gate
    # ------------------------------------------------------------------
    def is_edit_allowed(self, tool_name: str, args: Dict[str, Any]) -> bool:
        """Fail-closed write gate.  Outside ``ACTIVE`` everything is allowed."""
        if self.state != PlanModeState.ACTIVE:
            return True
        name = str(tool_name or "").strip().lower()
        if name in _READ_ALLOWED or name.startswith(("web_", "todo_")):
            return True
        if any(hint in name for hint in _WRITE_TOOL_HINTS):
            return self._targets_plan_file(args)
        return False  # unknown tool -> fail closed

    def _targets_plan_file(self, args: Dict[str, Any]) -> bool:
        if not isinstance(args, dict):
            return False
        try:
            plan = Path(self.plan_file_path).resolve()
        except (OSError, ValueError, RuntimeError):
            return False
        for key in _TARGET_KEYS:
            value = args.get(key)
            if value is None:
                continue
            try:
                if Path(str(value)).resolve() == plan:
                    return True
            except (OSError, ValueError, TypeError, RuntimeError):
                continue
        return False

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------
    def to_snapshot(self) -> dict:
        """Serialize persistent fields; ``plan_file_path`` and transient
        activation buffers are intentionally omitted."""
        return {
            "state": self.state.value,
            "was_previously_active": self.was_previously_active,
            "reminder_count": self.reminder_count,
            "pending_exit_reminder": self.pending_exit_reminder,
            "awaiting_plan_approval": self.awaiting_plan_approval,
        }

    @classmethod
    def from_snapshot(
        cls, snapshot: Dict[str, Any], plan_file_path: str
    ) -> "PlanModeTracker":
        """Restore from a snapshot.

        Transient states do not survive a restart: ``PENDING`` collapses to
        ``INACTIVE``; ``EXIT_PENDING`` collapses to ``INACTIVE`` with the exit
        reminder armed.  ``plan_file_path`` is recomputed by the caller.
        """
        state = _coerce_state(snapshot.get("state", PlanModeState.INACTIVE))
        pending_exit = bool(snapshot.get("pending_exit_reminder", False))
        if state == PlanModeState.PENDING:
            state = PlanModeState.INACTIVE
        elif state == PlanModeState.EXIT_PENDING:
            state = PlanModeState.INACTIVE
            pending_exit = True
        tracker = cls(
            plan_file_path,
            reminder_count=int(snapshot.get("reminder_count", 0)),
            was_previously_active=bool(snapshot.get("was_previously_active", False)),
            awaiting_plan_approval=bool(
                snapshot.get("awaiting_plan_approval", False)
            ),
            pending_exit_reminder=pending_exit,
        )
        tracker.state = state
        return tracker

    # ------------------------------------------------------------------
    # Approval outcome -> state transition
    # ------------------------------------------------------------------
    def exit_decision(self, outcome: str) -> str:
        """Apply an ``exit_plan_mode`` outcome.

        ``approved`` and ``abandoned`` both leave plan mode (grok clears the mode on
        both decision paths); only an unknown value fails closed and stays planning.
        Returns a short status token: ``"exited"`` / ``"abandoned"`` / ``"fail_closed"``.
        """
        text = str(outcome).strip().lower()
        if text == "approved":
            self.stage_exit(in_flight=False)
            return "exited"
        if text == "abandoned":
            self.stage_exit(in_flight=False)
            return "abandoned"
        return "fail_closed"


def from_snapshot(
    snapshot: Dict[str, Any], plan_file_path: str
) -> PlanModeTracker:
    """Module-level convenience wrapper around :meth:`PlanModeTracker.from_snapshot`."""
    return PlanModeTracker.from_snapshot(snapshot, plan_file_path)
