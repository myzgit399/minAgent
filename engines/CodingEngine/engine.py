"""The Coding Engine (PAF §7) — analysis → plan → approval → edit → test → diff.

It is an *engine*, not an agent: it owns one task, reports progress through the
emitter, and never talks to the model provider directly.  Everything it can do
is gated by the task's :class:`~engines.protocol.models.PermissionLevel`, so a
``read_only`` task can analyse and plan but cannot write a byte.

Model work (proposing edits) is an injected :class:`EditProvider`.  With no
provider the engine produces a real, actionable plan and stops — it never
fabricates a diff, which is the difference between "planned" and "lied".
"""

from __future__ import annotations

import json
import logging
import tempfile
from typing import Dict, List, Optional, Protocol, Sequence

from engines.CodingEngine.diffview import build_hunks, summarise as summarise_hunks
from engines.CodingEngine.editor import EditConflict, Editor, PathEscape
from engines.CodingEngine.graph import build_navigator
from engines.CodingEngine.models import (
    Analysis,
    DiffReport,
    FileEdit,
    Plan,
    TestReport,
)
from engines.CodingEngine.planner import DeterministicPlanner, PlanBuilder
from engines.CodingEngine.project import analyse
from engines.CodingEngine.permissions import Action
from engines.CodingEngine.todos import TodoList, TodoStatus
from engines.CodingEngine.sandbox import PolicyRunner
from engines.CodingEngine.testing import CommandRunner, SubprocessRunner, run_build_and_test
from engines.CodingEngine.worktree import WorktreeManager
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


class EditNotAvailable(RuntimeError):
    """Raised when code edits are requested but no provider can produce them."""


class KnowledgeAccess(Protocol):
    """The knowledge collaborator an engine may use (PAF §5.3).

    Deliberately structural: the engine never imports ``knowledge``, so the
    layer can be replaced without touching a single engine.
    """

    def load(self, refs: Sequence[object]) -> List[object]:
        """Resolve context refs to notes (objects with ``title`` and ``body``)."""

    def record_experience(
        self,
        *,
        task_id: str,
        objective: str,
        summary: str,
        details: Dict[str, str] | None = None,
    ) -> object:
        """Archive what the finished task learned."""


class EditProvider(Protocol):
    """Turns a plan into concrete file edits.  Model-backed in production."""

    async def propose(
        self, context: EngineContext, analysis: Analysis, plan: Plan
    ) -> List[FileEdit]:
        """Return the edits that implement *plan*, or ``[]`` for none."""


class NullEditProvider:
    """Refuses to invent code; the engine then stops at the plan."""

    async def propose(
        self, context: EngineContext, analysis: Analysis, plan: Plan
    ) -> List[FileEdit]:
        raise EditNotAvailable("no edit provider configured")


