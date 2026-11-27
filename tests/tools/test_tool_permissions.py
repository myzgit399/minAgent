"""Tests for tools.tool_permissions.permissions_preflight (read-only rule checks).

The agent's approval system (approval.py + approval_detection.py) has no
path-level read/write allowlist, no token-boundary command-prefix rule model and
no explicit allow/deny/ask policy evaluation. Those live in
engines/CodingEngine.permissions + sandbox; this tool exposes them read-only.
These tests go through registry.dispatch, the same boundary the agent uses.
"""

from __future__ import annotations

import importlib
import json

import pytest

from tools.registry import registry


@pytest.fixture(autouse=True)
def _load_tool():
    importlib.import_module("tools.tool_permissions")
    yield


def _call(**args) -> dict:
    raw = registry.dispatch("permissions_preflight", args)
    assert isinstance(raw, str)
    return json.loads(raw)


# --- registration ---------------------------------------------------------


def test_registered_readonly_coding_native():
    entry = registry.get_entry("permissions_preflight")
    assert entry is not None
    assert entry.toolset == "coding_native"
    props = entry.schema["parameters"]["properties"]
    assert set(props["action"]["enum"]) == {"check", "scrub_env"}


# --- path-level allow/deny rules (the approval gap) -----------------------


def test_path_rule_allow_deny_and_default_ask():
    rules = [
        {"tool": "edit", "pattern": "src/**", "action": "allow"},
        {"tool": "edit", "pattern": "vendor/**", "action": "deny", "reason": "vendored"},
    ]
    allowed = _call(action="check", tool="edit", target="src/app.py", rules=rules)
    denied = _call(action="check", tool="edit", target="vendor/lib/x.py", rules=rules)
    unanswered = _call(action="check", tool="edit", target="README.md", rules=rules)

    assert allowed["success"] is True
    assert allowed["verdict"]["action"] == "allow"
    assert allowed["verdict"]["allowed"] is True
    assert denied["verdict"]["action"] == "deny"
    assert denied["verdict"]["allowed"] is False
    assert "vendored" in denied["verdict"]["reason"]
    # No rule matched -> ask, never a silent allow.
    assert unanswered["verdict"]["action"] == "ask"
    assert unanswered["verdict"]["needs_approval"] is True


def test_most_specific_rule_wins_and_globs_stay_in_segment():
    rules = [
        {"tool": "edit", "pattern": "*", "action": "deny"},
        {"tool": "edit", "pattern": "src/*.py", "action": "allow"},
    ]
    direct = _call(action="check", tool="edit", target="src/app.py", rules=rules)
    nested = _call(action="check", tool="edit", target="src/deep/app.py", rules=rules)
    assert direct["verdict"]["action"] == "allow"  # src/*.py is more specific
    # '*' stays in a segment: src/*.py does not match src/deep/app.py.
    assert nested["verdict"]["action"] == "deny"


def test_deny_beats_allow_at_equal_specificity():
    rules = [
        {"tool": "edit", "pattern": "src/app.py", "action": "allow"},
        {"tool": "edit", "pattern": "src/app.py", "action": "deny"},
    ]
    out = _call(action="check", tool="edit", target="src/app.py", rules=rules)
    assert out["verdict"]["action"] == "deny"


# --- command argument-level constraints -----------------------------------


def test_command_prefix_is_token_boundary_based():
    rules = [{"tool": "command", "pattern": "pytest", "action": "allow"}]
    match = _call(action="check", tool="command", target="pytest -q tests/", rules=rules)
    impostor = _call(action="check", tool="command", target="pytest-evil --rm", rules=rules)
    assert match["verdict"]["action"] == "allow"
    assert impostor["verdict"]["action"] == "ask"  # not a token-boundary match


def test_default_deny_option():
    out = _call(action="check", tool="read", target="secret.txt", default="deny", rules=[])
    assert out["verdict"]["action"] == "deny"
    assert out["verdict"]["rule"] is None


# --- environment scrubbing (the sandbox gap) ------------------------------


def test_scrub_env_drops_secrets_and_non_allowlisted_keys():
    env = {
        "PATH": "/usr/bin",
        "DEEPSEEK_API_KEY": "super-secret",  # secret marker -> dropped
        "MY_TOKEN": "also-secret",           # secret marker -> dropped
        "CUSTOM_UNLISTED": "noise",          # not in allowlist -> dropped
        "LANG": "en_US.UTF-8",               # allowlisted -> kept
    }
    out = _call(action="scrub_env", env=env)
    assert out["success"] is True
    assert "PATH" in out["inherited_keys"]
    assert "LANG" in out["inherited_keys"]
    assert "DEEPSEEK_API_KEY" not in out["inherited_keys"]
    assert "MY_TOKEN" not in out["inherited_keys"]
    assert "CUSTOM_UNLISTED" not in out["inherited_keys"]
    # Forced build-hygiene variables are always present (values, not leaked keys).
    assert out["forced"]["PYTHONDONTWRITEBYTECODE"] == "1"
    assert out["forced"]["NO_COLOR"] == "1"
    # Values are never echoed back to the model.
    assert "super-secret" not in json.dumps(out)


# --- validation / safety --------------------------------------------------


def test_bad_inputs_are_rejected_without_raising():
    assert _call(action="bogus")["success"] is False
    assert _call(action="check", tool="bogus", target="x")["success"] is False
    assert _call(action="check", tool="edit", target="")["success"] is False
    assert _call(action="check", tool="edit", target="x", rules=[{"tool": "?!"}])["success"] is False
    assert _call(action="scrub_env", env=["not", "a", "map"])["success"] is False
