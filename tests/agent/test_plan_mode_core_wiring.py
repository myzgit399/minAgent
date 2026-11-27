"""Core wiring tests for structured Plan Mode.

The plan-mode *state* is covered by ``tests/agent/test_plan_mode.py`` and the tool
layer by ``tests/tools/test_tool_plan_mode.py``.  This file pins the integration
that makes the feature real: the gate is consulted on the tool path itself
(``agent/tool_executor`` and ``agent/agent_runtime_helpers``) and the per-turn
reminder is injected by prompt assembly (``agent/turn_context``) — none of which
depends on the optional plugin being enabled.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from tools import tool_plan_mode as tpm


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """Isolate plan-mode state under a temporary hermes home."""
    import hermes_constants

    monkeypatch.setattr(hermes_constants, "get_hermes_home", lambda: tmp_path)
    monkeypatch.setattr(tpm, "get_hermes_home", lambda: tmp_path)
    return tmp_path


@pytest.fixture()
def workspace(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    return ws


def _agent(session_id="s-core"):
    return SimpleNamespace(session_id=session_id)


def _activate(workspace, session_id="s-core"):
    out = tpm.enter_plan_mode({"session_id": session_id, "cwd": str(workspace)})
    assert out["success"] is True
    return out


def test_plan_mode_block_allows_when_inactive(home, workspace):
    from agent.tool_executor import _plan_mode_block

    assert _plan_mode_block(_agent(), "patch", {"path": str(workspace / "a.py")}) is None


def test_plan_mode_block_refuses_edit_outside_plan_file(home, workspace):
    from agent.tool_executor import _plan_mode_block

    _activate(workspace)
    msg = _plan_mode_block(_agent(), "patch", {"path": str(workspace / "a.py")})
    assert isinstance(msg, str) and "plan mode" in msg.lower()


def test_plan_mode_block_allows_the_plan_file(home, workspace):
    from agent.tool_executor import _plan_mode_block

    out = _activate(workspace)
    plan_path = out["plan_file_path"]
    assert _plan_mode_block(_agent(), "patch", {"path": plan_path}) is None


def test_plan_mode_block_allows_read_tools(home, workspace):
    from agent.tool_executor import _plan_mode_block

    _activate(workspace)
    assert _plan_mode_block(_agent(), "read_file", {"path": str(workspace / "a.py")}) is None
    assert _plan_mode_block(_agent(), "search_files", {"pattern": "x"}) is None


def test_plan_mode_block_allows_exit_tool(home, workspace):
    from agent.tool_executor import _plan_mode_block

    _activate(workspace)
    assert _plan_mode_block(_agent(), "exit_plan_mode", {}) is None


def test_plan_mode_block_allows_after_approval(home, workspace):
    from agent.tool_executor import _plan_mode_block

    _activate(workspace)
    tpm.exit_plan_mode({"session_id": "s-core", "outcome": "approved", "cwd": str(workspace)})
    assert _plan_mode_block(_agent(), "patch", {"path": str(workspace / "a.py")}) is None


def test_plan_mode_block_is_per_session(home, workspace):
    from agent.tool_executor import _plan_mode_block

    _activate(workspace, "s-one")
    # A different session is unaffected.
    assert _plan_mode_block(_agent("s-two"), "patch", {"path": str(workspace / "a.py")}) is None


def test_pre_tool_block_consults_core_gate_when_hooks_pass(home, workspace, monkeypatch):
    """Plugin hooks returning "allow" must not defeat the core plan-mode gate."""
    from agent import tool_executor

    monkeypatch.setattr(
        "hermes_cli.plugins._dispatch_pre_tool_call_hooks",
        lambda *a, **k: (None, None),
    )
    _activate(workspace)
    ref = SimpleNamespace(
        name="patch", args={"path": str(workspace / "a.py")}, task_id="t",
        call_id="c", trace=[],
    )
    block, args = tool_executor._pre_tool_block(_agent(), ref)
    assert block and "plan mode" in block.lower()
    assert args == {"path": str(workspace / "a.py")}


def test_pre_tool_block_prefers_plugin_block(home, workspace, monkeypatch):
    from agent import tool_executor

    monkeypatch.setattr(
        "hermes_cli.plugins._dispatch_pre_tool_call_hooks",
        lambda *a, **k: ("plugin says no", None),
    )
    _activate(workspace)
    ref = SimpleNamespace(
        name="patch", args={"path": str(workspace / "a.py")}, task_id="t",
        call_id="c", trace=[],
    )
    block, _ = tool_executor._pre_tool_block(_agent(), ref)
    assert block == "plugin says no"


def test_runtime_helpers_gate(home, workspace, monkeypatch):
    from agent import agent_runtime_helpers as arh

    monkeypatch.setattr(
        "hermes_cli.plugins._dispatch_pre_tool_call_hooks",
        lambda *a, **k: (None, None),
    )
    _activate(workspace)
    block, _ = arh._pre_tool_block_message(
        _agent(), "write_file", {"path": str(workspace / "a.py")}, "t", "c", []
    )
    assert block and "plan mode" in block.lower()


def test_runtime_helpers_allows_plan_file(home, workspace, monkeypatch):
    from agent import agent_runtime_helpers as arh

    monkeypatch.setattr(
        "hermes_cli.plugins._dispatch_pre_tool_call_hooks",
        lambda *a, **k: (None, None),
    )
    out = _activate(workspace)
    block, _ = arh._pre_tool_block_message(
        _agent(), "write_file", {"path": out["plan_file_path"]}, "t", "c", []
    )
    assert block is None


def test_turn_reminder_absent_when_inactive(home, workspace):
    assert tpm.plan_turn_reminder("s-core") is None


def test_turn_reminder_alternates_full_then_sparse(home, workspace):
    _activate(workspace)
    first = tpm.plan_turn_reminder("s-core")
    second = tpm.plan_turn_reminder("s-core")
    assert first and "Plan mode is active" in first
    assert second and "still active" in second
    third = tpm.plan_turn_reminder("s-core")
    assert third and "Plan mode is active" in third


def test_turn_reminder_stops_after_exit(home, workspace):
    _activate(workspace)
    assert tpm.plan_turn_reminder("s-core")
    tpm.exit_plan_mode({"session_id": "s-core", "outcome": "approved", "cwd": str(workspace)})
    assert tpm.plan_turn_reminder("s-core") is None


def test_turn_context_injects_plan_reminder(home, workspace, monkeypatch):
    """Prompt assembly injects the reminder even with no plugin hooks registered."""
    from agent import turn_context

    monkeypatch.setattr("hermes_cli.lifecycle.invoke_hook", lambda *a, **k: [])
    _activate(workspace)
    agent = SimpleNamespace(
        session_id="s-core", model="m", platform="cli", _persist_disabled=False,
        _parent_session_id=None, _user_id=None,
    )
    ctx = turn_context._collect_pre_llm_call_context(
        agent, effective_task_id="t", turn_id="u", original_user_message="hi",
        messages=[], conversation_history=None,
    )
    assert "Plan mode is active" in ctx


def test_turn_context_clean_when_inactive(home, workspace, monkeypatch):
    from agent import turn_context

    monkeypatch.setattr("hermes_cli.lifecycle.invoke_hook", lambda *a, **k: [])
    agent = SimpleNamespace(
        session_id="s-quiet", model="m", platform="cli", _persist_disabled=False,
        _parent_session_id=None, _user_id=None,
    )
    ctx = turn_context._collect_pre_llm_call_context(
        agent, effective_task_id="t", turn_id="u", original_user_message="hi",
        messages=[], conversation_history=None,
    )
    assert "Plan mode" not in ctx
