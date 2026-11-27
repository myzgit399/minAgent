"""Sandboxed command execution: allowlist, scrubbed env, bounded output."""

from __future__ import annotations

import asyncio
import sys

import pytest

from engines.CodingEngine.permissions import Action, PermissionPolicy, Rule, Tool, policy_for
from engines.CodingEngine.sandbox import (
    PolicyRunner,
    SandboxRunner,
    SandboxViolation,
    scrub_environment,
)
from engines.protocol.models import PermissionLevel


def _runner(root, **kwargs) -> SandboxRunner:
    return SandboxRunner(root, **kwargs)


def _python(code: str) -> list[str]:
    return [sys.executable, "-c", code]


# ---------------------------------------------------------------------------
# environment scrubbing
# ---------------------------------------------------------------------------


def test_credentials_are_dropped():
    env = scrub_environment(
        {
            "PATH": "/usr/bin",
            "DEEPSEEK_API_KEY": "sk-secret",
            "GITHUB_TOKEN": "ghp_secret",
            "DB_PASSWORD": "hunter2",
            "AWS_ACCESS_KEY_ID": "AKIA",
            "MY_SESSION_COOKIE": "abc",
            "HOME": "/home/u",
        }
    )

    assert env["PATH"] == "/usr/bin"
    assert env["HOME"] == "/home/u"
    for leaked in ("DEEPSEEK_API_KEY", "GITHUB_TOKEN", "DB_PASSWORD", "AWS_ACCESS_KEY_ID", "MY_SESSION_COOKIE"):
        assert leaked not in env


def test_unknown_variables_are_dropped_even_when_harmless():
    env = scrub_environment({"PATH": "/x", "SOME_PROJECT_VAR": "value"})

    assert "SOME_PROJECT_VAR" not in env
    assert env["PATH"] == "/x"


def test_build_droppings_are_forced_off():
    env = scrub_environment({"PATH": "/x"})

    assert env["PYTHONDONTWRITEBYTECODE"] == "1"
    assert "no:cacheprovider" in env["PYTEST_ADDOPTS"]


# ---------------------------------------------------------------------------
# policy gate
# ---------------------------------------------------------------------------


def test_denied_command_never_spawns(tmp_path):
    policy = PermissionPolicy(rules=[Rule(Tool.COMMAND, "rm", Action.DENY)], default=Action.ALLOW)
    runner = _runner(tmp_path, policy=policy)

    result = asyncio.run(runner.run(["rm", "-rf", str(tmp_path)], str(tmp_path)))

    assert result.exit_code == 126
    assert "not permitted" in result.stderr
    assert result.sandboxed is True
    assert tmp_path.exists()  # nothing was deleted


def test_ask_is_treated_as_refusal_until_approved(tmp_path):
    policy = PermissionPolicy(rules=[], default=Action.ASK)
    runner = _runner(tmp_path, policy=policy)

    result = asyncio.run(runner.run(_python("print(1)"), str(tmp_path)))

    assert result.exit_code == 126
    assert "ask" in result.stderr


def test_allowed_command_runs_and_reports(tmp_path):
    policy = policy_for(PermissionLevel.BUILD_AND_TEST)
    policy = policy.with_rules(Rule(Tool.COMMAND, sys.executable, Action.ALLOW))
    runner = _runner(tmp_path, policy=policy)

    result = asyncio.run(runner.run(_python("print('hi')"), str(tmp_path)))

    assert result.exit_code == 0
    assert "hi" in result.stdout
    assert result.sandboxed is True
    assert result.network_isolated is False  # honest: no bwrap here


# ---------------------------------------------------------------------------
# confinement
# ---------------------------------------------------------------------------


def test_cwd_outside_the_project_is_refused(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    policy = PermissionPolicy(rules=[Rule(Tool.COMMAND, sys.executable, Action.ALLOW)], default=Action.ALLOW)
    runner = _runner(project, policy=policy)

    with pytest.raises(SandboxViolation, match="outside the project"):
        runner.check(_python("print(1)"), str(outside))


def test_relative_cwd_resolves_inside_the_project(tmp_path):
    (tmp_path / "src").mkdir()
    policy = PermissionPolicy(rules=[Rule(Tool.COMMAND, sys.executable, Action.ALLOW)], default=Action.ALLOW)
    runner = _runner(tmp_path, policy=policy)

    working_dir, _isolated = runner.check(_python("print(1)"), "src")

    assert working_dir == (tmp_path / "src").resolve()


def test_empty_command_is_refused(tmp_path):
    with pytest.raises(SandboxViolation, match="empty command"):
        _runner(tmp_path).check([], "")


# ---------------------------------------------------------------------------
# bounds
# ---------------------------------------------------------------------------


def test_output_is_capped(tmp_path):
    policy = PermissionPolicy(rules=[Rule(Tool.COMMAND, sys.executable, Action.ALLOW)], default=Action.ALLOW)
    runner = _runner(tmp_path, policy=policy, max_output_chars=50)

    result = asyncio.run(runner.run(_python("print('x' * 500)"), str(tmp_path)))

    assert result.exit_code == 0
    assert len(result.stdout) < 200
    assert "truncated" in result.stdout


def test_timeout_kills_the_process(tmp_path):
    policy = PermissionPolicy(rules=[Rule(Tool.COMMAND, sys.executable, Action.ALLOW)], default=Action.ALLOW)
    runner = _runner(tmp_path, policy=policy)

    result = asyncio.run(runner.run(_python("import time; time.sleep(30)"), str(tmp_path), timeout=0.3))

    assert result.timed_out is True
    assert result.exit_code == 124


# ---------------------------------------------------------------------------
# PolicyRunner: the composable decorator
# ---------------------------------------------------------------------------


def test_policy_runner_short_circuits_without_calling_inner(tmp_path):
    class Boom:
        calls = 0

        async def run(self, *_args, **_kwargs):
            Boom.calls += 1
            raise AssertionError("inner runner must not be called")

    policy = PermissionPolicy(rules=[Rule(Tool.COMMAND, "rm", Action.DENY)], default=Action.ALLOW)
    runner = PolicyRunner(Boom(), policy)

    result = asyncio.run(runner.run(["rm", "-rf", "/"], str(tmp_path)))

    assert result.exit_code == 126
    assert Boom.calls == 0


def test_policy_runner_delegates_when_allowed(tmp_path):
    class Echo:
        async def run(self, command, cwd, *, timeout=300.0):
            from engines.CodingEngine.models import CommandResult

            return CommandResult(command=list(command), cwd=cwd, exit_code=0, stdout="ok")

    policy = PermissionPolicy(rules=[Rule(Tool.COMMAND, "pytest", Action.ALLOW)], default=Action.DENY)
    runner = PolicyRunner(Echo(), policy)

    result = asyncio.run(runner.run(["pytest", "-q"], str(tmp_path)))

    assert result.exit_code == 0
    assert result.stdout == "ok"
