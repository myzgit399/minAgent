"""Automation Engine — allowlisted command workflows (PAF §13 Phase 5).

The second non-coding engine, and the one that proves the permission model is
load-bearing: a task can only run commands whose *program* appears in the
engine's allowlist, so ``rm -rf /`` is unreachable no matter what the objective
or the context says.  ``FULL_DEVELOPMENT`` raises the ceiling, it never removes
the allowlist.

Arguments are passed as an argv list — there is no shell, so a model-supplied
``;`` or ``&&`` cannot chain a second command.
"""

from __future__ import annotations

import json
import logging
from typing import List, Optional, Sequence

from engines.CodingEngine.models import CommandResult
from engines.CodingEngine.testing import CommandRunner, SubprocessRunner
from engines.protocol.models import (
    Artifact,
    ArtifactKind,
    EngineCapability,
    EngineContext,
    EngineInfo,
    EngineResult,
    EventType,
    PermissionLevel,
    TaskState,
    permission_at_least,
)
from engines.runtime.control import ControlHandle, Emitter

logger = logging.getLogger(__name__)

VERSION = "0.1.0"

#: Default program allowlist.  Deliberately narrow: extending it is an explicit
#: operator decision, not something a task can negotiate.
DEFAULT_ALLOWLIST = ("git", "python", "python3", "npm", "node", "cargo", "echo")


class CommandNotAllowed(PermissionError):
    """Raised when a task requests a program outside the allowlist."""


#: Windows resolves ``git`` to ``git.exe``; both name the same program.
_EXECUTABLE_SUFFIXES = (".exe", ".cmd", ".bat", ".ps1", ".com")


def _program(command: Sequence[str]) -> str:
    """Basename of the program, lowercased and without the Windows extension."""
    name = str(command[0]).rsplit("/", 1)[-1].rsplit("\\", 1)[-1].lower()
    for suffix in _EXECUTABLE_SUFFIXES:
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


class AutomationEngine:
    """Run a sequence of allowlisted commands, reporting each outcome."""

    info = EngineInfo(
        engine_id="automation",
        name="Automation Engine",
        version=VERSION,
        capabilities=[EngineCapability.AUTOMATION],
        description="Run allowlisted command workflows with a full log.",
    )

    def __init__(
        self,
        *,
        runner: Optional[CommandRunner] = None,
        allowlist: Sequence[str] = DEFAULT_ALLOWLIST,
    ) -> None:
        self._runner: CommandRunner = runner or SubprocessRunner()
        self._allowlist = tuple(str(item).lower() for item in allowlist)

    # -- validation ------------------------------------------------------
    def check(self, commands: Sequence[Sequence[str]]) -> None:
        """Raise :class:`CommandNotAllowed` for the first program off the list."""
        for command in commands:
            if not command:
                raise CommandNotAllowed("empty command")
            program = _program(command)
            if program not in self._allowlist:
                raise CommandNotAllowed(
                    f"program {program!r} is not allowlisted (allowed: {', '.join(self._allowlist)})"
                )

    # -- run -------------------------------------------------------------
    async def run(
        self, context: EngineContext, emit: Emitter, control: ControlHandle
    ) -> EngineResult:
        raw_commands = context.options.get("commands") or []
        commands: List[List[str]] = []
        for entry in raw_commands:
            if isinstance(entry, str):
                commands.append(entry.split())
            elif isinstance(entry, (list, tuple)):
                commands.append([str(part) for part in entry])
            else:
                return EngineResult(
                    state=TaskState.FAILED,
                    summary="invalid command entry",
                    error={"code": "invalid_request", "message": f"unsupported command entry: {entry!r}"},
                )

        if not commands:
            return EngineResult(
                state=TaskState.FAILED,
                summary="no commands requested",
                error={"code": "invalid_request", "message": "options.commands is empty"},
            )

        if not permission_at_least(context.permissions, PermissionLevel.BUILD_AND_TEST):
            return EngineResult(
                state=TaskState.FAILED,
                summary="command execution requires build_and_test permission",
                error={
                    "code": "permission_denied",
                    "message": f"permission {context.permissions.value} cannot run commands",
                },
            )

        try:
            self.check(commands)
        except CommandNotAllowed as exc:
            return EngineResult(
                state=TaskState.FAILED,
                summary="command refused",
                error={"code": "permission_denied", "message": str(exc)},
            )

        cwd = context.project.path or context.options.get("cwd") or "."
        timeout = float(context.options.get("timeout_seconds") or 300.0)
        results: List[CommandResult] = []

        for index, command in enumerate(commands, start=1):
            await control.checkpoint()
            await emit.progress(
                f"running {index}/{len(commands)}: {' '.join(command)}", phase="automation", index=index
            )
            result = await self._runner.run(command, cwd, timeout=timeout)
            results.append(result)

            if not result.ok:
                await self._write_log(context, emit, results)
                return EngineResult(
                    state=TaskState.FAILED,
                    summary=f"command {index} failed (exit {result.exit_code})",
                    data={"commands": [item.model_dump(mode="json") for item in results]},
                    error={
                        "code": "engine_error",
                        "message": (result.stderr or result.stdout or "command failed").strip()[:2000],
                    },
                )

        await self._write_log(context, emit, results)
        return EngineResult(
            state=TaskState.COMPLETED,
            summary=f"{len(results)} command(s) succeeded",
            data={"commands": [item.model_dump(mode="json") for item in results]},
        )

    async def _write_log(
        self, context: EngineContext, emit: Emitter, results: Sequence[CommandResult]
    ) -> None:
        lines: List[str] = []
        for result in results:
            lines.append(f"$ {' '.join(result.command)}")
            lines.append(f"(exit {result.exit_code}, {result.duration_ms}ms, cwd {result.cwd})")
            if result.stdout:
                lines.append(result.stdout.rstrip())
            if result.stderr:
                lines.append(result.stderr.rstrip())
            lines.append("")

        await emit.artifact(
            Artifact(
                task_id=context.task_id,
                kind=ArtifactKind.LOG,
                media_type="text/plain",
                title="Automation log",
                content="\n".join(lines),
                metadata={"commands": [result.command for result in results]},
            )
        )
        await emit.emit(
            EventType.ARTIFACT_UPDATED,
            status=TaskState.RUNNING,
            data={"phase": "automation", "commands": len(results)},
        )


def log_summary(results: Sequence[CommandResult]) -> str:
    """One-line summary of a run, for a caller that only wants the gist."""
    return json.dumps(
        [{"command": result.command, "exit_code": result.exit_code} for result in results], ensure_ascii=False
    )


__all__ = ["AutomationEngine", "CommandNotAllowed", "DEFAULT_ALLOWLIST", "VERSION", "log_summary"]
