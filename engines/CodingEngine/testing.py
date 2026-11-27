"""Build & Test (PAF §7.1 E).

Commands are **derived from the analysed manifests and allowlisted** — the
engine never accepts a shell string from a model or a client and runs it.  That
is the whole safety story: an objective cannot smuggle ``curl | sh`` into the
build step because only ``python -m pytest``-shaped argv lists are constructible.

The runner is injectable so tests exercise the engine without spawning
compilers.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
import time
from typing import Dict, List, Optional, Protocol, Sequence, runtime_checkable

from engines.CodingEngine.models import Analysis, CommandResult, TestReport


@runtime_checkable
class CommandRunner(Protocol):
    """Executes one argv list.  Implementations must not use a shell."""

    async def run(self, command: Sequence[str], cwd: str, *, timeout: float = 300.0) -> CommandResult:
        """Run *command* in *cwd* and return its outcome."""


class SubprocessRunner:
    """Real runner.  ``argv`` only — no shell, ever."""

    async def run(self, command: Sequence[str], cwd: str, *, timeout: float = 300.0) -> CommandResult:
        started = time.monotonic()
        # A coding task must not leave build droppings in the user's tree:
        # no __pycache__ and no .pytest_cache from a verification run.
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1", "PYTEST_ADDOPTS": "-p no:cacheprovider"}
        try:
            process = await asyncio.create_subprocess_exec(
                *command,
                cwd=cwd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
        except (OSError, ValueError) as exc:
            return CommandResult(
                command=list(command),
                cwd=cwd,
                exit_code=127,
                stderr=f"{type(exc).__name__}: {exc}",
                duration_ms=int((time.monotonic() - started) * 1000),
            )

        try:
            stdout, stderr = await asyncio.wait_for(process.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            return CommandResult(
                command=list(command),
                cwd=cwd,
                exit_code=-1,
                stderr=f"timed out after {timeout:.0f}s",
                duration_ms=int((time.monotonic() - started) * 1000),
                timed_out=True,
            )

        return CommandResult(
            command=list(command),
            cwd=cwd,
            exit_code=process.returncode or 0,
            stdout=stdout.decode("utf-8", "replace"),
            stderr=stderr.decode("utf-8", "replace"),
            duration_ms=int((time.monotonic() - started) * 1000),
        )


#: ``ecosystem -> (build argv, test argv)``.  ``None`` means "no such step".
#: All argv, never a shell string: see the module docstring.
_COMMANDS: dict[str, tuple[Optional[List[str]], Optional[List[str]]]] = {
    "python": (None, [sys.executable, "-m", "pytest", "-q"]),
    "node": (None, ["npm", "test", "--silent"]),
    "rust": ([ "cargo", "check", "--quiet"], ["cargo", "test", "--quiet"]),
}


def _ecosystems(analysis: Analysis) -> List[str]:
    found: List[str] = []
    for group in analysis.dependencies:
        if group.ecosystem and group.ecosystem not in found:
            found.append(group.ecosystem)
    return found


def plan_commands(analysis: Analysis) -> tuple[Optional[List[str]], Optional[List[str]]]:
    """``(build, test)`` argv for the project, or ``None`` per step.

    A Python project without a ``tests`` directory gets no test command: running
    pytest on an empty tree reports a misleading failure.
    """
    ecosystems = _ecosystems(analysis)
    build: Optional[List[str]] = None
    test: Optional[List[str]] = None

    for ecosystem in ecosystems:
        build_argv, test_argv = _COMMANDS.get(ecosystem, (None, None))
        build = build or (list(build_argv) if build_argv else None)
        if test_argv and analysis.test_dirs:
            test = test or list(test_argv)

    if build and not shutil.which(build[0]):
        build = None
    if test and not shutil.which(test[0]):
        test = None
    return build, test


#: Extra independent checks per ecosystem, beyond the single test command.
#: ``(name, argv)`` — run concurrently once the build passes.
_CHECKS: Dict[str, tuple[tuple[str, List[str]], ...]] = {
    "python": (
        ("test", ["python", "-m", "pytest", "-q"]),
        ("lint", ["ruff", "check", "."]),
        ("types", ["mypy", "."]),
    ),
    "node": (
        ("test", ["npm", "test"]),
        ("lint", ["npm", "run", "lint"]),
    ),
    "rust": (
        ("test", ["cargo", "test", "--quiet"]),
        ("lint", ["cargo", "clippy", "--quiet"]),
    ),
    "go": (
        ("test", ["go", "test", "./..."]),
        ("vet", ["go", "vet", "./..."]),
    ),
}


def plan_checks(analysis: Analysis) -> List[tuple[str, List[str]]]:
    """Independent check commands for the project, in ecosystem order.

    Only commands whose binary is on ``PATH`` are returned: reporting "ruff
    failed" because ruff is not installed is noise, and the caller cannot tell
    noise from a real failure.
    """
    if not analysis.test_dirs and not any(
        group.ecosystem in {"node", "rust", "go"} for group in analysis.dependencies
    ):
        return []

    checks: List[tuple[str, List[str]]] = []
    seen: set[str] = set()
    for ecosystem in _ecosystems(analysis):
        for name, argv in _CHECKS.get(ecosystem, ()):
            if name in seen or not shutil.which(argv[0]):
                continue
            seen.add(name)
            checks.append((name, list(argv)))
    return checks


async def run_checks(
    analysis: Analysis,
    runner: CommandRunner,
    *,
    timeout: float = 300.0,
    max_concurrency: int = 4,
) -> TestReport:
    """Build first (it gates), then fan the independent checks out.

    ``test``, ``lint`` and ``types`` do not depend on each other, so running
    them sequentially wastes the wall clock of the slowest.  The build still
    gates everything — a broken build makes every check meaningless.
    """
    from engines.CodingEngine.parallel import run_parallel

    build, _test = plan_commands(analysis)
    report = TestReport()

    if build is not None:
        result = await runner.run(build, analysis.root, timeout=timeout)
        report.commands.append(result)
        if result.ok:
            report.passed += 1
        else:
            report.failed += 1
            detail = (result.stderr or result.stdout or "").strip().splitlines()
            report.errors.append(f"build: {detail[0] if detail else 'exit ' + str(result.exit_code)}")
            return report  # a broken build makes every check meaningless

    checks = plan_checks(analysis)
    if not checks:
        return report

    outcomes = await run_parallel(
        [(name, runner.run(argv, analysis.root, timeout=timeout)) for name, argv in checks],
        max_concurrency=max_concurrency,
        timeout=timeout,
    )
    for (name, _argv), outcome in zip(checks, outcomes):
        if outcome.timed_out:
            report.failed += 1
            report.errors.append(f"{name}: timed out after {timeout}s")
            continue
        if not outcome.ok:
            report.failed += 1
            report.errors.append(f"{name}: {outcome.error}")
            continue
        report.commands.append(outcome.result)
        report.passed += 1

    return report


async def run_build_and_test(
    analysis: Analysis,
    runner: CommandRunner,
    *,
    timeout: float = 300.0,
    include_build: bool = True,
    parallel: bool = False,
    max_concurrency: int = 4,
) -> TestReport:
    """Run the derived build then test commands (PAF §7.1 E).

    ``parallel=True`` additionally fans out lint/type/vet — see
    :func:`run_checks`.  The default stays sequential so a caller that depends
    on command ordering is unaffected.
    """
    if parallel:
        return await run_checks(
            analysis, runner, timeout=timeout, max_concurrency=max_concurrency
        )

    build, test = plan_commands(analysis)
    report = TestReport()

    for step, command in (("build", build), ("test", test)):
        if command is None:
            continue
        if step == "build" and not include_build:
            continue
        result = await runner.run(command, analysis.root, timeout=timeout)
        report.commands.append(result)
        if result.ok:
            report.passed += 1
        else:
            report.failed += 1
            detail = (result.stderr or result.stdout or "").strip().splitlines()
            report.errors.append(f"{step}: {detail[0] if detail else 'exit ' + str(result.exit_code)}")
            # A broken build makes the test run meaningless.
            break

    return report


__all__ = [
    "CommandRunner",
    "SubprocessRunner",
    "plan_checks",
    "plan_commands",
    "run_build_and_test",
    "run_checks",
]
