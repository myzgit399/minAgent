"""Fuzzy path matching, ported from ``xai-fuzzy-file-search``.

The Rust crate drives ``nucleo`` over an ``ignore`` walk.  Python has neither,
so this module keeps the *scoring model* that makes fuzzy search feel right and
drops the thread pool:

* a query must appear as a **subsequence** of the candidate (else no match),
* matches on word boundaries (``/``, ``_``, ``-``, ``.``, camelCase) score
  higher, because that is what a developer typed,
* contiguous runs beat scattered characters,
* short candidates beat long ones at equal coverage,
* every character after the first is a small penalty, so ``api`` prefers
  ``api.py`` over ``app/implementation.py``.

Deterministic and dependency-free, which also makes it testable.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List, Optional, Sequence

#: Never descend into these — the same set the project index skips.
SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        ".mypy_cache",
        ".pytest_cache",
        "target",
        "dist",
        "build",
        ".next",
    }
)

BOUNDARY = frozenset({"/", "\\", "_", "-", ".", " "})

#: Scoring weights, in the spirit of nucleo's defaults.  Gaps are expensive:
#: a scattered subsequence that happens to hit boundaries must not outrank a
#: contiguous match, which is what a developer means when they type three letters.
SCORE_MATCH = 16.0
SCORE_BOUNDARY = 12.0
SCORE_CAMEL = 8.0
SCORE_CONTIGUOUS = 8.0
PENALTY_GAP_START = -8.0
PENALTY_GAP_EXTEND = -3.0
PENALTY_LENGTH = -0.01

MAX_CANDIDATES = 20_000


@dataclass(frozen=True)
class FuzzyMatch:
    """One scored candidate."""

    path: str
    score: float
    #: Character offsets in ``path`` that matched, for highlighting.
    positions: tuple[int, ...] = ()

    def wire(self) -> dict:
        return {"path": self.path, "score": round(self.score, 3), "positions": list(self.positions)}


def _is_boundary(text: str, index: int) -> bool:
    if index == 0:
        return True
    return text[index - 1] in BOUNDARY


def _is_camel(text: str, index: int) -> bool:
    if index == 0:
        return False
    return text[index - 1].islower() and text[index].isupper()


def fuzzy_match(pattern: str, candidate: str) -> Optional[FuzzyMatch]:
    """Score *pattern* against *candidate*, or ``None`` when it is not a subsequence.

    Case-insensitive, but a case-exact match scores higher (a developer typing
    ``API`` means the acronym).
    """
    if not pattern:
        return FuzzyMatch(candidate, 0.0, ())
    needle = pattern.lower()
    haystack = candidate.lower()
    if len(needle) > len(haystack):
        return None

    score = 0.0
    positions: List[int] = []
    hay_index = 0
    previous = -2
    matched = 0

    for need_index, char in enumerate(needle):
        found = haystack.find(char, hay_index)
        if found < 0:
            return None
        # Gap penalties: starting a gap is worse than continuing one.
        if matched:
            gap = found - hay_index
            if gap:
                score += PENALTY_GAP_START + PENALTY_GAP_EXTEND * (gap - 1)
        score += SCORE_MATCH
        if _is_boundary(candidate, found):
            score += SCORE_BOUNDARY
        elif _is_camel(candidate, found):
            score += SCORE_CAMEL
        if found == previous + 1:
            score += SCORE_CONTIGUOUS
        if candidate[found] == pattern[need_index]:
            score += 1.0
        positions.append(found)
        previous = found
        hay_index = found + 1
        matched += 1

    # Prefer shorter paths and, all else equal, shallower ones.
    score += PENALTY_LENGTH * len(candidate)
    score += 2.0 * len(positions) / max(len(candidate), 1)
    return FuzzyMatch(candidate, score, tuple(positions))


def _walk(root: Path, *, limit: int = MAX_CANDIDATES) -> Iterable[str]:
    """Non-skipped relative paths under *root*, breadth-first, capped."""
    stack = [root]
    seen = 0
    while stack:
        directory = stack.pop()
        try:
            entries = sorted(directory.iterdir(), key=lambda item: item.name.lower())
        except (OSError, PermissionError):
            continue
        for entry in entries:
            if entry.is_symlink():
                continue
            if entry.is_dir():
                if entry.name not in SKIP_DIRS and not entry.name.startswith("."):
                    stack.append(entry)
                continue
            seen += 1
            if seen > limit:
                return
            yield entry.relative_to(root).as_posix()


def fuzzy_search(
    root: str | os.PathLike[str],
    pattern: str,
    *,
    limit: int = 20,
    candidates: Optional[Sequence[str]] = None,
    max_candidates: int = MAX_CANDIDATES,
) -> List[FuzzyMatch]:
    """Top-*limit* paths under *root* matching *pattern*, best first.

    ``candidates`` lets a caller score an already-indexed list (the Coding
    Engine's analysis) instead of walking the tree again.
    """
    paths = list(candidates) if candidates is not None else list(_walk(Path(root), limit=max_candidates))
    matches: List[FuzzyMatch] = []
    for path in paths:
        match = fuzzy_match(pattern, path)
        if match is not None:
            matches.append(match)

    matches.sort(key=lambda item: (-item.score, item.path))
    return matches[: max(1, limit)]


__all__ = [
    "BOUNDARY",
    "FuzzyMatch",
    "MAX_CANDIDATES",
    "SKIP_DIRS",
    "fuzzy_match",
    "fuzzy_search",
]
