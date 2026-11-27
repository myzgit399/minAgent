"""Coding Engine — the first professional engine (PAF §7).

Modules:
    models    — analysis / plan / edit / diff / test-report shapes
    project   — structure, manifests, dependencies, keyword search
    planner   — deterministic planning (``actionable=False`` instead of guessing)
    editor    — apply edits inside the project root and produce a unified diff
    testing   — allowlisted build & test commands with an injectable runner
    graph     — codebase symbol index + navigator (from ``xai-codebase-graph``)
    fuzzy     — fuzzy path matching (from ``xai-fuzzy-file-search``)
    gitstatus — structured ``git status`` (from ``xai-gix-status``)
    worktree  — isolated git worktrees (from ``xai-fast-worktree``)
    diffview  — line-tagged diff hunks with review context (from ``xai-grok-pager-diff``)
    engine    — ``CodingEngine``: the analysis → plan → edit → test pipeline
"""

from __future__ import annotations

from engines.CodingEngine.compaction import Turn, compact, render_files, render_segment
from engines.CodingEngine.diffview import (
    Attribution,
    ChangeTag,
    DiffHunk,
    DiffLine,
    attribute,
    build_hunks,
    hunks_to_patch,
    render_gutter,
    render_side_by_side,
)
from engines.CodingEngine.lsp_nav import Location, LspNavigator, SyncBridge, minagent_requestor
from engines.CodingEngine.parallel import (
    TaskOutcome,
    map_parallel,
    run_parallel,
    run_parallel_sync,
    summarise as summarise_outcomes,
)
from engines.CodingEngine.permissions import (
    Action,
    PermissionDenied,
    PermissionPolicy,
    Rule,
    Tool,
    Verdict,
    policy_for,
)
from engines.CodingEngine.sandbox import PolicyRunner, SandboxRunner, SandboxViolation, scrub_environment
from engines.CodingEngine.subagents import (
    AgentDispatcher,
    DelegateTaskDispatcher,
    FanOutReport,
    SubagentRequest,
    fan_out,
    fan_out_sync,
)
from engines.CodingEngine.todos import TodoCycle, TodoError, TodoItem, TodoList, TodoNotFound, TodoStatus
from engines.CodingEngine.editor import EditConflict, Editor, PathEscape, diff_files
from engines.CodingEngine.engine import (
    CallbackEditProvider,
    CodingEngine,
    EditNotAvailable,
    EditProvider,
    KnowledgeAccess,
    NullEditProvider,
    VERSION,
)
from engines.CodingEngine.fuzzy import FuzzyMatch, fuzzy_match, fuzzy_search
from engines.CodingEngine.gitstatus import (
    EntryKind,
    StatusEntry,
    StatusReport,
    changed_paths,
    compute_thread_limit,
    diff_stat,
    is_git_repo,
    status,
    thread_limit,
)
from engines.CodingEngine.graph import (
    CodeGraphIndex,
    IndexBuilder,
    Navigator,
    Reference,
    Symbol,
    build_navigator,
    get_cache_path,
    load_index,
    save_index,
)
from engines.CodingEngine.models import (
    Analysis,
    CommandResult,
    DiffReport,
    FileEdit,
    FileInfo,
    Language,
    Plan,
    PlanStep,
    TestReport,
)
from engines.CodingEngine.planner import DeterministicPlanner, PlanBuilder
from engines.CodingEngine.project import analyse, index_files, search
from engines.CodingEngine.testing import (
    CommandRunner,
    SubprocessRunner,
    plan_commands,
    run_build_and_test,
)
from engines.CodingEngine.worktree import (
    Worktree,
    WorktreeError,
    WorktreeManager,
    WorktreeReport,
)

__all__ = [
    "Analysis",
    "ChangeTag",
    "CodeGraphIndex",
    "CodingEngine",
    "CommandResult",
    "CommandRunner",
    "DeterministicPlanner",
    "DiffHunk",
    "DiffLine",
    "DiffReport",
    "EditNotAvailable",
    "EditProvider",
    "Editor",
    "EntryKind",
    "FileEdit",
    "FileInfo",
    "FuzzyMatch",
    "IndexBuilder",
    "KnowledgeAccess",
    "Language",
    "Navigator",
    "NullEditProvider",
    "PathEscape",
    "EditConflict",
    "Action",
    "Attribution",
    "Location",
    "LspNavigator",
    "PermissionDenied",
    "PermissionPolicy",
    "PolicyRunner",
    "Rule",
    "SandboxRunner",
    "SandboxViolation",
    "SyncBridge",
    "Tool",
    "Turn",
    "Verdict",
    "attribute",
    "compact",
    "minagent_requestor",
    "policy_for",
    "render_files",
    "render_gutter",
    "render_side_by_side",
    "render_segment",
    "scrub_environment",
    "TodoCycle",
    "TodoError",
    "TodoItem",
    "TodoList",
    "TodoNotFound",
    "TodoStatus",
    "TaskOutcome",
    "map_parallel",
    "run_parallel",
    "run_parallel_sync",
    "summarise_outcomes",
    "AgentDispatcher",
    "DelegateTaskDispatcher",
    "FanOutReport",
    "SubagentRequest",
    "fan_out",
    "fan_out_sync",
    "Plan",
    "PlanBuilder",
    "PlanStep",
    "Reference",
    "StatusEntry",
    "StatusReport",
    "SubprocessRunner",
    "Symbol",
    "TestReport",
    "VERSION",
    "Worktree",
    "WorktreeError",
    "WorktreeManager",
    "WorktreeReport",
    "analyse",
    "build_hunks",
    "build_navigator",
    "changed_paths",
    "compute_thread_limit",
    "diff_files",
    "diff_stat",
    "fuzzy_match",
    "fuzzy_search",
    "get_cache_path",
    "hunks_to_patch",
    "index_files",
    "is_git_repo",
    "load_index",
    "plan_commands",
    "run_build_and_test",
    "save_index",
    "search",
    "status",
    "thread_limit",
]
