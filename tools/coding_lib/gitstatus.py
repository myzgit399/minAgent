"""Structured git status, ported from ``xai-gix-status``.

The Rust crate caps gix's produce-worker pool because a tight ``RLIMIT_NPROC``
turns ``spawn_scoped`` into a process abort.  There is no thread pool here — the
worker budget becomes the **subprocess** budget — but the two behaviours worth
keeping are the same:

* an explicit, capped thread count (``GROK_GIX_STATUS_THREADS``, default
  ``min(cores, 8)``, never 0), and
* a status read that degrades to "unknown" instead of raising, so a repo in a
  strange state never breaks a task.
"""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

#: Past 8 workers a status scan gains no speed, only spawn pressure.
HARD_CAP = 8
ENV_THREADS = "GROK_GIX_STATUS_THREADS"
DEFAULT_TIMEOUT = 30.0


class EntryKind(str, Enum):
    """Porcelain v2 entry types."""

    ORDINARY = "ordinary"
    RENAMED = "renamed"
    UNMERGED = "unmerged"
    UNTRACKED = "untracked"
    IGNORED = "ignored"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class StatusEntry:
    """One path's state.  ``x`` is the index side, ``y`` the worktree side."""

    path: str
    x: str = "."
    y: str = "."
    kind: EntryKind = EntryKind.ORDINARY
    original_path: str = ""

    @property
    def staged(self) -> bool:
        return self.x not in {".", "?", "!"}

    @property
    def unstaged(self) -> bool:
        return self.y not in {".", "?"}

    @property
    def untracked(self) -> bool:
        return self.kind is EntryKind.UNTRACKED

    @property
    def conflicted(self) -> bool:
        return self.kind is EntryKind.UNMERGED

    def wire(self) -> dict:
        return {
            "path": self.path,
            "original_path": self.original_path,
            "x": self.x,
            "y": self.y,
            "kind": self.kind.value,
            "staged": self.staged,
            "unstaged": self.unstaged,
            "untracked": self.untracked,
            "conflicted": self.conflicted,
        }


@dataclass
class StatusReport:
    """Whole-repo status."""

    ok: bool = False
    branch: str = ""
    upstream: str = ""
    ahead: int = 0
    behind: int = 0
    entries: List[StatusEntry] = field(default_factory=list)
    error: str = ""

    @property
    def dirty(self) -> bool:
        return any(not entry.untracked for entry in self.entries)

    def by_path(self) -> dict:
        return {entry.path: entry for entry in self.entries}

    def wire(self) -> dict:
        return {
            "ok": self.ok,
            "branch": self.branch,
            "upstream": self.upstream,
            "ahead": self.ahead,
            "behind": self.behind,
            "dirty": self.dirty,
            "count": len(self.entries),
            "entries": [entry.wire() for entry in self.entries],
            "error": self.error,
        }


def compute_thread_limit(
    cores: int, *, soft_nproc: Optional[int] = None, threads_used: int = 0
) -> int:
    """Produce-worker budget, always ``>= 1``.

    Mirrors :func:`xai_gix_status::compute_gix_status_thread_limit_from`:
    capped at :data:`HARD_CAP`, and dropped to 1 when the process is within two
    spawns of its soft limit.
    """
    limit = max(1, min(max(1, cores), HARD_CAP))
    if soft_nproc is not None:
        headroom = soft_nproc - threads_used - 2
        if headroom < 2:
            return 1
        limit = min(limit, headroom)
    return max(1, limit)


def _resolve_thread_limit() -> int:
    raw = os.environ.get(ENV_THREADS, "").strip()
    if raw.isdigit() and int(raw) >= 1:
        return min(int(raw), HARD_CAP)
    cores = os.cpu_count() or 1
    soft: Optional[int] = None
    try:
        import resource  # POSIX only

        soft = int(resource.getrlimit(resource.RLIMIT_NPROC)[0])
        if soft <= 0:
            soft = None
    except (ImportError, ValueError, OSError):
        soft = None
    return compute_thread_limit(cores, soft_nproc=soft)


def _git(root: Path, *args: str, timeout: float = DEFAULT_TIMEOUT) -> Tuple[int, str, str]:
    """Run git; returns ``(exit_code, stdout, stderr)`` without raising."""
    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            env={**os.environ, "GIT_OPTIONAL_LOCKS": "0"},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, "", f"{type(exc).__name__}: {exc}"
    return completed.returncode, completed.stdout, completed.stderr


def is_git_repo(root: str | os.PathLike[str]) -> bool:
    path = Path(root).expanduser()
    if not path.is_dir():
        return False
    code, _out, _err = _git(path, "rev-parse", "--git-dir", timeout=10)
    return code == 0


