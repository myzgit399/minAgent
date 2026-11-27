"""Tests for the pure-Python plan-mode state machine (ported from grok).

Run: ``python -m pytest tests/agent/test_plan_mode.py -q``
"""

from __future__ import annotations

import pytest

from agent.plan_mode import (
    PlanModeState as S,
    PlanModeTracker,
    from_snapshot,
)

PLAN = "/tmp/test-session/plan.md"


def tracker(**kw) -> PlanModeTracker:
    return PlanModeTracker(PLAN, **kw)


def activated(**kw) -> PlanModeTracker:
    t = tracker(**kw)
    t.stage_enter()
    t.activate_on_first_prompt()
    return t


# ------------------------------------------------------------------------
# State transitions
# ------------------------------------------------------------------------
def test_initial_state_inactive():
    t = tracker()
    assert t.state is S.INACTIVE
    assert t.plan_file_path == PLAN
    assert not t.was_previously_active
    assert t.reminder_count == 0
    assert not t.awaiting_plan_approval
    assert not t.pending_exit_reminder
    assert t.pending_activation is None


def test_stage_enter_moves_inactive_to_pending():
    t = tracker()
    assert t.stage_enter() is True
    assert t.state is S.PENDING
    assert t.pending_activation is not None


def test_stage_enter_idempotent_when_active():
    t = activated()
    assert t.stage_enter() is False
    assert t.state is S.ACTIVE  # never rolls back
    assert t.pending_activation is None


def test_activate_on_first_prompt_returns_reminder_only_once():
    t = tracker()
    assert t.activate_on_first_prompt() is None  # not pending
    t.stage_enter()
    reminder = t.activate_on_first_prompt()
    assert isinstance(reminder, str) and "Plan mode is active" in reminder
    assert t.state is S.ACTIVE
    assert t.was_previously_active
    assert t.activate_on_first_prompt() is None  # active -> None


def test_stage_exit_full_lifecycle():
    t = activated()
    out = t.stage_exit(in_flight=False)
    assert t.state is S.INACTIVE
    assert out == "You have exited plan mode. You can now make edits, run tools, and take actions."


def test_stage_exit_in_flight_defers_then_finishes():
    t = activated()
    assert t.stage_exit(in_flight=True) is None
    assert t.state is S.EXIT_PENDING
    assert t.finish_turn_after_exit() == t.exit_reminder()
    assert t.state is S.INACTIVE


def test_stage_exit_from_other_states_is_inactive():
    t = tracker()
    assert t.stage_exit(in_flight=True) == t.exit_reminder()
    assert t.state is S.INACTIVE
    t.stage_enter()
    assert t.stage_exit(in_flight=False) == t.exit_reminder()
    assert t.state is S.INACTIVE


def test_finish_turn_after_exit_noop_when_not_exit_pending():
    t = activated()
    assert t.finish_turn_after_exit() is None
    assert t.state is S.ACTIVE


def test_reentry_via_stage_enter_after_activation():
    t = activated()
    t.stage_exit(in_flight=False)
    t.stage_enter()
    assert t.state is S.PENDING
    assert "Returning to Plan Mode" in (t.pending_activation or "")


# ------------------------------------------------------------------------
# Mid-turn activation / withdrawal
# ------------------------------------------------------------------------
def test_activate_mid_turn_buffers_and_take_consumes_once():
    t = tracker()
    assert t.activate_mid_turn() is False  # not pending
    t.stage_enter()
    assert t.activate_mid_turn() is True
    assert t.state is S.ACTIVE
    buffered = t.take_pending_activation()
    assert isinstance(buffered, str) and "Plan mode is active" in buffered
    assert t.take_pending_activation() is None
    assert t.activate_mid_turn() is False  # already active


def test_withdraw_pending_activation_rolls_back_to_inactive():
    t = tracker()
    t.stage_enter()
    t.activate_mid_turn()
    t.withdraw_pending_activation()
    assert t.state is S.INACTIVE
    assert t.pending_activation is None
    assert not t.was_previously_active


