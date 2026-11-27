"""Coding-intent detection: does this instruction need the Coding Engine?

minAgent receives one instruction per turn.  Starting a Coding Engine process
for "what's the weather" wastes a spawn and a port; *not* starting it for
"refactor the HTTP handler" makes the first tool call pay a cold start.  This
module answers the question deterministically — no model call, no network — so
the warm start is free.

Signals, in order of weight:

* **edit verbs** — implement / fix / refactor / add / rename / 实现 / 修复 …
  These are what make a request a *development* task rather than a question.
* **code nouns** — function / module / API / bug / 函数 / 接口 / 报错 …
* **code fence** — the user pasted a snippet, so they are looking at code.
* **source paths** — ``src/app.py``-shaped tokens.
* **project markers** — ``pyproject.toml`` / ``package.json`` / ``.git`` in the
  working directory.

A question that merely *mentions* code ("what is a monad?") scores below the
threshold because it has no edit verb.  An explicit negation ("just explain,
don't change anything") subtracts.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

#: Score at or above which the instruction needs a Coding Engine.
THRESHOLD = 3.0

#: Verbs that unambiguously mean "change the code".  One of these is enough.
STRONG_VERBS = (
    "implement",
    "fix",
    "refactor",
    "rename",
    "migrate",
    "rewrite",
    "debug",
    "patch",
    "extract",
    "compile",
    "实现",
    "修复",
    "重构",
    "重命名",
    "迁移",
    "改写",
    "调试",
    "编译",
    "补丁",
)

#: Verbs that *often* mean a change but read naturally in ordinary talk
#: ("add a reminder", "test it out").  They need a second signal to qualify.
WEAK_VERBS = (
    "add",
    "remove",
    "delete",
    "build",
    "test",
    "commit",
    "optimize",
    "update",
    "correct",
    "添加",
    "新增",
    "删除",
    "构建",
    "测试",
    "提交",
    "优化",
)

#: Kept for callers that just want "any edit verb".
EDIT_VERBS = STRONG_VERBS + WEAK_VERBS

#: Nouns that mean "this is about source code".
CODE_NOUNS = (
    "function",
    "class",
    "method",
    "module",
    "package",
    "api",
    "endpoint",
    "handler",
    "bug",
    "exception",
    "traceback",
    "unit test",
    "test suite",
    "repository",
    "repo",
    "branch",
    "merge",
    "pull request",
    "code",
    "函数",
    "类",
    "方法",
    "模块",
    "接口",
    "报错",
    "异常",
    "堆栈",
    "单元测试",
    "仓库",
    "分支",
    "合并",
    "代码",
    "脚本",
)

#: Phrases that pull a request back to "just talk".
NEGATIONS = (
    "don't change",
    "do not change",
    "without changing",
    "just explain",
    "only explain",
    "不要修改",
    "别改",
    "只是解释",
    "只解释",
)

SOURCE_SUFFIXES = (
    ".py",
    ".pyi",
    ".ts",
    ".tsx",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".rs",
    ".go",
    ".java",
    ".cs",
    ".rb",
    ".php",
    ".c",
    ".h",
    ".cc",
    ".cpp",
    ".hpp",
    ".swift",
    ".kt",
    ".scala",
    ".sh",
    ".sql",
)

PROJECT_MARKERS = (
    "pyproject.toml",
    "setup.py",
    "package.json",
    "Cargo.toml",
    "go.mod",
    "pom.xml",
    "build.gradle",
    "Gemfile",
    "composer.json",
)

IDENTIFIER_RE = re.compile(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b|\b[a-z]+(?:[A-Z][a-z0-9]+)+\b")

SOURCE_PATH_RE = re.compile(
    r"(?:^|[\s`'\"(])((?:[\w.\-]+[/\\])+[\w.\-]+\.(?:"
    + "|".join(suffix.lstrip(".") for suffix in SOURCE_SUFFIXES)
    + r"))\b"
)


@dataclass(frozen=True)
class CodingIntent:
    """The verdict for one instruction."""

    is_coding: bool
    score: float
    confidence: str  # high | medium | low
    signals: tuple[str, ...] = ()
    project_path: str = ""
    reason: str = ""

    def wire(self) -> dict:
        return {
            "is_coding": self.is_coding,
            "score": round(self.score, 2),
            "confidence": self.confidence,
            "signals": list(self.signals),
            "project_path": self.project_path,
            "reason": self.reason,
        }


def hits(text: str, needles: Iterable[str]) -> list[str]:
    """Every needle present in *text* (lowercased), deduped, in *needles* order."""
    seen: dict[str, None] = {}
    for needle in needles:
        if needle.lower() in text:
            seen.setdefault(needle, None)
    return list(seen)


def _project_markers(cwd: Path | None) -> list[str]:
    """Manifest names present in *cwd* — a repo the instruction could act on."""
    if cwd is None or not cwd.is_dir():
        return []
    return [marker for marker in PROJECT_MARKERS if (cwd / marker).is_file()] + (
        [".git"] if (cwd / ".git").exists() else []
    )


def _is_git_repo(cwd: Path | None) -> bool:
    return bool(cwd and (cwd / ".git").exists())


def detect_coding_intent(
    instruction: str,
    *,
    cwd: str | os.PathLike[str] | None = None,
    threshold: float = THRESHOLD,
) -> CodingIntent:
    """Classify *instruction* as a coding task or not.

    ``cwd`` sharpens the answer (a manifest in the working directory lowers the
    bar) but never decides alone: "review this" in a repo is the user's
    judgement, not the filesystem's.
    """
    text = (instruction or "").strip().lower()
    if not text:
        return CodingIntent(False, 0.0, "low", reason="empty instruction")

    base = Path(cwd).expanduser() if cwd is not None else None
    signals: list[str] = []
    score = 0.0

    strong = hits(text, STRONG_VERBS)
    weak = hits(text, WEAK_VERBS)
    if strong:
        score += 3.0 * min(len(strong), 2)
        signals.extend(f"verb:{verb}" for verb in strong[:2])
    if weak:
        score += 1.5 * min(len(weak), 2)
        signals.extend(f"verb:{verb}" for verb in weak[:2])
    verbs = strong + weak

    nouns = hits(text, CODE_NOUNS)
    if nouns:
        score += 1.0 * min(len(nouns), 3)
        signals.extend(f"noun:{noun}" for noun in nouns[:3])

    if "```" in instruction:
        score += 2.0
        signals.append("code-fence")

    identifiers = IDENTIFIER_RE.findall(instruction or "")
    if identifiers:
        score += 1.5 * min(len(set(identifiers)), 2)
        signals.extend(f"identifier:{name}" for name in list(dict.fromkeys(identifiers))[:2])

    paths = SOURCE_PATH_RE.findall(instruction or "")
    if paths:
        score += 2.0 * min(len(paths), 2)
        signals.extend(f"path:{path}" for path in paths[:2])

    markers = _project_markers(base)
    if markers:
        score += 1.0
        signals.append("project:" + ",".join(markers[:3]))

    negations = hits(text, NEGATIONS)
    if negations:
        score -= 3.0
        signals.extend(f"negation:{item}" for item in negations[:2])

    is_coding = score >= threshold
    if score >= threshold + 3:
        confidence = "high"
    elif is_coding:
        confidence = "medium"
    else:
        confidence = "low"

    if is_coding:
        reason = f"coding task (score {score:.1f} >= {threshold:.1f})"
    elif not verbs and nouns:
        reason = "mentions code but asks for no change"
    else:
        reason = f"not a coding task (score {score:.1f})"

    return CodingIntent(
        is_coding=is_coding,
        score=score,
        confidence=confidence,
        signals=tuple(signals),
        project_path=str(base.resolve()) if base is not None and base.is_dir() else "",
        reason=reason,
    )


def looks_like_code_workspace(cwd: str | os.PathLike[str] | None) -> bool:
    """Whether *cwd* is a project root (manifest or ``.git``)."""
    base = Path(cwd).expanduser() if cwd is not None else None
    return bool(_project_markers(base)) or _is_git_repo(base)


__all__ = [
    "CODE_NOUNS",
    "IDENTIFIER_RE",
    "SOURCE_PATH_RE",
    "hits",
    "CodingIntent",
    "EDIT_VERBS",
    "STRONG_VERBS",
    "WEAK_VERBS",
    "NEGATIONS",
    "PROJECT_MARKERS",
    "SOURCE_SUFFIXES",
    "THRESHOLD",
    "detect_coding_intent",
    "looks_like_code_workspace",
]
