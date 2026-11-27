"""Deterministic planner (PAF §7.1 B).

Planning without a model is the honest default: the analysis already says what
the project *is*, so the planner can state scope, the files in play and the
risks, and can refuse to guess.  ``actionable=False`` is a first-class outcome
— the engine then stops at "plan only" instead of inventing edits.

A model-backed planner can be layered on by implementing :class:`PlanBuilder`;
the engine takes one by injection.
"""

from __future__ import annotations

import re
from typing import List, Protocol, runtime_checkable

from engines.CodingEngine.models import Analysis, Plan, PlanStep

#: Permission-ish verbs the objective may contain.  Read verbs never imply edits.
_EDIT_VERBS = ("refactor", "implement", "rewrite", "migrate", "fix", "add", "remove", "delete", "rename", "update")
_ANALYSIS_VERBS = (
    "analysis",
    "analyse",
    "analyze",
    "review",
    "explain",
    "check",
    "inspect",
    "audit",
    "document",
)
_TEST_VERBS = ("test", "spec", "coverage", "verify")


def _objective_verbs(objective: str) -> set[str]:
    """Verbs the objective uses, matched as whole words.

    Substring matching would make "implementation" imply "implement" and
    "prefix" imply "fix", which would turn a read-only task into a blocked
    edit plan.  Tokenising first keeps the two apart without a regex.
    """
    words = set(re.findall("[a-z]+", objective.lower()))
    matched: set[str] = set()
    for verb in (*_EDIT_VERBS, *_ANALYSIS_VERBS, *_TEST_VERBS):
        forms = {verb, verb + "s", verb + "es", verb + "ed", verb + "ing", verb + "d"}
        if words & forms:
            matched.add(verb)
    return matched

def _risks(analysis: Analysis, verbs: set[str]) -> List[str]:
    risks: List[str] = []
    if not analysis.relevant_files:
        risks.append("objective keywords matched no file; scope is unverified")
    if analysis.vcs == "none":
        risks.append("project is not a git repository: changes cannot be reviewed or reverted")
    elif not analysis.branch:
        risks.append("git branch could not be resolved (detached HEAD?)")
    if not analysis.test_dirs:
        risks.append("no test directory found: changes cannot be verified automatically")
    if "delete" in verbs or "remove" in verbs:
        risks.append("objective asks for removals: re-review every deleted file")
    if analysis.file_count >= 20_000:
        risks.append("file index truncated; relevant files may be missing")
    return risks


def _steps(analysis: Analysis, relevant: List[str]) -> List[PlanStep]:
    steps = [
        PlanStep(index=1, action="analyse", detail=f"indexed {analysis.file_count} files, "
                f"{analysis.total_lines} lines", target=analysis.root),
    ]
    if relevant:
        steps.append(
            PlanStep(
                index=len(steps) + 1,
                action="read",
                target=", ".join(relevant[:8]),
                detail=f"{len(relevant)} file(s) match the objective",
            )
        )
    else:
        steps.append(
            PlanStep(index=len(steps) + 1, action="read", detail="no matching file; widen the search")
        )
    steps.append(
        PlanStep(
            index=len(steps) + 1,
            action="design",
            detail="produce the change set (requires a model-backed editor)",
        )
    )
    steps.append(
        PlanStep(
            index=len(steps) + 1,
            action="verify",
            detail="run the project's tests" if analysis.test_dirs else "no tests found; add one first",
        )
    )
    return steps


def _test_strategy(analysis: Analysis) -> List[str]:
    strategy: List[str] = []
    ecosystems = {group.ecosystem for group in analysis.dependencies}
    if "python" in ecosystems or "python" in analysis.languages:
        strategy.append("python -m pytest -q")
    if "node" in ecosystems:
        strategy.append("npm test")
    if "rust" in ecosystems:
        strategy.append("cargo test --quiet")
    if not strategy:
        strategy.append("no manifest detected: compile-only check")
    return strategy


@runtime_checkable
class PlanBuilder(Protocol):
    """Model-backed planner seam.  Deterministic planning is the fallback."""

    async def build(self, objective: str, analysis: Analysis) -> Plan:
        """Return a plan for *objective* given *analysis*."""


class DeterministicPlanner:
    """Derive a plan from the analysis alone.  Never invents code."""

    def __init__(self, *, requires_model_for_edits: bool = True) -> None:
        self._requires_model_for_edits = requires_model_for_edits

    async def build(self, objective: str, analysis: Analysis) -> Plan:
        verbs = _objective_verbs(objective)
        relevant = list(analysis.relevant_files)
        edit_implying = bool(verbs & set(_EDIT_VERBS))
        blocked_notes = list(analysis.notes)

        summary_parts = [
            f"{analysis.name or 'project'}: {analysis.file_count} files, "
            f"{analysis.total_lines} lines",
        ]
        if analysis.languages:
            summary_parts.append(
                "languages: " + ", ".join(f"{name}({count})" for name, count in analysis.languages.items())
            )
        if analysis.branch:
            summary_parts.append(f"branch {analysis.branch}")

        actionable = not blocked_notes
        if edit_implying and self._requires_model_for_edits:
            # Deterministic planning can scope the change but cannot write it.
            actionable = False
            blocked_notes.append(
                "code edits need a model-backed editor; this run can plan but not modify files"
            )

        return Plan(
            objective=objective,
            summary="; ".join(summary_parts),
            steps=_steps(analysis, relevant),
            files_to_change=relevant,
            risks=_risks(analysis, verbs),
            test_strategy=_test_strategy(analysis),
            actionable=actionable,
        )


__all__ = ["DeterministicPlanner", "PlanBuilder"]