class CallbackEditProvider:
    """Applies edits the *caller* authored (``context.options["edits"]``).

    This is how a conversation drives the engine: the model has already decided
    what the code should say, so it hands over concrete edits and the engine
    keeps the parts that must not be improvised — the permission ceiling, the
    worktree, the path-escape check, the unified diff and the build/test run.

    An edit is ``{"path": str, "content": str}`` or ``{"path": str, "delete": true}``.
    A malformed entry is a hard error rather than a silently skipped file.
    """

    def __init__(self, option_key: str = "edits") -> None:
        self._option_key = option_key

    async def propose(
        self, context: EngineContext, analysis: Analysis, plan: Plan
    ) -> List[FileEdit]:
        raw = context.options.get(self._option_key) or []
        if not isinstance(raw, list) or not raw:
            raise EditNotAvailable(f"options.{self._option_key} is empty")

        edits: List[FileEdit] = []
        for index, entry in enumerate(raw):
            if not isinstance(entry, dict):
                raise EditNotAvailable(f"edits[{index}] must be an object, got {type(entry).__name__}")
            path = str(entry.get("path") or "").strip()
            if not path:
                raise EditNotAvailable(f"edits[{index}].path is required")
            delete = bool(entry.get("delete", False))
            content = entry.get("content")
            old_string = entry.get("old_string")
            new_string = entry.get("new_string")
            replace_all = bool(entry.get("replace_all", False))
            is_fragment = old_string is not None

            # Two mutually exclusive forms: whole-file ``content``, or a
            # ``old_string`` / ``new_string`` splice.  Accepting both would
            # leave the outcome ambiguous, and ambiguity is the one thing an
            # editor must never invent.
            if is_fragment and content is not None:
                raise EditNotAvailable(
                    f"edits[{index}] gives both content and old_string; use content to replace "
                    "the whole file, or old_string + new_string to splice one region"
                )
            if not delete and not is_fragment and content is None:
                raise EditNotAvailable(
                    f"edits[{index}] needs content, old_string + new_string, or delete: true"
                )
            if is_fragment and new_string is None:
                raise EditNotAvailable(f"edits[{index}].new_string is required with old_string")
            if not is_fragment and new_string is not None:
                raise EditNotAvailable(f"edits[{index}].old_string is required with new_string")

            edits.append(
                FileEdit(
                    path=path,
                    content=None if (delete or is_fragment) else str(content),
                    old_string=old_string if is_fragment else None,
                    new_string=new_string if is_fragment else None,
                    replace_all=replace_all,
                    delete=delete,
                    rationale=str(entry.get("rationale") or ""),
                )
            )
        return edits


def todo_path(task_id: str) -> Path:
    """Where a task's todo list is persisted (outside the project tree)."""
    import hashlib

    digest = hashlib.sha1(str(task_id).encode("utf-8")).hexdigest()[:16]
    try:
        from hermes_constants import get_hermes_home

        return Path(get_hermes_home()) / "engines" / "todos" / f"{digest}.json"
    except Exception:  # noqa: BLE001 - no profile home: stay in-process only
        from pathlib import Path as _Path

        return _Path(tempfile.gettempdir()) / "paf-todos" / f"{digest}.json"


def _context_digest(context: EngineContext) -> tuple[str, int]:
    """Compacted transcript of the turns *before* the live window, plus the count."""
    history = list(getattr(context, "history", ()) or ())
    if not history:
        return "", 0
    keep_last = int((context.options or {}).get("history_keep_last") or 8)
    try:
        from engines.CodingEngine.compaction import from_history

        return from_history(history, keep_last=keep_last)
    except Exception:  # noqa: BLE001 - compaction must never fail a task
        logger.debug("context compaction skipped", exc_info=True)
        return "", 0


def _render_plan(
    plan: Plan,
    analysis: Analysis,
    knowledge: Sequence[object] = (),
    symbols: Optional[dict] = None,
    context_digest: str = "",
    todo_block: str = "",
) -> str:
    """Markdown plan artifact — the human-reviewable half of PAF §14-B."""
    lines = [
        f"# Development plan — {analysis.name or analysis.root}",
        "",
        f"**Objective:** {plan.objective}",
        "",
        f"**Summary:** {plan.summary}",
        "",
        f"**Actionable:** {'yes' if plan.actionable else 'no (plan only)'}",
        "",
    ]
    if context_digest:
        lines.extend(["## Prior context", "", context_digest, ""])
    if todo_block:
        lines.extend([todo_block, ""])
    lines.extend(["## Steps"])
    for step in plan.steps:
        target = f" `{step.target}`" if step.target else ""
        lines.append(f"{step.index}. **{step.action}**{target} — {step.detail}")
    lines.append("")
    lines.append("## Files in scope")
    lines.extend(f"- `{path}`" for path in plan.files_to_change) if plan.files_to_change else lines.append(
        "- _(none matched the objective)_"
    )
    lines.append("")
    lines.append("## Risks")
    lines.extend(f"- {risk}" for risk in plan.risks) if plan.risks else lines.append("- _(none identified)_")
    lines.append("")
    lines.append("## Test strategy")
    lines.extend(f"- `{item}`" for item in plan.test_strategy)
    if analysis.instructions:
        lines.extend(["", "## Project instructions", *[f"- `{name}`" for name in analysis.instructions]])
    if symbols and (symbols.get("definitions") or symbols.get("outline")):
        lines.extend(["", "## Symbols"])
        stats = symbols.get("stats") or {}
        if stats:
            lines.append(
                f"_{stats.get('symbols', 0)} symbols in {stats.get('files_parsed', 0)} "
                f"files ({stats.get('files_skipped', 0)} skipped)_"
            )
            lines.append("")
        for entry in symbols.get("definitions") or []:
            lines.append(f"- `{entry['name']}` — {entry['kind']} at `{entry['path']}:{entry['line']}`")
        for entry in symbols.get("outline") or []:
            lines.append(f"- `{entry['path']}`: " + ", ".join(entry["symbols"][:12]))
    if knowledge:
        lines.extend(["", "## Knowledge"])
        for note in knowledge:
            title = getattr(note, "title", "") or "note"
            body = str(getattr(note, "body", "")).strip()
            lines.extend([f"### {title}", "", body, ""])
    return "\n".join(lines) + "\n"


