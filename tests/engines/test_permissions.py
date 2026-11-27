"""Permission rules: per-path and per-command authority (PAF §6.3)."""

from __future__ import annotations

import pytest

from engines.CodingEngine.permissions import (
    Action,
    PermissionDenied,
    PermissionPolicy,
    Rule,
    Tool,
    Verdict,
    policy_for,
)
from engines.protocol.models import PermissionLevel


# ---------------------------------------------------------------------------
# matching
# ---------------------------------------------------------------------------


def test_rule_normalises_enum_tool_to_its_value():
    """``str(Tool.COMMAND)`` is ``"Tool.COMMAND"`` — the rule must still match."""
    rule = Rule(Tool.COMMAND, "pytest", Action.ALLOW)

    assert rule.tool == "command"
    assert rule.matches("command", "pytest -q")


def test_command_pattern_is_prefix_on_a_token_boundary():
    rule = Rule(Tool.COMMAND, "pytest", Action.ALLOW)

    assert rule.matches("command", "pytest")
    assert rule.matches("command", "pytest -q tests/")
    assert not rule.matches("command", "pytest-evil --rm")


def test_path_glob_is_shallow_for_single_star():
    shallow = Rule(Tool.EDIT, "src/*", Action.ALLOW)

    assert shallow.matches("edit", "src/a.py")
    assert not shallow.matches("edit", "src/deep/a.py")


def test_path_glob_reaches_with_double_star():
    deep = Rule(Tool.EDIT, "src/**", Action.ALLOW)

    assert deep.matches("edit", "src/deep/a.py")
    assert deep.matches("edit", "src")  # the directory itself


def test_wildcard_tool_matches_everything():
    rule = Rule("*", "*", Action.ALLOW)

    assert rule.matches("edit", "any/path.py")
    assert rule.matches("command", "rm -rf /")


def test_backslashes_are_normalised():
    assert Rule(Tool.EDIT, "src/**", Action.ALLOW).matches("edit", "src\\a\\b.py")


# ---------------------------------------------------------------------------
# precedence
# ---------------------------------------------------------------------------


def test_most_specific_rule_wins():
    policy = PermissionPolicy(
        rules=[
            Rule(Tool.EDIT, "*", Action.ALLOW),
            Rule(Tool.EDIT, "vendor/**", Action.DENY),
        ]
    )

    assert policy.evaluate("edit", "src/a.py").action is Action.ALLOW
    assert policy.evaluate("edit", "vendor/a.py").action is Action.DENY


def test_deny_beats_allow_at_equal_specificity_regardless_of_order():
    allow_then_deny = PermissionPolicy(
        rules=[Rule(Tool.EDIT, "src/**", Action.ALLOW), Rule(Tool.EDIT, "src/**", Action.DENY)]
    )
    deny_then_allow = PermissionPolicy(
        rules=[Rule(Tool.EDIT, "src/**", Action.DENY), Rule(Tool.EDIT, "src/**", Action.ALLOW)]
    )

    assert allow_then_deny.evaluate("edit", "src/a.py").action is Action.DENY
    assert deny_then_allow.evaluate("edit", "src/a.py").action is Action.DENY


def test_no_match_falls_back_to_default_ask():
    policy = PermissionPolicy(rules=[Rule(Tool.EDIT, "src/**", Action.ALLOW)])

    verdict = policy.evaluate("edit", "other/a.py")

    assert verdict.action is Action.ASK
    assert verdict.needs_approval is True
    assert "no rule matches" in verdict.reason


def test_default_can_be_deny():
    policy = PermissionPolicy(rules=[], default=Action.DENY)

    assert policy.evaluate("read", "x").action is Action.DENY


# ---------------------------------------------------------------------------
# evaluation surface
# ---------------------------------------------------------------------------


def test_require_raises_on_deny_only():
    policy = PermissionPolicy(rules=[Rule(Tool.EDIT, "vendor/**", Action.DENY)], default=Action.ALLOW)

    assert policy.require("edit", "src/a.py").allowed is True
    with pytest.raises(PermissionDenied, match="vendor"):
        policy.require("edit", "vendor/a.py")


def test_verdict_wire_shape():
    policy = PermissionPolicy(rules=[Rule(Tool.EDIT, "src/**", Action.ALLOW, "source")])
    payload = policy.evaluate("edit", "src/a.py").wire()

    assert payload["action"] == "allow"
    assert payload["allowed"] is True
    assert payload["rule"]["pattern"] == "src/**"
    assert payload["reason"] == "source"


def test_policy_from_config_accepts_dicts():
    policy = PermissionPolicy.from_config(
        [{"tool": "edit", "pattern": "vendor/**", "action": "deny", "reason": "vendored"}]
    )

    assert policy.evaluate("edit", "vendor/x.py").action is Action.DENY


def test_policy_from_config_rejects_non_objects():
    with pytest.raises(ValueError, match="must be an object"):
        PermissionPolicy.from_config(["edit vendor/** deny"])


def test_with_rules_returns_a_copy():
    base = policy_for(PermissionLevel.READ_ONLY)
    extended = base.with_rules(Rule(Tool.EDIT, "src/**", Action.ALLOW))

    assert len(extended.rules) == len(base.rules) + 1
    assert extended.evaluate("edit", "src/a.py").action is Action.ALLOW


# ---------------------------------------------------------------------------
# the four presets
# ---------------------------------------------------------------------------


def test_read_only_denies_edits():
    policy = policy_for(PermissionLevel.READ_ONLY)

    assert policy.evaluate("edit", "src/a.py").action is Action.DENY
    assert policy.evaluate("read", "src/a.py").action is Action.ALLOW


def test_controlled_edit_asks_for_edits_and_denies_builds():
    policy = policy_for(PermissionLevel.CONTROLLED_EDIT)

    assert policy.evaluate("edit", "src/a.py").action is Action.ASK
    assert policy.evaluate("command", "pytest -q").action is Action.ASK


def test_build_and_test_allows_build_commands():
    policy = policy_for(PermissionLevel.BUILD_AND_TEST)

    assert policy.evaluate("command", "pytest -q").action is Action.ALLOW
    assert policy.evaluate("command", "cargo test").action is Action.ALLOW


@pytest.mark.parametrize("level", list(PermissionLevel))
def test_every_level_denies_destructive_commands(level):
    """"Full" widens what source you may touch, never whether the sandbox holds."""
    policy = policy_for(level)

    for command in ("rm -rf /", "git push origin main", "git reset --hard"):
        assert policy.evaluate("command", command).action is Action.DENY, (level, command)


@pytest.mark.parametrize("level", list(PermissionLevel))
def test_every_level_denies_generated_paths(level):
    policy = policy_for(level)

    for path in ("node_modules/x/index.js", ".git/config", "dist/bundle.js"):
        assert policy.evaluate("edit", path).action is Action.DENY, (level, path)


def test_full_development_allows_any_source_edit():
    policy = policy_for(PermissionLevel.FULL_DEVELOPMENT)

    assert policy.evaluate("edit", "src/deep/a.py").action is Action.ALLOW


def test_verdict_is_frozen():
    verdict = Verdict(action=Action.ALLOW, tool="edit", target="x")

    with pytest.raises(Exception):
        verdict.action = Action.DENY  # type: ignore[misc]