def _parse_entry(line: str) -> Optional[StatusEntry]:
    """Parse one porcelain-v2 line; unknown shapes are skipped, never fatal."""
    if line.startswith("1 "):
        parts = line.split(" ", 8)
        if len(parts) < 9:
            return None
        xy, path = parts[1], parts[8]
        return StatusEntry(path=path, x=xy[0], y=xy[1], kind=EntryKind.ORDINARY)

    if line.startswith("2 "):
        parts = line.split(" ", 9)
        if len(parts) < 10:
            return None
        xy, path, original = parts[1], parts[9].split("\t")[0], ""
        if "\t" in parts[9]:
            path, original = parts[9].split("\t", 1)
        return StatusEntry(
            path=path, x=xy[0], y=xy[1], kind=EntryKind.RENAMED, original_path=original
        )

    if line.startswith("u "):
        parts = line.split(" ", 10)
        if len(parts) < 11:
            return None
        xy, path = parts[1], parts[10]
        return StatusEntry(path=path, x=xy[0], y=xy[1], kind=EntryKind.UNMERGED)

    if line.startswith("? "):
        return StatusEntry(path=line[2:], x="?", y="?", kind=EntryKind.UNTRACKED)

    if line.startswith("! "):
        return StatusEntry(path=line[2:], x="!", y="!", kind=EntryKind.IGNORED)

    return None


def _parse_branch(report: StatusReport, line: str) -> None:
    """``# branch.oid <sha>`` / ``# branch.head <name>`` / ``# branch.ab +N -M``."""
    if not line.startswith("# "):
        return
    payload = line[2:].strip()
    if payload.startswith("branch.head "):
        head = payload[len("branch.head ") :].strip()
        report.branch = "" if head == "(detached)" else head
    elif payload.startswith("branch.upstream "):
        report.upstream = payload[len("branch.upstream ") :].strip()
    elif payload.startswith("branch.ab "):
        parts = payload[len("branch.ab ") :].split()
        for part in parts:
            if part.startswith("+") and part[1:].isdigit():
                report.ahead = int(part[1:])
            elif part.startswith("-") and part[1:].isdigit():
                report.behind = int(part[1:])


def status(root: str | os.PathLike[str], *, timeout: float = DEFAULT_TIMEOUT) -> StatusReport:
    """Structured ``git status`` for *root*; ``ok=False`` when it is not a repo.

    ``--untracked-files=normal`` (not ``all``) because a build directory with
    50k untracked files is not information.
    """
    report = StatusReport()
    path = Path(root).expanduser()
    if not path.is_dir():
        report.error = f"not a directory: {root}"
        return report

    code, stdout, stderr = _git(
        path, "status", "--porcelain=v2", "--branch", "--untracked-files=normal", timeout=timeout
    )
    if code != 0:
        report.error = (stderr or "git status failed").strip().splitlines()[0]
        return report

    report.ok = True
    for line in stdout.splitlines():
        if line.startswith("#"):
            _parse_branch(report, line)
            continue
        entry = _parse_entry(line)
        if entry is not None:
            report.entries.append(entry)
    return report


def changed_paths(root: str | os.PathLike[str], *, include_untracked: bool = True) -> List[str]:
    """Paths git considers changed — the review scope for a diff (PAF §7.1 D)."""
    report = status(root)
    if not report.ok:
        return []
    return [
        entry.path
        for entry in report.entries
        if include_untracked or not entry.untracked
    ]


def diff_stat(root: str | os.PathLike[str]) -> dict:
    """``{files, insertions, deletions}`` from ``git diff --numstat`` (+ staged)."""
    path = Path(root).expanduser()
    totals = {"files": 0, "insertions": 0, "deletions": 0}
    for args in (("diff", "--numstat"), ("diff", "--numstat", "--cached")):
        code, stdout, _stderr = _git(path, *args)
        if code != 0:
            continue
        for line in stdout.splitlines():
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            totals["files"] += 1
            if parts[0].isdigit():
                totals["insertions"] += int(parts[0])
            if parts[1].isdigit():
                totals["deletions"] += int(parts[1])
    return totals


def thread_limit() -> int:
    """The budget a caller should size its git fan-out to."""
    return _resolve_thread_limit()


__all__ = [
    "DEFAULT_TIMEOUT",
    "ENV_THREADS",
    "EntryKind",
    "HARD_CAP",
    "StatusEntry",
    "StatusReport",
    "changed_paths",
    "compute_thread_limit",
    "diff_stat",
    "is_git_repo",
    "status",
    "thread_limit",
]
