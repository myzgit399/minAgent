"""Sandboxed command execution for build & test (PAF §6.3, ported from ``xai-grok-sandbox``).

``SubprocessRunner`` runs whatever it is given, with the caller's whole
environment.  For a *verification* step that is too much authority: the command
comes from a manifest, the environment holds the user's API keys, and the
working directory may be anywhere.

:class:`SandboxRunner` keeps the same :class:`~engines.CodingEngine.testing.CommandRunner`
contract and adds four guarantees:

1. **Command allowlist** — a :class:`~engines.CodingEngine.permissions.PermissionPolicy`
   decides whether the argv may run at all.  Destructive commands are denied
   before a process is created.
2. **Directory confinement** — ``cwd`` must resolve inside the project root.
3. **Environment scrubbing** — only an allowlist of non-secret variables is
   inherited; anything that looks like a credential is dropped.  A test run
   cannot read ``DEEPSEEK_API_KEY``.
4. **Bounded output** — stdout/stderr are capped, so a runaway test suite cannot
   exhaust memory while its report is assembled.

On network isolation this module is deliberately honest: it reports
``network_isolated=False`` unless a real namespace sandbox (``bwrap``/``nono``)
is present, because claiming isolation that does not exist is worse than
reporting its absence.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Optional, Sequence

from engines.CodingEngine.models import CommandResult
from engines.CodingEngine.permissions import Action, PermissionPolicy, Tool, policy_for
from engines.protocol.models import PermissionLevel


class SandboxViolation(RuntimeError):
    """Raised when a command is refused before it runs."""


#: Variables a build needs.  Everything else is dropped.
_ENV_ALLOWLIST = frozenset(
    {
        "PATH",
        "PATHEXT",
        "HOME",
        "USERPROFILE",
        "HOMEDRIVE",
        "HOMEPATH",
        "APPDATA",
        "LOCALAPPDATA",
        "PROGRAMDATA",
        "SYSTEMROOT",
        "SYSTEMDRIVE",
        "WINDIR",
        "COMSPEC",
        "TEMP",
        "TMP",
        "TMPDIR",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TZ",
        "TERM",
        "SHELL",
        "VIRTUAL_ENV",
        "CONDA_PREFIX",
        "CONDA_DEFAULT_ENV",
        "NODE_ENV",
        "CI",
        "GITHUB_ACTIONS",
        "PYTHONDONTWRITEBYTECODE",
        "PYTHONHASHSEED",
        "PYTEST_ADDOPTS",
        "CARGO_TERM_COLOR",
        "RUST_BACKTRACE",
        "NO_COLOR",
    }
)

#: Substrings that mark a variable as a credential, whatever its name.
_SECRET_MARKERS = (
    "KEY",
    "TOKEN",
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "CREDENTIAL",
    "AUTH",
    "COOKIE",
    "SESSION",
    "PRIVATE",
    "APIKEY",
)

#: Build-time variables forced on, so a verification run leaves no droppings.
_FORCED_ENV = {
    "PYTHONDONTWRITEBYTECODE": "1",
    "PYTEST_ADDOPTS": "-p no:cacheprovider",
    "NO_COLOR": "1",
}

#: Per-stream cap.  A report does not need the millionth line of a failure.
DEFAULT_MAX_OUTPUT_CHARS = 200_000


def _is_secret(name: str) -> bool:
    upper = name.upper()
    return any(marker in upper for marker in _SECRET_MARKERS)


def scrub_environment(source: Optional[Dict[str, str]] = None) -> Dict[str, str]:
    """Only allowlisted, non-secret variables — plus the forced build ones."""
    source = dict(os.environ if source is None else source)
    env = {
        name: value
        for name, value in source.items()
        if name in _ENV_ALLOWLIST and not _is_secret(name)
    }
    env.update(_FORCED_ENV)
    return env


def _truncate(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit] + f"\n... [truncated {len(text) - limit} characters]", True


def _isolator() -> Optional[list[str]]:
    """A namespace wrapper prefix when one is genuinely available."""
    if os.name == "nt":
        return None
    for binary in ("bwrap", "nono"):
        path = shutil.which(binary)
        if path:
            if binary == "bwrap":
                return [path, "--unshare-net", "--die-with-parent", "--"]
            return [path, "--"]
    return None


@dataclass
class SandboxRunner:
    """A :class:`CommandRunner` that refuses more than it permits."""

    root: str | os.PathLike[str]
    policy: PermissionPolicy = field(default_factory=lambda: policy_for(PermissionLevel.BUILD_AND_TEST))
    max_output_chars: int = DEFAULT_MAX_OUTPUT_CHARS
    #: Inherit a caller-supplied environment (tests) instead of ``os.environ``.
    environ: Optional[Dict[str, str]] = None

    def __post_init__(self) -> None:
        self.root = Path(self.root).expanduser().resolve()

    # -- policy ----------------------------------------------------------
    def _resolve_cwd(self, cwd: str) -> Path:
        candidate = Path(cwd).expanduser()
        if not candidate.is_absolute():
            candidate = self.root / candidate
        candidate = candidate.resolve()
        try:
            candidate.relative_to(self.root)
        except ValueError as exc:
            raise SandboxViolation(f"refusing to run outside the project: {cwd}") from exc
        return candidate

    def check(self, command: Sequence[str], cwd: str = "") -> tuple[Path, bool]:
        """Validate *command*; returns ``(resolved_cwd, network_isolated)``.

        Raises :class:`SandboxViolation` when the command is denied.  Exposed so
        a caller can pre-flight without spawning.
        """
        if not command:
            raise SandboxViolation("refusing to run an empty command")
        target = " ".join(str(part) for part in command)
        verdict = self.policy.evaluate(Tool.COMMAND.value, target)
        if verdict.action is Action.DENY or verdict.action is Action.ASK:
            raise SandboxViolation(f"command not permitted ({verdict.action.value}): {target!r}")
        resolved = self._resolve_cwd(cwd or str(self.root))
        return resolved, _isolator() is not None

    # -- execution -------------------------------------------------------
    async def run(
        self, command: Sequence[str], cwd: str, *, timeout: float = 300.0
    ) -> CommandResult:
        started = time.monotonic()
        try:
            working_dir, network_isolated = self.check(command, cwd)
        except SandboxViolation as exc:
            return CommandResult(
                command=list(command),
                cwd=str(cwd),
                exit_code=126,
                stderr=f"{type(exc).__name__}: {exc}",
                duration_ms=int((time.monotonic() - started) * 1000),
                sandboxed=True,
            )

        argv = list(command)
        isolator = _isolator() if network_isolated else None
        if isolator:
            argv = [*isolator, *argv]

        env = scrub_environment(self.environ)
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(working_dir),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
            )
        except (OSError, ValueError) as exc:
            return CommandResult(
                command=list(command),
                cwd=str(working_dir),
                exit_code=127,
                stderr=f"{type(exc).__name__}: {exc}",
                duration_ms=int((time.monotonic() - started) * 1000),
                sandboxed=True,
                network_isolated=network_isolated,
            )

        timed_out = False
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                process.communicate(), timeout=timeout
            )
        except asyncio.TimeoutError:
            timed_out = True
            process.kill()
            stdout_bytes, stderr_bytes = await process.communicate()

        stdout, _ = _truncate(stdout_bytes.decode("utf-8", errors="replace"), self.max_output_chars)
        stderr, _ = _truncate(stderr_bytes.decode("utf-8", errors="replace"), self.max_output_chars)

        return CommandResult(
            command=list(command),
            cwd=str(working_dir),
            exit_code=124 if timed_out else (process.returncode or 0),
            stdout=stdout,
            stderr=stderr,
            duration_ms=int((time.monotonic() - started) * 1000),
            timed_out=timed_out,
            sandboxed=True,
            network_isolated=network_isolated,
        )


@dataclass
class PolicyRunner:
    """Wrap a runner so every command is vetted before it reaches the process.

    Composable: ``run_build_and_test`` derives its commands from the manifest,
    and this decorator is what turns "we hope they are safe" into "the policy
    said yes".  A denied command returns exit 126 with the reason, so the report
    explains itself instead of silently skipping.
    """

    inner: object
    policy: PermissionPolicy

    async def run(self, command: Sequence[str], cwd: str, *, timeout: float = 300.0) -> CommandResult:
        target = " ".join(str(part) for part in command)
        verdict = self.policy.evaluate(Tool.COMMAND.value, target)
        if verdict.action is not Action.ALLOW:
            return CommandResult(
                command=list(command),
                cwd=str(cwd),
                exit_code=126,
                stderr=f"command not permitted ({verdict.action.value}): {target!r} — {verdict.reason}",
                sandboxed=True,
            )
        return await self.inner.run(command, cwd, timeout=timeout)


__all__ = [
    "DEFAULT_MAX_OUTPUT_CHARS",
    "PolicyRunner",
    "SandboxRunner",
    "SandboxViolation",
    "scrub_environment",
]
