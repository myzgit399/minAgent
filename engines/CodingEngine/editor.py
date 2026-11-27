"""Code editing and diff review (PAF §7.1 C–D).

Two responsibilities, both deterministic:

* **Apply** a :class:`~engines.CodingEngine.models.FileEdit` list inside the project
  root — refusing any path that escapes it, and snapshotting the pre-image so a
  change can be reviewed and reverted.
* **Diff** the result, using ``difflib`` so the artifact is a real unified diff
  rather than a summary.

The editor never decides *what* to change; that is the edit provider's job.

Two edit forms are applied here (see :class:`FileEdit`):

* **whole file** — ``content`` replaces the file;
* **fragment** — ``old_string`` is located in the pre-image and replaced by
  ``new_string``.  Locating reuses minAgent's strategy chain
  (:func:`tools.fuzzy_match.fuzzy_find_and_replace`, stdlib-only), so the engine
  edits with the same tolerance as the native ``patch`` tool — and refuses an
  ``old_string`` that matches more than one place instead of guessing.
"""

from __future__ import annotations

import difflib
from pathlib import Path
from typing import Iterable, List, Sequence, Tuple

from engines.CodingEngine.models import DiffReport, FileEdit
from tools.fuzzy_match import fuzzy_find_and_replace


class PathEscape(RuntimeError):
    """Raised when an edit targets a path outside the project root."""


class EditConflict(RuntimeError):
    """Raised when a fragment edit cannot be located unambiguously.

    ``old_string`` matched nothing (the pre-image is not what the caller
    thought) or matched several places (the caller must add context, or say
    ``replace_all``).  Both are refusals, not guesses — a wrong splice is worse
    than no edit.
    """


class Editor:
    """Apply and diff edits under one project root."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).expanduser().resolve()

    # -- safety ----------------------------------------------------------
    def _resolve(self, relative: str) -> Path:
        candidate = (self.root / relative).resolve()
        try:
            candidate.relative_to(self.root)
        except ValueError as exc:
            raise PathEscape(f"refusing to edit outside the project: {relative}") from exc
        return candidate

    # -- fragment splicing ------------------------------------------------
    @staticmethod
    def _splice(edit: FileEdit, original: str) -> str:
        new_content, _count, _strategy, error = fuzzy_find_and_replace(
            original,
            edit.old_string or "",
            edit.new_string or "",
            edit.replace_all,
        )
        if error:
            raise EditConflict(f"{edit.path}: {error}")
        return new_content

    # -- apply -----------------------------------------------------------
    def apply(self, edits: Sequence[FileEdit]) -> DiffReport:
        """Apply *edits*; returns the diff of what actually changed.

        ``original`` is filled in on each edit so the caller can revert, and an
        edit that would leave a file byte-identical is skipped (no empty diff
        entries, no spurious "modified" lists).
        """
        changed: List[Tuple[str, str, str]] = []

        for edit in edits:
            target = self._resolve(edit.path)
            exists = target.exists()
            original = ""
            if exists:
                original = target.read_text(encoding="utf-8", errors="surrogateescape")
            edit.original = original
            edit.create = not exists

            if edit.delete:
                if exists:
                    target.unlink()
                    changed.append((edit.path, original, ""))
                continue

            if edit.is_fragment:
                if not exists:
                    raise EditConflict(
                        f"{edit.path}: fragment edit needs an existing file to splice "
                        "into; use content (or delete) for creation"
                    )
                new_content = self._splice(edit, original)
            else:
                new_content = edit.content if edit.content is not None else ""

            if exists and new_content == original:
                continue  # no-op edit
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(new_content, encoding="utf-8", errors="surrogateescape")
            changed.append((edit.path, original, new_content))

        unified_parts: List[str] = []
        additions = deletions = 0
        for path, before, after in changed:
            diff = difflib.unified_diff(
                before.splitlines(keepends=True),
                after.splitlines(keepends=True),
                fromfile=f"a/{path}",
                tofile=f"b/{path}",
            )
            for line in diff:
                if line.startswith("+") and not line.startswith("+++"):
                    additions += 1
                elif line.startswith("-") and not line.startswith("---"):
                    deletions += 1
                unified_parts.append(line if line.endswith("\n") else f"{line}\n")

        return DiffReport(
            unified="".join(unified_parts),
            files=[path for path, _before, _after in changed],
            additions=additions,
            deletions=deletions,
        )

    # -- revert ----------------------------------------------------------
    def revert(self, edits: Sequence[FileEdit]) -> DiffReport:
        """Undo :meth:`apply` using the snapshotted ``original`` pre-images."""
        inverse: List[FileEdit] = []
        for edit in edits:
            if edit.create and not edit.original:
                inverse.append(FileEdit(path=edit.path, delete=True))
            else:
                inverse.append(FileEdit(path=edit.path, content=edit.original or ""))
        return self.apply(inverse)


def diff_files(root: str | Path, paths: Iterable[str]) -> DiffReport:
    """Diff against ``HEAD`` for *paths* — the review view of a worktree (PAF §7.1 D)."""
    import subprocess

    path_list = [path for path in paths if path]
    if not path_list:
        return DiffReport()
    completed = subprocess.run(
        ["git", "diff", "--", *path_list],
        cwd=str(root),
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    unified = completed.stdout
    additions = sum(1 for line in unified.splitlines() if line.startswith("+") and not line.startswith("+++"))
    deletions = sum(1 for line in unified.splitlines() if line.startswith("-") and not line.startswith("---"))
    return DiffReport(unified=unified, files=path_list, additions=additions, deletions=deletions)


__all__ = ["EditConflict", "Editor", "PathEscape", "diff_files"]
