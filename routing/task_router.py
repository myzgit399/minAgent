"""Task Router: which surface should handle this instruction?

The earlier rule routed by *file type* ("source files go through the engine").
That is the wrong axis — a one-line typo fix in a `.py` file and a cross-module
refactor are both "source", and only one of them benefits from a plan, a
reviewable diff and a build/test cycle.

This module routes by **task nature** instead, in three bands:

```
User Request → Task Understanding → Task Router
                                      ├── general            → Hermes (answer / docs / config / chat)
                                      ├── simple_coding      → Hermes (direct patch/write_file)
                                      └── software_engineering → Code Engine
```

Deterministic (no model call, no network), so routing is free and reviewable.

The two questions it answers, in order:

1. **Is this about changing code at all?**  No edit verb → ``general``.
2. **How wide is the blast radius?**  A scope amplifier (refactor / rename /
   migrate / module / interface), a verification marker (test / build / CI),
   or more than one target (path or identifier) → ``software_engineering``.
   Otherwise it is a local edit → ``simple_coding``.

``simple_coding`` deliberately keeps Hermes' direct tools: forcing a single
field addition through a plan → approval → diff → test pipeline is slower and
no safer than one `patch` call.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from enum import Enum

from routing.intent import (
    CODE_NOUNS,
    EDIT_VERBS,
    IDENTIFIER_RE,
    SOURCE_PATH_RE,
    CodingIntent,
    detect_coding_intent,
    hits,
)

#: Changes that reach beyond the line you are looking at.
SCOPE_AMPLIFIERS = (
    "refactor",
    "migrate",
    "rewrite",
    "rename",
    "restructure",
    "extract",
    "architecture",
    "module",
    "package",
    "interface",
    "endpoint",
    "layer",
    "api",
    "重构",
    "迁移",
    "重命名",
    "改写",
    "架构",
    "模块",
    "接口",
    "抽取",
    "分层",
    # A new *parameter* reaches the CLI parser, the IPC surface, the i18n strings and the
    # tests — "新增命令参数 -n" is never a one-line edit.
    "参数",
    "选项",
    "parameter",
    "option",
    "flag",
    # A *feature* is definitionally wider than one line: it needs a channel, a UI
    # surface, an IPC/transport path and tests. "新增功能/实现特性/加个能力" written in
    # product language names no source file and no `refactor`, so without these the
    # router scored a multi-layer feature as `simple_coding` and the Code Engine was
    # never warmed (PAF §10 route, browser-pad feature request).
    "功能",
    "特性",
    "能力",
    "feature",
)

#: Requests that imply "prove it still works".
VERIFICATION_MARKERS = (
    "test",
    "tests",
    "unit test",
    "build",
    "compile",
    "ci",
    "coverage",
    "lint",
    "typecheck",
    "regression",
    "测试",
    "构建",
    "编译",
    "验证",
    "覆盖率",
    "单测",
    "回归",
)

#: More distinct targets than this means the change spans call sites.
MULTI_TARGET_THRESHOLD = 2

#: Clause boundaries in a change request.  A request that spells out three or more
#: separate parts ("让高度翻倍，同时新增 -n，另外点击链接要在新 tab 打开") is describing a
#: multi-surface change; a single tight edit never needs that many clauses.
_CLAUSE_RE = re.compile(r"[。；;！!？?，,、]|同时|并且|另外|以及|还要|还需|然后")
MULTI_CLAUSE_THRESHOLD = 3

#: A *defect report* ("输入 /x 没有显示", "doesn't work") implies the code is wrong
#: even when the user names no edit verb — they are describing behaviour, not asking a
#: question. Gated on a code noun or source path, so ordinary prose that happens to use
#: the same shape ("不同的浏览器显示效果不一样") never opens the coding band.
_DEFECT_RE = re.compile(
    r"(?:没有|没|不|无法|不能|并未)[^。！？!?.,，、]{0,12}?"
    r"(?:显示|生效|工作|响应|出现|加载|渲染|启动|连接|保存|弹出)"
    r"|(?:not|never|doesn['’]?t|does not|failed to|unable to)[^.!?]{0,24}?"
    r"(?:work|show|appear|respond|load|render|start|connect|save)",
    re.IGNORECASE,
)


def defect_signals(prose: str) -> tuple[str, ...]:
    """The defect phrasings in *prose* (already stripped of code spans), in order."""
    seen: dict[str, None] = {}
    for match in _DEFECT_RE.finditer(prose or ""):
        seen.setdefault(" ".join(match.group(0).split()), None)
    return tuple(seen)


class TaskCategory(str, Enum):
    """The three routing bands (see the module docstring)."""

    GENERAL = "general"
    SIMPLE_CODING = "simple_coding"
    SOFTWARE_ENGINEERING = "software_engineering"


@dataclass(frozen=True)
class TaskRoute:
    """The routing decision, with the evidence behind it."""

    category: TaskCategory
    intent: CodingIntent
    targets: tuple[str, ...] = ()
    scope_signals: tuple[str, ...] = ()
    verification_signals: tuple[str, ...] = ()
    defect_signals: tuple[str, ...] = ()
    relevant_files: int = 0
    reason: str = ""

    @property
    def uses_code_engine(self) -> bool:
        """Only software engineering work goes through the Code Engine."""
        return self.category is TaskCategory.SOFTWARE_ENGINEERING

    @property
    def confidence(self) -> str:
        return self.intent.confidence

    def wire(self) -> dict:
        return {
            "category": self.category.value,
            "uses_code_engine": self.uses_code_engine,
            "confidence": self.confidence,
            "targets": list(self.targets),
            "scope_signals": list(self.scope_signals),
            "verification_signals": list(self.verification_signals),
            "defect_signals": list(self.defect_signals),
            "relevant_files": self.relevant_files,
            "reason": self.reason,
            "intent": self.intent.wire(),
        }


def _targets(instruction: str) -> tuple[str, ...]:
    """Distinct files and identifiers the instruction names, in order."""
    found: dict[str, None] = {}
    for path in SOURCE_PATH_RE.findall(instruction or ""):
        found.setdefault(f"path:{path}", None)
    for name in IDENTIFIER_RE.findall(instruction or ""):
        found.setdefault(f"symbol:{name}", None)
    return tuple(found)


def classify(
    instruction: str,
    *,
    cwd: str | os.PathLike[str] | None = None,
    relevant_files: int = 0,
    multi_target_threshold: int = MULTI_TARGET_THRESHOLD,
) -> TaskRoute:
    """Route *instruction* to a surface.

    ``relevant_files`` is an optional hint from a caller that already searched
    the project (0 = unknown).  It only ever *raises* the band, never lowers it,
    so a caller without the hint still gets the text-only answer.
    """
    intent = detect_coding_intent(instruction, cwd=cwd)
    text = (instruction or "").lower()

    targets = _targets(instruction)
    # Amplifiers and verification markers describe *prose*.  Strip the code
    # spans first, or ``src/api.py`` reads as the "api" amplifier and every
    # single-file fix is promoted to engineering.
    prose = IDENTIFIER_RE.sub(" ", SOURCE_PATH_RE.sub(" ", text))
    defects = defect_signals(prose)

    # The general band is "no change requested", not "below the coding
    # threshold": "add a version field to the handler" scores 2.5 and is still
    # an edit — it just isn't engineering.  Any edit verb opens the coding
    # bands; the scope signals decide between them.
    edit_verbs = hits(text, EDIT_VERBS)

    # A *defect report* describes behaviour that is wrong without naming an
    # imperative ("输入 /www.baidu.com 没有显示网页"): the user already ran it, saw it
    # fail, and wants it fixed.  Diagnosing a behavioural defect means locating the
    # path and proving the fix, which is exactly what the engine does well — so it
    # opens the coding band on its own.  Gated on a code noun or a source path, or
    # every "今天没有显示太阳" would be routed to a code review.
    reports_defect = bool(defects) and (
        bool(hits(text, CODE_NOUNS)) or bool(SOURCE_PATH_RE.findall(instruction or ""))
    )

    if not edit_verbs and not reports_defect:
        return TaskRoute(
            category=TaskCategory.GENERAL,
            intent=intent,
            defect_signals=defects,
            reason="no change requested; answer directly",
        )

    scope = tuple(hits(prose, SCOPE_AMPLIFIERS))
    verification = tuple(hits(prose, VERIFICATION_MARKERS))
    clauses = [part.strip() for part in _CLAUSE_RE.split(prose) if len(part.strip()) >= 4]

    reasons: list[str] = []
    if edit_verbs:
        reasons.append(f"verb: {', '.join(edit_verbs[:2])}")
    if reports_defect:
        reasons.append("defect: " + ", ".join(defects[:2]))
    if scope:
        reasons.append("scope: " + ", ".join(scope[:3]))
    if verification:
        reasons.append("verify: " + ", ".join(verification[:3]))
    if len(targets) >= multi_target_threshold:
        reasons.append(f"{len(targets)} targets")
    if len(clauses) >= MULTI_CLAUSE_THRESHOLD:
        reasons.append(f"{len(clauses)} clauses")
    if relevant_files >= 3:
        reasons.append(f"{relevant_files} related files")

    is_engineering = (
        reports_defect
        or bool(scope)
        or bool(verification)
        or len(targets) >= multi_target_threshold
        or len(clauses) >= MULTI_CLAUSE_THRESHOLD
        or relevant_files >= 3
    )

    return TaskRoute(
        category=TaskCategory.SOFTWARE_ENGINEERING if is_engineering else TaskCategory.SIMPLE_CODING,
        intent=intent,
        targets=targets,
        scope_signals=scope,
        verification_signals=verification,
        defect_signals=defects,
        relevant_files=max(0, relevant_files),
        reason="; ".join(reasons),
    )


def route(instruction: str, **kwargs) -> TaskRoute:
    """``classify`` under a shorter name for call sites that read as routing."""
    return classify(instruction, **kwargs)


__all__ = [
    "MULTI_TARGET_THRESHOLD",
    "SCOPE_AMPLIFIERS",
    "VERIFICATION_MARKERS",
    "TaskCategory",
    "TaskRoute",
    "classify",
    "defect_signals",
    "route",
]
