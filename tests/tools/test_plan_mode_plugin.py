"""Tests for the built-in ``plugins/plan-mode`` plugin.

The dependency ``tools.tool_plan_mode`` is built in a separate task, so these
tests install a fake module in ``sys.modules`` and exercise the plugin hooks
directly (no parser/agent in the loop). They assert the plugin callbacks'
return values themselves.
"""

from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
_PLUGIN_INIT = _REPO_ROOT / "plugins" / "plan-mode" / "__init__.py"
_FAKE_MODULE_NAME = "tools.tool_plan_mode"


def _load_plugin():
    """Load ``plugins/plan-mode/__init__.py`` (hyphenated dir, not a normal package)."""
    spec = importlib.util.spec_from_file_location("plan_mode_plugin_under_test", _PLUGIN_INIT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture
def plugin():
    return _load_plugin()


@pytest.fixture
def fake_plan_mode(monkeypatch):
    """Inject a controllable fake ``tools.tool_plan_mode`` module."""
    fake = types.ModuleType(_FAKE_MODULE_NAME)

    def plan_edit_gate(tool_name, args, session_id):
        return True, ""

    def plan_reminder_for_session(session_id, cwd=None, **kw):
        return None

    def get_plan_tracker(session_id, cwd=None):
        return None

    fake.plan_edit_gate = plan_edit_gate
    fake.plan_reminder_for_session = plan_reminder_for_session
    fake.get_plan_tracker = get_plan_tracker
    monkeypatch.setitem(sys.modules, _FAKE_MODULE_NAME, fake)
    return fake


# --- registration -----------------------------------------------------------

def test_register_installs_both_hooks(plugin):
    calls = []
    ctx = types.SimpleNamespace(register_hook=lambda name, cb: calls.append((name, cb)))
    plugin.register(ctx)
    assert [name for name, _ in calls] == ["pre_tool_call", "pre_llm_call"]
    assert calls[0][1] is plugin._on_pre_tool_call
    assert calls[1][1] is plugin._on_pre_llm_call


# --- pre_tool_call: hard edit gate -----------------------------------------

def test_edit_gate_denial_returns_block_directive(plugin, fake_plan_mode):
    fake_plan_mode.plan_edit_gate = lambda tool_name, args, session_id: (False, "plan mode: no edits")
    result = plugin._on_pre_tool_call(tool_name="write_file", args={"path": "x.py"}, session_id="s1")
    assert result == {"action": "block", "message": "plan mode: no edits"}


def test_allowed_edit_passes_through(plugin, fake_plan_mode):
    seen = []
    fake_plan_mode.plan_edit_gate = lambda tool_name, args, session_id: seen.append(
        (tool_name, args, session_id)
    ) or (True, "")
    result = plugin._on_pre_tool_call(tool_name="read_file", args={"path": "x.py"}, session_id="s1")
    assert result is None
    assert seen == [("read_file", {"path": "x.py"}, "s1")]


def test_session_id_taken_from_args(plugin, fake_plan_mode):
    seen = []
    fake_plan_mode.plan_edit_gate = lambda tool_name, args, session_id: seen.append(session_id) or (True, "")
    plugin._on_pre_tool_call(tool_name="patch", args={"session_id": "from-args"})
    assert seen == ["from-args"]


def test_session_id_taken_from_kwargs(plugin, fake_plan_mode):
    seen = []
    fake_plan_mode.plan_edit_gate = lambda tool_name, args, session_id: seen.append(session_id) or (True, "")
    plugin._on_pre_tool_call(tool_name="patch", args=None, session_id="from-kwarg", parent_session_id="ignored")
    assert seen == ["from-kwarg"]


def test_missing_session_id_fails_open_without_calling_gate(plugin, fake_plan_mode):
    def explode(*a, **kw):
        raise AssertionError("gate must not be called without a session id")

    fake_plan_mode.plan_edit_gate = explode
    assert plugin._on_pre_tool_call(tool_name="write_file", args={"path": "x"}) is None


def test_empty_rejection_message_uses_default(plugin, fake_plan_mode):
    fake_plan_mode.plan_edit_gate = lambda tool_name, args, session_id: (False, "  ")
    result = plugin._on_pre_tool_call(tool_name="write_file", args={}, session_id="s1")
    assert result is not None
    assert result["action"] == "block"
    assert isinstance(result["message"], str) and result["message"].strip()


def test_gate_exception_fails_open(plugin, fake_plan_mode):
    def boom(*a, **kw):
        raise RuntimeError("dependency broken")

    fake_plan_mode.plan_edit_gate = boom
    assert plugin._on_pre_tool_call(tool_name="write_file", args={}, session_id="s1") is None


def test_gate_malformed_return_fails_open(plugin, fake_plan_mode):
    fake_plan_mode.plan_edit_gate = lambda tool_name, args, session_id: "not-a-pair"
    assert plugin._on_pre_tool_call(tool_name="write_file", args={}, session_id="s1") is None


def test_missing_dependency_module_fails_open(plugin, monkeypatch):
    # No fake installed and no real module on disk: the import must not kill the agent.
    monkeypatch.delitem(sys.modules, _FAKE_MODULE_NAME, raising=False)
    real_import = importlib.import_module

    def refusing_import(name, *a, **kw):
        if name == _FAKE_MODULE_NAME:
            raise ModuleNotFoundError(name)
        return real_import(name, *a, **kw)

    monkeypatch.setattr(plugin.importlib, "import_module", refusing_import)
    assert plugin._on_pre_tool_call(tool_name="write_file", args={}, session_id="s1") is None
    assert plugin._on_pre_llm_call(session_id="s1") is None


# --- pre_llm_call: reminder injection --------------------------------------

def test_active_plan_injects_reminder_context(plugin, fake_plan_mode):
    fake_plan_mode.plan_reminder_for_session = lambda session_id, cwd=None, **kw: "REMEMBER THE PLAN"
    result = plugin._on_pre_llm_call(session_id="s1")
    assert result == {"context": "REMEMBER THE PLAN"}


def test_inactive_plan_returns_none(plugin, fake_plan_mode):
    fake_plan_mode.plan_reminder_for_session = lambda session_id, cwd=None, **kw: None
    assert plugin._on_pre_llm_call(session_id="s1") is None


def test_blank_reminder_returns_none(plugin, fake_plan_mode):
    fake_plan_mode.plan_reminder_for_session = lambda session_id, cwd=None, **kw: "   "
    assert plugin._on_pre_llm_call(session_id="s1") is None


def test_reminder_receives_session_and_cwd(plugin, fake_plan_mode):
    seen = []

    def reminder(session_id, cwd=None, **kw):
        seen.append((session_id, cwd))
        return "reminder"

    fake_plan_mode.plan_reminder_for_session = reminder
    assert plugin._on_pre_llm_call(session_id="s1", cwd="/work") == {"context": "reminder"}
    assert seen == [("s1", "/work")]


def test_pre_llm_exception_fails_open(plugin, fake_plan_mode):
    def boom(*a, **kw):
        raise RuntimeError("reminder dependency broken")

    fake_plan_mode.plan_reminder_for_session = boom
    assert plugin._on_pre_llm_call(session_id="s1") is None