class CodingEngine:
    """First professional engine: software engineering tasks."""

    info = EngineInfo(
        engine_id="coding",
        name="Coding Engine",
        version=VERSION,
        capabilities=[
            EngineCapability.PROJECT_ANALYSIS,
            EngineCapability.PLANNING,
            EngineCapability.CODE_EDITING,
            EngineCapability.DIFF_REVIEW,
            EngineCapability.BUILD,
            EngineCapability.TEST,
            EngineCapability.GIT,
            EngineCapability.WORKTREE,
            EngineCapability.TASKS,
            EngineCapability.PARALLEL,
            EngineCapability.SUBAGENTS,
        ],
        description="Analyse, plan, edit, build and test a software project.",
    )

    def __init__(
        self,
        *,
        planner: Optional[PlanBuilder] = None,
        edit_provider: Optional[EditProvider] = None,
        runner: Optional[CommandRunner] = None,
        knowledge: Optional[KnowledgeAccess] = None,
        policy: Optional[object] = None,
        agents: Optional[object] = None,
    ) -> None:
        self._edit_provider = edit_provider
        self._knowledge = knowledge
        #: Optional :class:`~engines.CodingEngine.subagents.AgentDispatcher`.
        #: When supplied, *ready* todo items fan out as subagents; the engine
        #: owns the scheduling, the caller owns the agent runtime.
        self._agents = agents
        #: A :class:`~engines.CodingEngine.permissions.PermissionPolicy`.  ``None``
        #: keeps the historical behaviour (the four-level gate only); a policy adds
        #: per-path and per-command rules on top.
        self._policy = policy
        # Deterministic planning can scope a change but cannot write it, so an
        # edit objective is only actionable when an editor is actually wired in.
        self._planner = planner or DeterministicPlanner(
            requires_model_for_edits=edit_provider is None
        )
        base_runner: CommandRunner = runner or SubprocessRunner()
        self._runner = PolicyRunner(base_runner, policy) if policy is not None else base_runner

    # -- helpers ---------------------------------------------------------
    @staticmethod
    def _artifact(
        task_id: str,
        kind: ArtifactKind,
        content: str,
        *,
        media_type: str,
        title: str,
        metadata: Optional[dict] = None,
    ) -> Artifact:
        return Artifact(
            task_id=task_id,
            kind=kind,
            media_type=media_type,
            title=title,
            content=content,
            metadata=metadata or {},
        )

    def _load_knowledge(self, context: EngineContext) -> List[object]:
        """Notes referenced by the context, in order; a broken ref is skipped."""
        if self._knowledge is None or not context.knowledge:
            return []
        try:
            return list(self._knowledge.load(context.knowledge))
        except Exception:  # noqa: BLE001 - knowledge is an aid, never a precondition
            logger.exception("could not load knowledge for task %s", context.task_id)
            return []

    async def _need_approval(self, context: EngineContext) -> bool:
        return bool(context.options.get("require_approval", True))

    # -- run -------------------------------------------------------------
    async def run(
        self, context: EngineContext, emit: Emitter, control: ControlHandle
    ) -> EngineResult:
        result = await self._execute(context, emit, control)
        self._archive(context, result)
        return result

    def _archive(self, context: EngineContext, result: EngineResult) -> None:
        """Persist the task's experience (PAF §5.1) — best effort, never fatal."""
        if self._knowledge is None or result.state is not TaskState.COMPLETED:
            return
        try:
            self._knowledge.record_experience(
                task_id=context.task_id,
                objective=context.objective,
                summary=result.summary,
                details={
                    "project": context.project.path,
                    "result": json.dumps(result.data, indent=2, default=str)[:4000],
                },
            )
        except Exception:  # noqa: BLE001 - archiving must not fail a finished task
            logger.exception("could not archive experience for task %s", context.task_id)

    async def _execute(
        self, context: EngineContext, emit: Emitter, control: ControlHandle
    ) -> EngineResult:
        await control.checkpoint()
        task_id = context.task_id
        root = context.project.path or context.options.get("project_path", "")

        # --- 0. worktree isolation (optional) ---------------------------
        # Borrowed from xai-fast-worktree: a task may run in a throwaway
        # checkout so the user's working tree is never touched.
        worktree_info: Optional[dict] = None
        if context.options.get("worktree") and root:
            await emit.progress("creating isolated worktree", phase="worktree")
            report = await _in_thread(
                lambda: WorktreeManager(root).create(
                    f"task-{task_id}",
                    base=str(context.options.get("worktree_base") or "HEAD"),
                    copy_dirty=bool(context.options.get("worktree_copy_dirty", True)),
                )
            )
            if not report.ok or report.worktree is None:
                return EngineResult(
                    state=TaskState.FAILED,
                    summary="could not create an isolated worktree",
                    error={"code": "context_error", "message": report.error},
                )
            root = report.worktree.path
            worktree_info = report.wire()
            await emit.emit(
                EventType.TASK_PROGRESS,
                status=TaskState.RUNNING,
                data={"phase": "worktree", **worktree_info},
            )

        # --- A. project analysis ---------------------------------------
        await emit.progress("analysing project", phase="analysis")
        analysis = await _in_thread(analyse, root, context.objective)
        if analysis.notes and not analysis.file_count:
            return EngineResult(
                state=TaskState.FAILED,
                summary="project could not be analysed",
                error={"code": "context_error", "message": "; ".join(analysis.notes)},
            )

        # Symbol graph (borrowed from xai-codebase-graph): what is *in* the
        # project, and which definitions the objective points at.
        symbols = await _in_thread(_symbol_summary, root, analysis.relevant_files)

        await emit.emit(
            EventType.TASK_PROGRESS,
            status=TaskState.RUNNING,
            data={
                "phase": "analysis",
                "files": analysis.file_count,
                "lines": analysis.total_lines,
                "languages": analysis.languages,
                "relevant_files": analysis.relevant_files[:20],
                "symbols": symbols.get("stats", {}),
            },
        )

        # --- B. planning ----------------------------------------------
        await control.checkpoint()
        plan = await self._planner.build(context.objective, analysis)
        knowledge_notes = self._load_knowledge(context)
        # Compaction (xai-compaction-transcript): a long session's earlier turns
        # would otherwise be dropped silently.  Render them into the plan so the
        # plan is grounded in decisions the model can no longer see.
        context_digest, omitted = _context_digest(context)
        # Task-scoped todo (port of Grok Build's ``todo``): the plan is a
        # sequence, but a long run needs state that survives turns and restarts.
        todos = TodoList.from_plan(plan, task_id=task_id)
        if todos:
            todos.set_status(todos.items()[0].id, TodoStatus.COMPLETED)  # analysis
            for item in todos.items()[1:2]:
                todos.set_status(item.id, TodoStatus.IN_PROGRESS)
            try:
                todos.save(todo_path(task_id))
            except OSError:
                logger.debug("todo list not persisted", exc_info=True)

        # Opt-in subagent fan-out (Grok Build's ``task`` tool): independent
        # ready steps are delegated to the injected agent runtime before the
        # parent edits, so a multi-module task explores in parallel.  Costs one
        # model call per branch — never on by default.
        fan_out_report: Optional[dict] = None
        if self._agents is not None and (context.options or {}).get("fan_out"):
            from engines.CodingEngine.subagents import fan_out as _fan_out

            await emit.progress("delegating independent steps", phase="subagents")
            outcomes = await _fan_out(
                todos,
                self._agents,
                context=plan.summary,
                max_concurrency=int((context.options or {}).get("fan_out_concurrency") or 4),
                limit=(context.options or {}).get("fan_out_limit"),
            )
            fan_out_report = outcomes.wire()
            await emit.artifact(
                self._artifact(
                    task_id,
                    ArtifactKind.TASK_PLAN,
                    "```json\n" + json.dumps(fan_out_report, indent=2) + "\n```\n",
                    media_type="text/markdown",
                    title="Subagent report",
                )
            )

        plan_artifact = self._artifact(
            task_id,
            ArtifactKind.TASK_PLAN,
            _render_plan(plan, analysis, knowledge_notes, symbols, context_digest, todos.render()),
            media_type="text/markdown",
            title="Development plan",
            metadata={
                "history_turns_omitted": omitted,
                "todos": todos.progress(),
                "subagents": fan_out_report,
            },
        )
        await emit.artifact(plan_artifact)
        await emit.emit(
            EventType.TASK_PLAN_CREATED,
            status=TaskState.RUNNING,
            data={"plan": plan.model_dump(mode="json")},
        )

        # --- C. permission gate ---------------------------------------
        if not plan.actionable:
            return EngineResult(
                state=TaskState.COMPLETED,
                summary=plan.summary + " — plan only, no edits made",
                data={
                    "plan": plan.model_dump(mode="json"),
                    "analysis": _analysis_brief(analysis),
                    "context_digest": context_digest,
                    "edits_applied": 0,
                },
            )

        if not permission_at_least(context.permissions, PermissionLevel.CONTROLLED_EDIT):
            return EngineResult(
                state=TaskState.COMPLETED,
                summary=(
                    f"plan ready ({len(plan.files_to_change)} file(s) in scope); "
                    f"edit requires {PermissionLevel.CONTROLLED_EDIT.value} permission"
                ),
                data={
                    "plan": plan.model_dump(mode="json"),
                    "edits_applied": 0,
                    "context_digest": context_digest,
                    "history_turns_omitted": omitted,
                    "todos": todos.progress(),
                    "subagents": fan_out_report,
                },
            )

        if self._edit_provider is None:
            return EngineResult(
                state=TaskState.COMPLETED,
                summary="plan ready; no edit provider configured, so no files were modified",
                data={
                    "plan": plan.model_dump(mode="json"),
                    "edits_applied": 0,
                    "context_digest": context_digest,
                    "history_turns_omitted": omitted,
                    "todos": todos.progress(),
                    "subagents": fan_out_report,
                },
            )

        # --- D. approval ----------------------------------------------
        if await self._need_approval(context):
            await control.request_approval(
                emit,
                prompt=f"Apply {len(plan.files_to_change)} file change(s) to {analysis.name or analysis.root}?",
                details={"plan_summary": plan.summary, "files": plan.files_to_change[:20]},
            )

        # --- E. editing -----------------------------------------------
        await control.checkpoint()
        await emit.progress("applying edits", phase="editing")
        try:
            edits = await self._edit_provider.propose(context, analysis, plan)
        except EditNotAvailable as exc:
            return EngineResult(
                state=TaskState.FAILED,
                summary="edit provider unavailable",
                error={"code": "engine_error", "message": str(exc)},
            )

        if not edits:
            return EngineResult(
                state=TaskState.COMPLETED,
                summary="plan ready; the edit provider proposed no changes",
                data={
                    "plan": plan.model_dump(mode="json"),
                    "edits_applied": 0,
                    "context_digest": context_digest,
                    "history_turns_omitted": omitted,
                    "todos": todos.progress(),
                    "subagents": fan_out_report,
                },
            )

        # A policy narrows what the four-level gate allows: "controlled_edit"
        # permits edits in general, the rules decide *which paths*.
        if self._policy is not None:
            denied = [
                edit.path
                for edit in edits
                if self._policy.evaluate("edit", edit.path).action is Action.DENY
            ]
            if denied:
                return EngineResult(
                    state=TaskState.FAILED,
                    summary="refused edits outside the permission policy",
                    error={
                        "code": "permission_denied",
                        "message": "denied by rule: " + ", ".join(denied[:10]),
                    },
                )

        editor = Editor(analysis.root)
        try:
            diff = editor.apply(edits)
        except PathEscape as exc:
            return EngineResult(
                state=TaskState.FAILED,
                summary="refused an edit outside the project",
                error={"code": "permission_denied", "message": str(exc)},
            )
        except EditConflict as exc:
            # An old_string that matches nothing or several places is refused,
            # never guessed at — re-read the file and send a unique fragment.
            return EngineResult(
                state=TaskState.FAILED,
                summary="refused an ambiguous fragment edit",
                error={"code": "edit_conflict", "message": str(exc)},
            )

        hunks = [
            {"path": path, "hunks": [hunk.wire() for hunk in build_hunks(before, after)]}
            for path, before, after in _applied_edits(edits)
        ]
        await emit.artifact(
            self._artifact(
                task_id,
                ArtifactKind.CODE_DIFF,
                diff.unified,
                media_type="text/x-diff",
                title="Code diff",
                metadata={
                    "files": len(diff.files),
                    "additions": diff.additions,
                    "deletions": diff.deletions,
                    "hunks": hunks,
                    "summary": summarise_hunks(
                        [hunk for entry in hunks for hunk in _rebuild_hunks(entry["hunks"])]
                    ),
                },
            )
        )
        await emit.artifact(
            self._artifact(
                task_id, ArtifactKind.MODIFIED_FILES, json.dumps(diff.files, indent=2),
                media_type="application/json", title="Modified files",
            )
        )
        await emit.emit(
            EventType.ARTIFACT_UPDATED,
            status=TaskState.RUNNING,
            data={
                "phase": "editing",
                "files": diff.files,
                "additions": diff.additions,
                "deletions": diff.deletions,
            },
        )

        # --- F. build & test ------------------------------------------
        report: Optional[TestReport] = None
        if permission_at_least(context.permissions, PermissionLevel.BUILD_AND_TEST):
            await control.checkpoint()
            await emit.progress("building and testing", phase="testing")
            report = await run_build_and_test(analysis, self._runner)
            await self._record_report(task_id, report, emit)
            if not report.ok:
                return EngineResult(
                    state=TaskState.FAILED,
                    summary=f"build/test failed: {'; '.join(report.errors) or 'unknown error'}",
                    data={
                        "plan": plan.model_dump(mode="json"),
                        "diff": _diff_brief(diff),
                        "test_report": report.model_dump(mode="json"),
                    },
                    error={"code": "engine_error", "message": "; ".join(report.errors) or "build/test failed"},
                )

        # --- G. final report ------------------------------------------
        summary = (
            f"applied {len(diff.files)} file change(s) "
            f"(+{diff.additions}/-{diff.deletions})"
            + (f"; {report.passed} step(s) passed" if report else "; build/test not run")
        )
        final = _render_final(summary, plan, diff, report)
        await emit.artifact(
            self._artifact(
                task_id, ArtifactKind.FINAL_REPORT, final,
                media_type="text/markdown", title="Final report",
            )
        )
        return EngineResult(
            state=TaskState.COMPLETED,
            summary=summary,
            data={
                "plan": plan.model_dump(mode="json"),
                "diff": _diff_brief(diff),
                "test_report": report.model_dump(mode="json") if report else None,
                "context_digest": context_digest,
                "history_turns_omitted": omitted,
                "todos": todos.progress(),
                "subagents": fan_out_report,
            },
        )

    async def _record_report(self, task_id: str, report: TestReport, emit: Emitter) -> None:
        logs = "\n\n".join(
            f"$ {' '.join(result.command)}\n(exit {result.exit_code}, {result.duration_ms}ms)\n"
            f"{result.stdout}{result.stderr}"
            for result in report.commands
        )
        await emit.artifact(
            self._artifact(task_id, ArtifactKind.BUILD_LOG, logs, media_type="text/plain", title="Build log")
        )
        await emit.artifact(
            self._artifact(
                task_id,
                ArtifactKind.TEST_REPORT,
                json.dumps(report.model_dump(mode="json"), indent=2),
                media_type="application/json",
                title="Test report",
            )
        )


