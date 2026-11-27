"""Git worktree isolation, ported from ``xai-fast-worktree``.

The Rust crate creates worktrees with ``git worktree add --no-checkout`` and then
clones the working files with CoW (BTRFS snapshots / APFS clonefile), which is
O(1) on supporting filesystems.  Python keeps the **protocol** and drops the
platform tricks:

1. ``git worktree add --no-checkout`` — instant metadata, no file copy yet.
2. A real ``git checkout`` in the new worktree (or a plain ``git worktree add``
   when step 1 is unsupported), which lands the files.
3. Optional dirty-file replication, so a task sees the user's uncommitted work.

Worktrees live **outside** the repository (``<repo>.paf-worktrees/<name>``) so
they never appear in the user's tree or in ``git status``.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator, List, Optional, Sequence, Tuple

from engines.CodingEngine.gitstatus import status as git_status

logger = logging.getLogger(__name__)

#: Directory suffix for worktrees, sibling of the repo (never inside it).
WORKTREE_DIR_SUFFIX = ".paf-worktrees"
DEFAULT_TIMEOUT = 120.0
_SLUG = re.compile(r"[^A-Za-z0-9._-]+")


class WorktreeError(RuntimeError):
    """Raised when a worktree cannot be created or removed."""


@dataclass(frozen=True)
class Worktree:
    """One isolated checkout."""

    path: str
    branch: str = ""
    base: str = ""
    commit: str = ""

    def wire(self) -> dict:
        return {"path": self.path, "branch": self.branch, "base": self.base, "commit": self.commit}


@dataclass
class WorktreeReport:
    """Outcome of :meth:`WorktreeManager.create`."""

    ok: bool
    worktree: Optional[Worktree] = None
    mode: str = "git"  # git | copy | none
    copied: List[str] = field(default_factory=list)
    error: str = ""

    def wire(self) -> dict:
        return {
            "ok": self.ok,
            "mode": self.mode,
            "worktree": self.worktree.wire() if self.worktree else None,
            "copied": list(self.copied),
            "error": self.error,
        }


def _run(repo: Path, *args: str, timeout: float = DEFAULT_TIMEOUT) -> Tuple[int, str, str]:
    try:
        completed = subprocess.run(
            ["git", *args],
            cwd=str(repo),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, "", f"{type(exc).__name__}: {exc}"
    return completed.returncode, completed.stdout, completed.stderr


def slugify(value: str) -> str:
    cleaned = _SLUG.sub("-", value.strip()).strip("-.")
    return cleaned or "worktree"


class WorktreeLockTimeout(WorktreeError):
    """Raised when another process holds the worktree lock too long."""


@contextmanager
def _lock_file(path: Path, *, timeout: float = 30.0) -> Iterator[None]:
    """Advisory exclusive lock on *path*.

    Two engines editing the same repository must not race on
    ``git worktree add`` — git's own metadata is not transactional across
    processes, and a lost race leaves a half-created worktree behind.  A lock
    file beside the worktrees serialises them.

    ``flock`` on POSIX, ``msvcrt.locking`` on Windows; both are advisory, which
    is exactly right here (cooperating engines, not a security boundary).
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+b")
    deadline = time.monotonic() + max(0.1, timeout)
    try:
        while True:
            try:
                if os.name == "nt":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                if time.monotonic() >= deadline:
                    raise WorktreeLockTimeout(f"timed out waiting for {path}") from exc
                time.sleep(0.05)
        yield
    finally:
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        handle.close()