def test_withdraw_pending_activation_restores_prior_active_flag():
    t = activated()  # previously active, was_previously_active=True
    t.stage_exit(in_flight=False)
    t.stage_enter()
    assert "Returning to Plan Mode" in (t.pending_activation or "")
    t.activate_mid_turn()
    t.withdraw_pending_activation()
    assert t.state is S.ACTIVE  # prior was active
    assert t.was_previously_active
    assert t.pending_activation is None


# ------------------------------------------------------------------------
# Reminder text variants
# ------------------------------------------------------------------------
def test_full_reminder_with_content_and_custom_tool_names():
    t = tracker()
    text = t.plan_mode_reminder(
        plan_has_content=True,
        edit_tool="patch",
        ask_user_tool="clarify",
        exit_plan_tool="exit_plan_mode",
    )
    assert "Plan mode is active" in text
    assert PLAN in text
    assert "A plan file exists at" in text
    assert "patch" in text
    assert "clarify" in text
    assert "exit_plan_mode" in text
    assert "only file you are allowed to edit" in text
    assert "turn should only end with either" in text


def test_full_reminder_without_content():
    t = tracker()
    text = t.plan_mode_reminder(plan_has_content=False)
    assert "No plan written yet" in text
    assert "Write your plan to" in text
    assert PLAN in text


def test_sparse_reminder_on_odd_count():
    t = tracker(reminder_count=1)
    text = t.plan_mode_reminder(plan_has_content=True)
    assert text == (
        "Plan mode is still active. Do not make any edits or writes to "
        "the system except for the plan file."
    )
    assert PLAN not in text


def test_reentry_reminder_on_first_activation_with_history():
    t = tracker(was_previously_active=True, reminder_count=0)
    text = t.plan_mode_reminder(plan_has_content=False)
    assert "## Returning to Plan Mode" in text
    assert "previously exited" in text
    assert PLAN in text
    assert "exit_plan_mode" in text
    assert "clarify" in text


def test_should_use_full_reminder_and_record_injected():
    t = tracker()
    assert t.should_use_full_reminder() is True
    t.record_reminder_injected()
    assert t.reminder_count == 1 and not t.should_use_full_reminder()
    t.record_reminder_injected()
    assert t.reminder_count == 2 and t.should_use_full_reminder()


def test_edit_rejection_message_and_exit_reminder():
    t = tracker()
    assert t.edit_rejection_message() == (
        "Rejected: file edits are not allowed in plan mode - the only "
        f"editable file is the plan file ({PLAN})."
    )
    assert t.exit_reminder() == (
        "You have exited plan mode. You can now make edits, run tools, and take actions."
    )


# ------------------------------------------------------------------------
# Approval flag
# ------------------------------------------------------------------------
def test_awaiting_plan_approval_flag():
    t = tracker()
    assert not t.is_awaiting_plan_approval()
    t.set_awaiting_plan_approval(True)
    assert t.is_awaiting_plan_approval()
    t.set_awaiting_plan_approval(False)
    assert not t.is_awaiting_plan_approval()


# ------------------------------------------------------------------------
# Edit gate
# ------------------------------------------------------------------------
@pytest.mark.parametrize(
    "tool",
    [
        "Read", "read_file", "search_files", "grep", "glob", "list",
        "outline", "symbol_search", "find_references", "fuzzy_files",
        "git_status", "structured_diff", "web_search", "web_extract",
        "vision_analyze", "session_search", "skills_list", "skill_view",
        "delegate_task", "todo_write", "run_checks", "enter_plan_mode",
        "exit_plan_mode",
    ],
)
def test_edit_gate_read_tools_always_allowed(tool):
    t = activated()
    assert t.is_edit_allowed(tool, {}) is True


@pytest.mark.parametrize(
    "tool",
    ["patch", "write_file", "hashline_edit", "apply_patch", "terminal",
     "shell", "execute", "delete", "move", "copy", "edit"],
)
def test_edit_gate_write_tool_outside_plan_file_denied(tool):
    t = activated()
    assert t.is_edit_allowed(tool, {"path": "/tmp/project/src/main.py"}) is False