def _symbol_summary(root: str, relevant_files: Sequence[str]) -> dict:
    """Symbols for the project and for the files the objective points at.

    Best effort: an unindexable tree still yields an empty summary rather than
    failing the task (the plan is useful without it).
    """
    try:
        navigator, from_cache = build_navigator(root)
    except Exception:  # noqa: BLE001 - the graph is an aid, never a precondition
        logger.exception("symbol index failed for %s", root)
        return {}

    stats = navigator.stats()
    if not stats.get("files_parsed"):
        return {"stats": stats, "definitions": [], "outline": []}

    definitions = []
    seen = set()
    for path in list(relevant_files)[:8]:
        for symbol in navigator.outline(path)[:20]:
            key = (symbol.path, symbol.line)
            if key in seen:
                continue
            seen.add(key)
            definitions.append(
                {"name": symbol.qualified, "kind": symbol.kind, "path": symbol.path, "line": symbol.line}
            )

    outline = [
        {"path": path, "symbols": [symbol.name for symbol in navigator.outline(path)[:12]]}
        for path in list(relevant_files)[:5]
        if navigator.outline(path)
    ]
    return {"stats": stats, "definitions": definitions, "outline": outline, "from_cache": from_cache}


async def _in_thread(func, *args):
    """Run a blocking, read-only helper off the event loop."""
    import asyncio

    return await asyncio.to_thread(func, *args)


