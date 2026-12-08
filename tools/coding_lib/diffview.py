"""Diff hunks with review context, ported from ``xai-grok-pager-diff``.

The Rust crate turns edit-tool output into line-tagged hunks for the pager and
back into unified-diff text.  Python's ``difflib`` gives unified text but no
structured hunks, and "review this diff" needs the structure: which lines are
added/removed, where they land, and how much surrounding context to show.

``MAX_CONTEXT = 3`` is the same default the pager uses — enough to see the
shape of a change without burying it.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from enum import Enum
from typing import Iterable, List, Sequence


class ChangeTag(str, Enum):
    """What happened to one line (mirrors ``similar::ChangeTag``)."""

    EQUAL = "equal"
    DELETE = "delete"
    INSERT = "insert"


#: Unchanged lines kept on each side of a change.
MAX_CONTEXT = 3


@dataclass(frozen=True)
class DiffLine:
    """One line of a hunk, with its positions on both sides (1-indexed)."""

    text: str
    tag: ChangeTag
    old_line: int = 0
    new_line: int = 0

    def wire(self) -> dict:
        return {
            "text": self.text,
            "tag": self.tag.value,
            "old_line": self.old_line,
            "new_line": self.new_line,
        }


class Attribution(str, Enum):
    """Who produced a hunk (mirrors ``xai-hunk-tracker``).

    A review UI must separate "the agent changed this" from "this was already
    dirty when we started" — otherwise a user re-reads their own uncommitted
    work as if it were a suggestion, or worse, reverts it.
    """

    AGENT = "agent"
    EXTERNAL = "external"
    UNKNOWN = "unknown"


@dataclass
class DiffHunk:
    """A contiguous run of changes plus its context."""

    old_start: int
    old_count: int
    new_start: int
    new_count: int
    lines: List[DiffLine] = field(default_factory=list)
    #: Who produced this hunk.  ``unknown`` until :func:`attribute` runs.
    attribution: Attribution = Attribution.UNKNOWN

    @property
    def additions(self) -> int:
        return sum(1 for line in self.lines if line.tag is ChangeTag.INSERT)

    @property
    def deletions(self) -> int:
        return sum(1 for line in self.lines if line.tag is ChangeTag.DELETE)

    def wire(self) -> dict:
        return {
            "old_start": self.old_start,
            "old_count": self.old_count,
            "new_start": self.new_start,
            "new_count": self.new_count,
            "additions": self.additions,
            "deletions": self.deletions,
            "attribution": self.attribution.value,
            "lines": [line.wire() for line in self.lines],
        }


def _split(text: str) -> List[str]:
    """Split keeping line endings; an empty document has no lines."""
    return text.splitlines(keepends=True)


def build_hunks(old_text: str, new_text: str, *, context: int = MAX_CONTEXT) -> List[DiffHunk]:
    """Structured hunks between *old_text* and *new_text*.

    ``context`` unchanged lines are kept on each side; ``0`` yields only the
    changed lines.
    """
    old_lines = _split(old_text)
    new_lines = _split(new_text)

    matcher = difflib.SequenceMatcher(a=old_lines, b=new_lines, autojunk=False)
    hunks: List[DiffHunk] = []

    for group in matcher.get_grouped_opcodes(n=max(0, context)):
        first, last = group[0], group[-1]
        hunk = DiffHunk(
            old_start=first[1] + 1,
            old_count=last[2] - first[1],
            new_start=first[3] + 1,
            new_count=last[4] - first[3],
        )
        for tag, i1, i2, j1, j2 in group:
            if tag == "equal":
                for offset in range(i2 - i1):
                    hunk.lines.append(
                        DiffLine(
                            text=old_lines[i1 + offset],
                            tag=ChangeTag.EQUAL,
                            old_line=i1 + offset + 1,
                            new_line=j1 + offset + 1,
                        )
                    )
            elif tag == "delete":
                for offset in range(i2 - i1):
                    hunk.lines.append(
                        DiffLine(text=old_lines[i1 + offset], tag=ChangeTag.DELETE, old_line=i1 + offset + 1)
                    )
            elif tag == "replace":
                # A replacement is a delete *and* an insert; emitting only the
                # inserts loses the pre-image and the review can't see what left.
                for offset in range(i2 - i1):
                    hunk.lines.append(
                        DiffLine(text=old_lines[i1 + offset], tag=ChangeTag.DELETE, old_line=i1 + offset + 1)
                    )
                for offset in range(j2 - j1):
                    hunk.lines.append(
                        DiffLine(text=new_lines[j1 + offset], tag=ChangeTag.INSERT, new_line=j1 + offset + 1)
                    )
            else:  # insert
                for offset in range(j2 - j1):
                    hunk.lines.append(
                        DiffLine(text=new_lines[j1 + offset], tag=ChangeTag.INSERT, new_line=j1 + offset + 1)
                    )
        hunks.append(hunk)

    return hunks


def hunks_to_patch(path: str, hunks: Sequence[DiffHunk]) -> str:
    """Render *hunks* as a unified diff (``--- a/path`` / ``+++ b/path``)."""
    out: List[str] = [f"--- a/{path}\n", f"+++ b/{path}\n"]
    for hunk in hunks:
        out.append(
            f"@@ -{hunk.old_start},{hunk.old_count} +{hunk.new_start},{hunk.new_count} @@\n"
        )
        for line in hunk.lines:
            prefix = {ChangeTag.EQUAL: " ", ChangeTag.DELETE: "-", ChangeTag.INSERT: "+"}[line.tag]
            out.append(f"{prefix}{line.text}")
            if not line.text.endswith("\n"):
                out.append("\n\\ No newline at end of file\n")
    return "".join(out)


def attribute(hunks: Sequence[DiffHunk], *, edited_paths: Iterable[str]) -> List[DiffHunk]:
    """Tag each hunk ``agent`` when it came from a path the engine wrote.

    The engine knows exactly which files it edited, so attribution needs no
    heuristics: anything in *edited_paths* is the agent's, anything else showed
    up between the two snapshots and belongs to the user's working tree.
    """
    owned = {str(path).replace("\\", "/") for path in edited_paths}
    result: List[DiffHunk] = []
    for hunk in hunks:
        hunk.attribution = Attribution.AGENT if _owner_of(hunk) in owned else Attribution.EXTERNAL
        result.append(hunk)
    return result


def _owner_of(hunk: DiffHunk) -> str:
    """The path a hunk belongs to, from the ``path`` attribute the builder sets."""
    return str(getattr(hunk, "path", "") or "").replace("\\", "/")


_LINE_ENDINGS = chr(13) + chr(10)


def _clean(text: str) -> str:
    """One hunk line as a single display line (the builder keeps the newline)."""
    return text.rstrip(_LINE_ENDINGS)


def render_gutter(hunks: Sequence[DiffHunk], *, width: int = 0) -> str:
    """Line-numbered unified diff — the review view a terminal can show.

    ``width`` pads the old/new number columns so a long file stays aligned.
    """
    if not hunks:
        return ""
    old_max = max((line.old_line for hunk in hunks for line in hunk.lines), default=0)
    new_max = max((line.new_line for hunk in hunks for line in hunk.lines), default=0)
    old_width = max(width, len(str(old_max)), 1)
    new_width = max(width, len(str(new_max)), 1)

    out: List[str] = []
    for hunk in hunks:
        out.append(f"@@ -{hunk.old_start},{hunk.old_count} +{hunk.new_start},{hunk.new_count} @@")
        for line in hunk.lines:
            prefix = {ChangeTag.EQUAL: " ", ChangeTag.DELETE: "-", ChangeTag.INSERT: "+"}[line.tag]
            old_no = str(line.old_line).rjust(old_width) if line.old_line else " " * old_width
            new_no = str(line.new_line).rjust(new_width) if line.new_line else " " * new_width
            out.append(f"{old_no} {new_no} {prefix}{_clean(line.text)}")
    return "\n".join(out)


def render_side_by_side(hunks: Sequence[DiffHunk], *, width: int = 72) -> str:
    """Old file left, new file right — ``width`` characters per side.

    Deletions pair with insertions in order, which is what a human reading a
    replacement expects; unpaired trailing lines get a blank opposite column.
    """
    if not hunks:
        return ""
    half = max(10, width // 2 - 2)
    out: List[str] = []
    for hunk in hunks:
        out.append(f"@@ -{hunk.old_start},{hunk.old_count} +{hunk.new_start},{hunk.new_count} @@")
        left: List[DiffLine] = [line for line in hunk.lines if line.tag is not ChangeTag.INSERT]
        right: List[DiffLine] = [line for line in hunk.lines if line.tag is not ChangeTag.DELETE]
        for index in range(max(len(left), len(right))):
            l = left[index] if index < len(left) else None
            r = right[index] if index < len(right) else None
            l_text = (_clean(l.text) if l else "").replace("\t", "    ")[:half].ljust(half)
            r_text = (_clean(r.text) if r else "").replace("\t", "    ")[:half]
            l_mark = {ChangeTag.DELETE: "-", ChangeTag.EQUAL: " "}.get(l.tag, " ") if l else " "
            r_mark = {ChangeTag.INSERT: "+", ChangeTag.EQUAL: " "}.get(r.tag, " ") if r else " "
            out.append(f"{l_mark}{l_text} | {r_mark}{r_text}")
    return "\n".join(out)


def summarise(hunks: Sequence[DiffHunk]) -> dict:
    """``{hunks, additions, deletions}`` — the counts a review UI shows."""
    return {
        "hunks": len(hunks),
        "additions": sum(hunk.additions for hunk in hunks),
        "deletions": sum(hunk.deletions for hunk in hunks),
    }


__all__ = [
    "Attribution",
    "ChangeTag",
    "DiffHunk",
    "DiffLine",
    "MAX_CONTEXT",
    "attribute",
    "build_hunks",
    "hunks_to_patch",
    "render_gutter",
    "render_side_by_side",
    "summarise",
]