class WorktreeManager:
    """Create, list and remove worktrees for one repository."""

    def __init__(self, repo: str | os.PathLike[str], *, parent: Optional[str | os.PathLike[str]] = None) -> None:
        self.repo = Path(repo).expanduser().resolve()
        self.parent = Path(parent).expanduser().resolve() if parent else self.repo.parent

    # -- paths -----------------------------------------------------------
    def worktree_path(self, name: str) -> Path:
        return self.parent / f"{self.repo.name}{WORKTREE_DIR_SUFFIX}" / slugify(name)

    def is_git_repo(self) -> bool:
        code, _out, _err = _run(self.repo, "rev-parse", "--git-dir", timeout=15)
        return code == 0

    # -- create ----------------------------------------------------------
    def create(
        self,
        name: str,
        *,
        base: str = "HEAD",
        branch: Optional[str] = None,
        copy_dirty: bool = True,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> WorktreeReport:
        """Create a worktree at ``<parent>/<repo>.paf-worktrees/<name>``.

        Falls back to a plain ``git worktree add`` when ``--no-checkout`` +
        ``checkout`` is unsupported, and reports the mode actually used so a
        caller can tell a metadata-only create from a full checkout.
        """
        if not self.is_git_repo():
            return WorktreeReport(ok=False, mode="none", error=f"not a git repository: {self.repo}")

        target = self.worktree_path(name)
        if target.exists():
            return WorktreeReport(ok=False, mode="none", error=f"worktree already exists: {target}")

        target.parent.mkdir(parents=True, exist_ok=True)
        branch_name = branch or f"paf/{slugify(name)}"
        commit = self._rev_parse(base) or ""

        # 1. Fast path: metadata only, then a real checkout.
        code, _out, err = _run(
            self.repo, "worktree", "add", "--no-checkout", "-b", branch_name, str(target), base, timeout=timeout
        )
        mode = "git"
        if code != 0:
            # 2. Fallback: a single add that also lands the files.
            code, _out, err = _run(
                self.repo, "worktree", "add", "-b", branch_name, str(target), base, timeout=timeout
            )
            mode = "copy"
            if code != 0:
                return WorktreeReport(ok=False, mode="none", error=(err or "git worktree add failed").strip())

        if mode == "git":
            checkout_code, _cout, checkout_err = _run(target, "checkout", "--quiet", base, timeout=timeout)
            if checkout_code != 0:
                self.remove(name)
                return WorktreeReport(
                    ok=False, mode="none", error=(checkout_err or "checkout failed in worktree").strip()
                )

        copied = self._copy_dirty(target) if copy_dirty else []
        worktree = Worktree(path=str(target), branch=branch_name, base=base, commit=commit)
        return WorktreeReport(ok=True, worktree=worktree, mode=mode, copied=copied)

    def _rev_parse(self, ref: str) -> Optional[str]:
        code, stdout, _err = _run(self.repo, "rev-parse", "--verify", ref, timeout=15)
        return stdout.strip() if code == 0 else None

    def _copy_dirty(self, target: Path) -> List[str]:
        """Copy the user's uncommitted (non-untracked) files into the worktree."""
        report = git_status(self.repo)
        if not report.ok:
            return []

        copied: List[str] = []
        for entry in report.entries:
            if entry.untracked or entry.conflicted:
                continue
            source = self.repo / entry.path
            destination = target / entry.path
            try:
                if not source.is_file():
                    continue
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
                copied.append(entry.path)
            except OSError as exc:  # a locked or vanished file must not fail the create
                logger.debug("worktree copy skipped %s: %s", entry.path, exc)
        return copied

    # -- list ------------------------------------------------------------
    def list(self) -> List[Worktree]:
        """Every worktree git knows about for this repository, excluding the main one."""
        code, stdout, _err = _run(self.repo, "worktree", "list", "--porcelain", timeout=30)
        if code != 0:
            return []

        worktrees: List[Worktree] = []
        current: dict[str, str] = {}
        for line in stdout.splitlines() + [""]:
            if not line.strip():
                path = current.get("worktree", "")
                if path and Path(path).resolve() != self.repo:
                    worktrees.append(
                        Worktree(
                            path=path,
                            branch=current.get("branch", "").replace("refs/heads/", ""),
                            commit=current.get("HEAD", ""),
                        )
                    )
                current = {}
                continue
            key, _, value = line.partition(" ")
            current[key] = value
        return worktrees

    # -- remove ----------------------------------------------------------
    def remove(self, name_or_path: str, *, force: bool = True) -> bool:
        """Remove a worktree and its branch; idempotent."""
        target = Path(name_or_path)
        if not target.is_absolute():
            target = self.worktree_path(name_or_path)
        if not target.exists():
            return False

        args = ["worktree", "remove", str(target)]
        if force:
            args.append("--force")
        code, _out, err = _run(self.repo, *args)
        if code != 0:
            logger.warning("worktree remove failed for %s: %s", target, err.strip())
            return False

        # Drop the directory git left behind (untracked files, .paf caches).
        shutil.rmtree(target, ignore_errors=True)
        branch = f"paf/{slugify(target.name)}"
        _run(self.repo, "branch", "-D", branch)
        return True

    # -- coordination ----------------------------------------------------
    @property
    def lock_path(self) -> Path:
        """Where the repository-wide worktree lock lives (outside the tree)."""
        return self.parent / f"{self.repo.name}{WORKTREE_DIR_SUFFIX}" / ".lock"

    def locked(self, *, timeout: float = 30.0) -> Iterator[None]:
        """Serialise worktree mutation for this repository."""
        return _lock_file(self.lock_path, timeout=timeout)

    # -- disk usage ------------------------------------------------------
    def usage(self, name: str) -> dict:
        """Bytes and file count under one worktree."""
        return self._usage_of(self.worktree_path(name))

    def total_usage(self) -> dict:
        """Aggregate usage of every worktree this manager owns."""
        root = self.parent / f"{self.repo.name}{WORKTREE_DIR_SUFFIX}"
        return self._usage_of(root)

    @staticmethod
    def _usage_of(root: Path) -> dict:
        files = 0
        size = 0
        if not root.exists():
            return {"path": str(root), "files": 0, "bytes": 0, "exists": False}
        for directory, _subdirs, names in os.walk(root, followlinks=False):
            for name in names:
                candidate = Path(directory) / name
                try:
                    stat = candidate.stat()
                except OSError:
                    continue
                files += 1
                size += stat.st_size
        return {"path": str(root), "files": files, "bytes": size, "exists": True}

    # -- garbage collection ----------------------------------------------
    def gc(self, *, max_age_seconds: float = 24 * 3600, dry_run: bool = False) -> dict:
        """Remove worktrees older than *max_age_seconds*.

        Age is the newest mtime inside the worktree (a long run keeps touching
        files), so an active task is never collected.  ``dry_run`` reports what
        would go without touching the disk.
        """
        root = self.parent / f"{self.repo.name}{WORKTREE_DIR_SUFFIX}"
        removed: List[str] = []
        kept: List[str] = []
        if not root.is_dir():
            return {"root": str(root), "removed": [], "kept": [], "dry_run": dry_run}

        now = time.time()
        with self.locked():
            for child in sorted(root.iterdir()):
                if not child.is_dir() or child.name == ".lock":
                    continue
                newest = 0.0
                for directory, _subdirs, names in os.walk(child):
                    for name in names:
                        try:
                            newest = max(newest, (Path(directory) / name).stat().st_mtime)
                        except OSError:
                            continue
                if newest and (now - newest) < max_age_seconds:
                    kept.append(child.name)
                    continue
                if not dry_run:
                    self.remove(child.name, force=True)
                removed.append(child.name)

            if not dry_run and removed:
                _run(self.repo, "worktree", "prune", timeout=DEFAULT_TIMEOUT)

        return {"root": str(root), "removed": removed, "kept": kept, "dry_run": dry_run}

    def cleanup(self) -> List[str]:
        """Prune worktrees whose directory is gone (mirrors ``cleanup_worktrees_in``)."""
        removed: List[str] = []
        for worktree in self.list():
            if not Path(worktree.path).exists():
                _run(self.repo, "worktree", "prune")
                removed.append(worktree.path)
        return removed


def with_worktree(repo: str | os.PathLike[str], name: str, **kwargs) -> WorktreeReport:
    """Convenience: create a worktree with default settings."""
    return WorktreeManager(repo).create(name, **kwargs)


__all__ = [
    "DEFAULT_TIMEOUT",
    "WORKTREE_DIR_SUFFIX",
    "Worktree",
    "WorktreeError",
    "WorktreeManager",
    "WorktreeReport",
    "slugify",
    "with_worktree",
]