def _applied_edits(edits: Sequence[FileEdit]):
    """``(path, before, after)`` for edits that carry content."""
    for edit in edits:
        if edit.delete:
            continue
        yield edit.path, edit.original or "", edit.content or ""


def _rebuild_hunks(serialised: Sequence[dict]):
    """Re-hydrate hunks so ``summarise`` sees real objects."""
    from engines.CodingEngine.diffview import ChangeTag, DiffHunk, DiffLine

    rebuilt = []
    for entry in serialised:
        rebuilt.append(
            DiffHunk(
                old_start=entry["old_start"],
                old_count=entry["old_count"],
                new_start=entry["new_start"],
                new_count=entry["new_count"],
                lines=[
                    DiffLine(
                        text=line["text"],
                        tag=ChangeTag(line["tag"]),
                        old_line=line["old_line"],
                        new_line=line["new_line"],
                    )
                    for line in entry["lines"]
                ],
            )
        )
    return rebuilt


def _analysis_brief(analysis: Analysis) -> dict:
    return {
        "root": analysis.root,
        "files": analysis.file_count,
        "lines": analysis.total_lines,
        "languages": analysis.languages,
        "relevant_files": analysis.relevant_files,
    }


def _diff_brief(diff: DiffReport) -> dict:
    return {
        "files": diff.files,
        "additions": diff.additions,
        "deletions": diff.deletions,
    }


def _render_final(summary: str, plan: Plan, diff: DiffReport, report: Optional[TestReport]) -> str:
    lines = ["# Final report", "", summary, "", "## Files", *[f"- `{path}`" for path in diff.files]]
    if report is not None:
        lines.extend(["", "## Commands"])
        for result in report.commands:
            status = "ok" if result.ok else f"exit {result.exit_code}"
            lines.append(f"- `{' '.join(result.command)}` — {status} ({result.duration_ms}ms)")
    lines.extend(["", "## Risks remaining", *[f"- {risk}" for risk in plan.risks]])
    return "\n".join(lines) + "\n"


__all__ = [
    "CodingEngine",
    "EditProvider",
    "KnowledgeAccess",
    "EditNotAvailable",
    "NullEditProvider",
    "VERSION",
]