@pytest.mark.parametrize(
    "tool",
    ["patch", "write_file", "hashline_edit", "apply_patch", "terminal", "edit"],
)
@pytest.mark.parametrize("key", ["path", "file_path", "target"])
def test_edit_gate_write_tool_on_plan_file_allowed(tool, key):
    t = activated()
    assert t.is_edit_allowed(tool, {key: PLAN}) is True


def test_edit_gate_path_resolved_for_comparison(tmp_path):
    plan = tmp_path / "plan.md"
    t = PlanModeTracker(str(plan))
    t.stage_enter()
    t.activate_on_first_prompt()
    weird = str(plan.parent / "." / "plan.md")
    assert t.is_edit_allowed("patch", {"path": weird}) is True


def test_edit_gate_unknown_tool_fail_closed():
    t = activated()
    assert t.is_edit_allowed("totally_unknown_tool", {"path": PLAN}) is False
    assert t.is_edit_allowed("", {}) is False


def test_edit_gate_allows_everything_when_inactive():
    t = tracker()
    assert t.is_edit_allowed("totally_unknown_tool", {}) is True
    assert t.is_edit_allowed("terminal", {"command": "rm -rf /"}) is True


def test_edit_gate_pending_state_allows_writes():
    t = tracker()
    t.stage_enter()
    assert t.state is S.PENDING
    assert t.is_edit_allowed("write_file", {"path": "/tmp/x"}) is True


# ------------------------------------------------------------------------
# Snapshots
# ------------------------------------------------------------------------
def test_snapshot_round_trip_active():
    t = activated()
    t.set_awaiting_plan_approval(True)
    t.record_reminder_injected()
    snap = t.to_snapshot()
    assert snap["state"] == S.ACTIVE.value
    assert snap["was_previously_active"] is True
    assert snap["reminder_count"] == 1
    assert snap["awaiting_plan_approval"] is True
    assert "plan_file_path" not in snap
    assert "pending_activation" not in snap
    restored = from_snapshot(snap, PLAN)
    assert restored.state is S.ACTIVE
    assert restored.plan_file_path == PLAN
    assert restored.reminder_count == 1
    assert not restored.should_use_full_reminder()
    assert restored.is_awaiting_plan_approval()


def test_snapshot_pending_collapses_to_inactive():
    t = tracker()
    t.stage_enter()
    assert t.to_snapshot()["state"] == S.PENDING.value
    restored = from_snapshot(t.to_snapshot(), PLAN)
    assert restored.state is S.INACTIVE


def test_snapshot_exit_pending_collapses_to_inactive_with_reminder():
    t = activated()
    t.stage_exit(in_flight=True)
    assert t.to_snapshot()["state"] == S.EXIT_PENDING.value
    restored = from_snapshot(t.to_snapshot(), PLAN)
    assert restored.state is S.INACTIVE
    assert restored.pending_exit_reminder is True


def test_snapshot_legacy_without_new_fields_defaults():
    restored = from_snapshot({"state": "active", "was_previously_active": True}, PLAN)
    assert restored.state is S.ACTIVE
    assert restored.reminder_count == 0
    assert restored.pending_exit_reminder is False
    assert restored.is_awaiting_plan_approval() is False


# ------------------------------------------------------------------------
# exit_decision
# ------------------------------------------------------------------------
def test_exit_decision_approved_exits():
    t = activated()
    assert t.exit_decision("approved") == "exited"
    assert t.state is S.INACTIVE


def test_exit_decision_abandoned_also_leaves_plan_mode():
    t = activated()
    assert t.exit_decision("abandoned") == "abandoned"
    assert t.state is S.INACTIVE  # grok clears plan mode on abandon too


def test_exit_decision_unknown_fails_closed():
    t = activated()
    for value in ["", "unknown", "denied", "APPROVED-ish", "cancel"]:
        assert t.exit_decision(value) == "fail_closed"
        assert t.state is S.ACTIVE
