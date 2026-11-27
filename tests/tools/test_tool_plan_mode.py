"""Tests for the native in-process plan-mode tools.

Every test runs the real handlers against the real ``agent.plan_mode`` state
machine; only HERMES_HOME (snapshot storage) and the workspace cwd are
redirected to a tmp_path.  No shell, no network, no git commit.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path

import pytest

from agent.plan_mode import PlanModeState, PlanModeTracker
import tools.tool_plan_mode as tpm
from tools.registry import registry
from tools.tool_search_catalog import CATALOG_SUMMARY_MAX_CHARS, _short_desc


@pytest.fixture
def home(tmp_path, monkeypatch):
    """Private Hermes home for plan-mode snapshots."""
    root = tmp_path / "hermes_home"
    root.mkdir()
    monkeypatch.setattr(tpm, "get_hermes_home", lambda: root)
    return root


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "workspace"
    root.mkdir()
    return root


def _enter(sid, workspace, **extra):
    return tpm.enter_plan_mode({"session_id": sid, "cwd": str(workspace), **extra})


def _exit(sid, workspace, outcome=None):
    args = {"session_id": sid, "cwd": str(workspace), "require_approval": False}
    if outcome is not None:
        args["outcome"] = outcome
    return tpm.exit_plan_mode(args)


# -- registration / schema -------------------------------------------------


def test_both_tools_registered_with_plan_toolset():
    for name, emoji in (("enter_plan_mode", "🗺️"), ("exit_plan_mode", "✅")):
        entry = registry.get_entry(name)
        assert entry is not None
        assert entry.toolset == "plan"
        assert entry.emoji == emoji
        assert callable(entry.handler)


@pytest.mark.parametrize("name", ["enter_plan_mode", "exit_plan_mode"])
def test_description_first_sentence_within_catalog_cap(name):
    entry = registry.get_entry(name)
    assert entry is not None
    first = _short_desc(entry.schema["description"])
    assert len(first) <= CATALOG_SUMMARY_MAX_CHARS
    assert first.endswith((".", "…"))


@pytest.mark.parametrize("name,required", [
    ("enter_plan_mode", ["session_id"]),
    ("exit_plan_mode", ["session_id"]),
])
def test_schema_has_expected_parameters(name, required):
    entry = registry.get_entry(name)
    params = entry.schema["parameters"]
    assert params["type"] == "object"
    assert set(required).issubset(params["required"])
    assert "cwd" in params["properties"]


# -- enter -----------------------------------------------------------------


def test_enter_activates_and_seeds_plan_file(home, workspace):
    result = _enter("s1", workspace, task="do the thing")
    assert result["success"] is True
    assert result["state"] == "active"
    assert result["plan_file_path"] == str(workspace / ".hermes" / "plans" / "plan.md")
    assert "plan mode" in result["reminder"].lower()
    assert "do the thing" in result["message"]
    assert (workspace / ".hermes" / "plans" / "plan.md").is_file()


def test_enter_does_not_truncate_existing_plan(home, workspace):
    plan = workspace / ".hermes" / "plans" / "plan.md"
    plan.parent.mkdir(parents=True)
    plan.write_text("1. step one\n2. step two\n", encoding="utf-8")
    _enter("s2", workspace)
    assert plan.read_text(encoding="utf-8") == "1. step one\n2. step two\n"


def test_enter_accepts_workspace_root_alias(home, workspace):
    result = tpm.enter_plan_mode({"session_id": "s3", "workspace_root": str(workspace)})
    assert result["plan_file_path"] == str(workspace / ".hermes" / "plans" / "plan.md")


def test_enter_is_idempotent_on_active_session(home, workspace):
    _enter("s4", workspace)
    again = _enter("s4", workspace)
    assert again["state"] == "active"
    assert tpm.get_plan_tracker("s4").state == PlanModeState.ACTIVE


# -- exit ------------------------------------------------------------------


def test_exit_approved_roundtrip_reads_plan_content(home, workspace):
    _enter("s5", workspace)
    plan = workspace / ".hermes" / "plans" / "plan.md"
    plan.write_text("# My Plan\nfinal content\n", encoding="utf-8")

    result = _exit("s5", workspace, "approved")
    assert result["success"] is True
    assert result["state"] == "inactive"
    assert result["plan_content"] == "# My Plan\nfinal content\n"
    assert result["message"] == "Your plan has been approved. You can now start coding."
    assert "exited plan mode" in result["reminder"].lower()
    assert tpm.get_plan_tracker("s5").state == PlanModeState.INACTIVE


def test_exit_defaults_to_approved(home, workspace):
    _enter("s6", workspace)
    result = _exit("s6", workspace)
    assert result["success"] is True
    assert result["state"] == "inactive"


def test_exit_unknown_outcome_fails_closed_in_active(home, workspace):
    _enter("s7", workspace)
    result = _exit("s7", workspace, "definitely_not_an_outcome")
    assert result["success"] is False
    assert "error" in result
    assert result["state"] == "active"
    tracker = tpm.get_plan_tracker("s7")
    assert tracker.state == PlanModeState.ACTIVE
    assert tracker.is_awaiting_plan_approval() is True
    assert "Still in plan mode" in result["message"]


def test_exit_abandoned_leaves_plan_mode(home, workspace):
    _enter("s8", workspace)
    result = _exit("s8", workspace, "abandoned")
    assert result["success"] is False
    assert result["state"] == "inactive"
    assert tpm.get_plan_tracker("s8").state == PlanModeState.INACTIVE


def test_exit_without_active_mode_returns_error(home, workspace):
    result = _exit("s9", workspace, "approved")
    assert result["success"] is False
    assert result["error"] == "no active plan mode"
    assert result["state"] == "INACTIVE"


# -- snapshot persistence --------------------------------------------------


def test_snapshot_persists_and_reloads(home, workspace):
    _enter("s10", workspace)
    tracker = tpm.get_plan_tracker("s10")
    assert tracker is not None
    assert tracker.state == PlanModeState.ACTIVE
    assert tracker.plan_file_path == str(workspace / ".hermes" / "plans" / "plan.md")

    snapshot_file = home / "plan_mode" / "s10.json"
    payload = json.loads(snapshot_file.read_text(encoding="utf-8"))
    assert payload["snapshot"]["state"] == "active"
    assert payload["plan_file_path"] == str(workspace / ".hermes" / "plans" / "plan.md")


def test_save_plan_tracker_roundtrips_extra_snapshot_fields(home, workspace):
    tracker = PlanModeTracker(str(workspace / "plan.md"))
    tracker.stage_enter()
    tracker.activate_on_first_prompt()
    tracker.set_awaiting_plan_approval(True)
    tracker.record_reminder_injected()
    tpm.save_plan_tracker("s11", tracker)

    loaded = tpm.get_plan_tracker("s11")
    assert loaded.state == PlanModeState.ACTIVE
    assert loaded.is_awaiting_plan_approval() is True
    assert loaded.reminder_count == 1
    assert loaded.plan_file_path == str(workspace / "plan.md")


def test_corrupt_snapshot_is_treated_as_no_state(home, workspace):
    state_dir = home / "plan_mode"
    state_dir.mkdir(parents=True)
    bad = state_dir / "s12.json"
    bad.write_text("{not json at all", encoding="utf-8")
    assert tpm.get_plan_tracker("s12") is None
    result = _exit("s12", workspace, "approved")
    assert result["success"] is False
    assert result["error"] == "no active plan mode"


# -- edit gate -------------------------------------------------------------


def test_edit_gate_allows_plan_file_while_active(home, workspace):
    _enter("s13", workspace)
    plan = str(workspace / ".hermes" / "plans" / "plan.md")
    allowed, message = tpm.plan_edit_gate("patch", {"path": plan}, "s13")
    assert allowed is True
    assert message == ""


def test_edit_gate_rejects_other_files_while_active(home, workspace):
    _enter("s14", workspace)
    allowed, message = tpm.plan_edit_gate("patch", {"path": str(workspace / "main.py")}, "s14")
    assert allowed is False
    assert "plan mode" in message.lower()
    assert str(workspace / ".hermes" / "plans" / "plan.md") in message


def test_edit_gate_allows_everything_when_inactive(home, workspace):
    allowed, message = tpm.plan_edit_gate("patch", {"path": str(workspace / "main.py")}, "s15")
    assert (allowed, message) == (True, "")
    _enter("s15", workspace)
    _exit("s15", workspace, "approved")
    allowed, message = tpm.plan_edit_gate("patch", {"path": str(workspace / "main.py")}, "s15")
    assert (allowed, message) == (True, "")


def test_edit_gate_unknown_write_tool_fails_closed(home, workspace):
    _enter("s16", workspace)
    allowed, _ = tpm.plan_edit_gate(
        "unknown_write_operation", {"path": str(workspace / "main.py")}, "s16"
    )
    assert allowed is False


def test_plan_reminder_for_session_only_when_active(home, workspace):
    assert tpm.plan_reminder_for_session("s17") is None
    _enter("s17", workspace)
    reminder = tpm.plan_reminder_for_session("s17")
    assert reminder and "plan mode" in reminder.lower()
    _exit("s17", workspace, "approved")
    assert tpm.plan_reminder_for_session("s17") is None


# -- isolation / safety ----------------------------------------------------


def test_multiple_sessions_are_isolated(home, workspace):
    _enter("alpha", workspace)
    assert tpm.get_plan_tracker("alpha").state == PlanModeState.ACTIVE
    assert tpm.get_plan_tracker("beta") is None

    _exit("alpha", workspace, "approved")
    assert tpm.get_plan_tracker("alpha").state == PlanModeState.INACTIVE
    assert tpm.get_plan_tracker("beta") is None


def test_session_id_is_sanitized_into_one_filename(home, workspace):
    weird = "../../evil/session:id"
    _enter(weird, workspace)
    files = list((home / "plan_mode").iterdir())
    assert len(files) == 1
    assert files[0].parent == home / "plan_mode"
    assert "/" not in files[0].name and ":" not in files[0].name
    assert tpm.get_plan_tracker(weird).state == PlanModeState.ACTIVE


def test_concurrent_saves_do_not_corrupt_snapshot(home, workspace):
    tracker = PlanModeTracker(str(workspace / "plan.md"))
    tracker.stage_enter()
    tracker.activate_on_first_prompt()

    errors = []

    def writer(idx):
        try:
            for _ in range(20):
                tpm.save_plan_tracker("s19", tracker)
        except Exception as exc:  # pragma: no cover - failure path
            errors.append(exc)

    threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors
    assert tpm.get_plan_tracker("s19").state == PlanModeState.ACTIVE
