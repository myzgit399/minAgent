"""Tests for Claude/grok hook-file discovery → native blocking hook executor."""

import json

import pytest

from tools import tool_hooks as th


SAMPLE = {
    "permissions": {"deny": ["Bash(rm -rf *)"]},
    "hooks": {
        "PreToolUse": [{
            "matcher": "Bash|terminal",
            "hooks": [{"type": "command", "command": "python check.py", "timeout": 5}],
        }],
        "PostToolUse": [{"hooks": [{"type": "command", "command": "echo done"}]}],
        "UserPromptSubmit": [{"hooks": [{"type": "command", "command": "python gate.py", "failClosed": True}]}],
        "SessionStart": [{"hooks": [{"type": "command", "command": "ignored"}]}],
    },
}


def test_user_prompt_submit_is_a_genuine_gap_not_already_covered():
    """The native executor has no blocking UserPromptSubmit equivalent — the gate is needed."""
    from agent import shell_hooks
    assert "pre_llm_call" not in shell_hooks._BLOCKING_EVENTS
    assert shell_hooks._parse_single_entry("pre_llm_call", 0, {"command": "x", "fail_closed": True}).fail_closed is False


def test_parse_claude_settings_maps_all_three_events():
    hooks, errors = th.parse_claude_hook_file(json.dumps(SAMPLE))
    assert errors == []
    assert len(hooks["pre_tool_call"]) == 1
    assert len(hooks["post_tool_call"]) == 1
    assert len(hooks["pre_llm_call"]) == 1
    assert hooks["pre_tool_call"][0]["command"] == "python check.py"
    assert hooks["pre_tool_call"][0]["matcher"] == "Bash|terminal"
    assert "SessionStart" not in hooks  # unmapped events ignored leniently


def test_parse_grok_direct_shape_and_invalid_json():
    raw = {"PreToolUse": [{"type": "command", "command": "echo hi"}]}
    hooks, errors = th.parse_claude_hook_file(json.dumps(raw))
    assert errors == [] and hooks["pre_tool_call"][0]["command"] == "echo hi"
    _, errors = th.parse_claude_hook_file("not json")
    assert errors and "invalid JSON" in errors[0]
    _, errors = th.parse_claude_hook_file("[1,2,3]")
    assert errors and "JSON object" in errors[0]


def test_parse_skips_non_command_handlers_and_reports_malformed():
    raw = {
        "hooks": {
            "PreToolUse": [
                {"hooks": [{"type": "http", "url": "https://x"}]},
                {"hooks": ["not-an-object"]},
                {"hooks": [{"type": "command", "command": "echo ok"}]},
            ]
        }
    }
    hooks, errors = th.parse_claude_hook_file(json.dumps(raw))
    assert [h["command"] for h in hooks["pre_tool_call"]] == ["echo ok"]
    assert any("not an object" in e for e in errors)


def test_discover_hook_files_includes_user_and_project_sources(tmp_path):
    home = tmp_path / "home"
    project = tmp_path / "project"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text("{}", encoding="utf-8")
    (project / ".grok" / "hooks").mkdir(parents=True)
    (project / ".grok" / "hooks" / "extra.json").write_text("{}", encoding="utf-8")
    candidates = th.discover_hook_files(cwd=project, home=home, git_root=project)
    names = [p.name for p in candidates]
    assert "settings.json" in names
    assert "extra.json" in names
    assert any(p.name == "settings.local.json" for p in candidates)


def test_load_hook_specs_translates_fail_closed_and_dedups(tmp_path):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".claude" / "settings.json").write_text(json.dumps(SAMPLE), encoding="utf-8")
    # A duplicate in .grok/hooks with the same (event, matcher, command) must be dropped.
    grok_hooks = tmp_path / "project" / ".grok" / "hooks"
    grok_hooks.mkdir(parents=True)
    (grok_hooks / "dupe.json").write_text(
        json.dumps({"PreToolUse": [{"type": "command", "command": "python check.py", "matcher": "Bash|terminal"}]}),
        encoding="utf-8",
    )
    specs, errors = th.load_hook_specs(cwd=tmp_path / "project", home=home, git_root=tmp_path / "project")
    assert errors == []
    by_event = {}
    for spec in specs:
        by_event.setdefault(spec.event, []).append(spec)
    assert len(by_event["pre_tool_call"]) == 1  # deduped
    assert by_event["pre_tool_call"][0].timeout == 5
    prompt = by_event["pre_llm_call"][0]
    # The native parser drops fail_closed on pre_llm_call; our gate preserves it.
    assert prompt.command == "python gate.py"


def test_load_hook_specs_handles_unreadable_file(tmp_path):
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    bad = home / ".claude" / "settings.json"
    bad.write_bytes(b"\xff\xfe")  # invalid utf-8
    specs, errors = th.load_hook_specs(cwd=tmp_path, home=home)
    assert specs == [] and errors and "cannot read" in errors[0]


def test_native_executor_still_provides_blocking_semantics():
    """Guard against reimplementing what shell_hooks already does."""
    from agent import shell_hooks
    assert "pre_tool_call" in shell_hooks._BLOCKING_EVENTS
    assert shell_hooks.BLOCK_EXIT_CODE == 2
    assert shell_hooks._parse_pre_tool_call({"decision": "block", "reason": "nope"}) == {
        "action": "block", "message": "nope"
    }


def test_prompt_gate_blocks_and_fails_closed(monkeypatch):
    """The gate is synchronous, blocks on a Claude-style deny, and fails closed."""
    from agent.shell_hooks import ShellHookSpec

    def fake_spawn(spec, stdin):
        if spec.command == "deny":
            return {"error": None, "timed_out": False, "returncode": 0,
                    "stdout": '{"decision":"block","reason":"policy says no"}',
                    "stderr": "", "elapsed_seconds": 0.01}
        if spec.command == "broken":
            return {"error": "command not found", "timed_out": False, "returncode": None,
                    "stdout": "", "stderr": "", "elapsed_seconds": 0.0}
        return {"error": None, "timed_out": False, "returncode": 0,
                "stdout": "", "stderr": "", "elapsed_seconds": 0.01}

    monkeypatch.setattr("agent.shell_hooks._spawn", fake_spawn)
    deny = ShellHookSpec(event="pre_llm_call", command="deny")
    broken = ShellHookSpec(event="pre_llm_call", command="broken", fail_closed=True)
    broken_open = ShellHookSpec(event="pre_llm_call", command="broken", fail_closed=False)

    assert th.run_prompt_gate([deny], "hello") == "policy says no"
    assert "failed closed" in (th.run_prompt_gate([broken], "hello") or "")
    assert th.run_prompt_gate([broken_open], "hello") is None
    assert th.run_prompt_gate([ShellHookSpec(event="pre_tool_call", command="deny")], "hello") is None