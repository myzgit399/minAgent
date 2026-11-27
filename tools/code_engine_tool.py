"""``code_engine`` — run a software engineering task through the PAF Coding Engine.

This is the session-flow entry point (PAF §10): the model calls it during a
normal conversation, the Coding Engine analyses the project, plans, gates edits
behind a permission ceiling, builds and tests, and returns a reviewable diff.
The engine runs in its own process; this tool starts it on demand and attaches
to an already-running instance.

Two tools, deliberately separate:

* ``code_engine`` — **mutating** (or planning) work.  Runs a task, waits, and
  returns the plan / diff / test report.
* ``code_engine_query`` — **read-only** navigation over the same symbol graph
  and ``git status``.  No gateway, no task, no side effects, so a model can
  ask "where is X defined" cheaply.

Approval: the engine can park a task in ``WAITING_APPROVAL``, which needs a
human answer mid-run.  A tool call cannot answer that, so ``require_approval``
defaults to ``False`` here — the conversation *is* the approval step.  The
permission ceiling still applies, so ``read_only`` cannot write a byte.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, Dict, Optional

from tools.registry import registry

logger = logging.getLogger(__name__)

TOOLSET = "code_engine"

_PERMISSIONS = [
    "read_only",
    "plan",
    "controlled_edit",
    "build_and_test",
    "full_development",
]

#: Cap on how much artifact body one tool call returns to the model.  A diff of
#: a 4k-line file must not eat the context window.
MAX_ARTIFACT_CHARS = 24_000
MAX_ARTIFACTS = 8

#: Permissions that apply a change, so the call must carry the fragments.
_EDIT_REQUIRED = frozenset({"controlled_edit", "build_and_test", "full_development"})

#: Told to the model whenever the engine cannot serve the task.  minAgent is the
#: fallback (PAF §1.2): the engine is an execution path, never a gate.
_FALLBACK_HINT = (
    "The Code Engine is unavailable. Do not retry it in a loop: complete the task with "
    "patch / write_file / terminal, then tell the user the engine was unavailable."
)


def code_engine_enabled() -> bool:
    """Whether the Coding Engine is wired into this profile (``engines.enabled``)."""
    try:
        from hermes_cli.config import load_config_readonly

        config = load_config_readonly() or {}
    except Exception:  # noqa: BLE001 - a broken config must not hide the tool
        return True
    if not isinstance(config, dict):
        return True
    section = config.get("engines")
    if not isinstance(section, dict):
        return True
    return bool(section.get("enabled", True))


def _resolve_project(project_path: str) -> Path:
    """Absolute, existing directory — the engine refuses to analyse a non-directory."""
    path = Path(project_path).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    path = path.resolve()
    if not path.is_dir():
        raise ValueError(f"project_path is not a directory: {path}")
    return path


def _trim(body: str) -> tuple[str, bool]:
    """Cap an artifact body; the caller says whether it was truncated."""
    if len(body) <= MAX_ARTIFACT_CHARS:
        return body, False
    return body[:MAX_ARTIFACT_CHARS], True


async def _run_code_engine(args: Dict[str, Any], **_kwargs: Any) -> str:
    """Submit one task to the Coding Engine and return its report."""
    from engines.client import EngineClient, EngineClientError

    objective = str(args.get("objective") or "").strip()
    if not objective:
        return json.dumps({"success": False, "error": "objective is required"})

    try:
        project = _resolve_project(str(args.get("project_path") or ""))
    except ValueError as exc:
        return json.dumps({"success": False, "error": str(exc)})

    permissions = str(args.get("permissions") or "read_only").strip().lower()
    if permissions not in _PERMISSIONS:
        return json.dumps(
            {"success": False, "error": f"unknown permission {permissions!r}", "allowed": _PERMISSIONS}
        )

    # The engine plans, gates and verifies; the *model* writes the change.  Asking for a
    # writing permission without `edits` used to dead-end on the engine's own
    # "options.edits is empty", which tells the model nothing about the two-step shape.
    if permissions in _EDIT_REQUIRED and not args.get("edits"):
        return json.dumps(
            {
                "success": False,
                "error": "edits required",
                "detail": (
                    f"permissions={permissions!r} applies changes, but no `edits` were supplied. "
                    "Locate the code first (`code_engine_query` search / outline, or read_file), "
                    "then call again with `edits`: [{\"path\", \"old_string\", \"new_string\"}] "
                    "(fragment form, preferred) or [{\"path\": ..., \"content\": ...}] (whole file). "
                    "Use permissions=\"plan\" to get the plan alone."
                ),
                "project": str(project),
                "permissions": permissions,
                "fallback": _FALLBACK_HINT,
            }
        )

    options: Dict[str, Any] = {
        "require_approval": bool(args.get("require_approval", False)),
        "worktree": bool(args.get("worktree", False)),
        "worktree_base": str(args.get("worktree_base") or "HEAD"),
    }
    if args.get("commands"):
        options["commands"] = args["commands"]
    if args.get("edits"):
        options["edits"] = args["edits"]

    timeout = float(args.get("timeout_seconds") or 900.0)
    client = EngineClient()
    try:
        report = await client.run_task(
            objective=objective,
            project_path=str(project),
            permissions=permissions,
            task_id=str(args.get("task_id") or ""),
            options=options,
            timeout=timeout,
        )
    except EngineClientError as exc:
        logger.warning("code_engine task failed: %s", exc)
        return json.dumps(
            {
                "success": False,
                "error": str(exc),
                "project": str(project),
                "fallback": _FALLBACK_HINT,
            }
        )
    except Exception as exc:  # noqa: BLE001 - a tool must never take the turn down
        logger.exception("code_engine crashed")
        return json.dumps(
            {
                "success": False,
                "error": f"{type(exc).__name__}: {exc}",
                "project": str(project),
                "fallback": _FALLBACK_HINT,
            }
        )
    finally:
        await client.aclose()

    artifacts = []
    for artifact in (report.get("artifacts") or [])[:MAX_ARTIFACTS]:
        body, truncated = _trim(str(artifact.get("body") or ""))
        artifacts.append(
            {
                "kind": artifact.get("kind"),
                "title": artifact.get("title"),
                "media_type": artifact.get("media_type"),
                "size": artifact.get("size"),
                "truncated": truncated,
                "metadata": artifact.get("metadata") or {},
                "body": body,
            }
        )

    state = str(report.get("state") or "")
    return json.dumps(
        {
            "success": state == "COMPLETED",
            "state": state,
            "task_id": report.get("task_id"),
            "summary": report.get("summary"),
            "error": report.get("error"),
            "project": str(project),
            "permissions": permissions,
            "plan": (report.get("result") or {}).get("plan"),
            "diff": (report.get("result") or {}).get("diff"),
            "test_report": (report.get("result") or {}).get("test_report"),
            "artifacts": artifacts,
        },
        ensure_ascii=False,
    )


def _run_code_engine_query(args: Dict[str, Any], **_kwargs: Any) -> str:
    """Read-only navigation: symbol graph + git status, no engine process."""
    action = str(args.get("action") or "status").strip().lower()
    try:
        project = _resolve_project(str(args.get("project_path") or ""))
    except ValueError as exc:
        return json.dumps({"success": False, "error": str(exc)})

    try:
        if action == "status":
            report = status(project)
            return json.dumps({"success": True, "action": action, **report.wire()}, ensure_ascii=False)

        if action == "todos":
            # Task-scoped checklist (Grok Build's ``todo``): survives turns and
            # engine restarts, so a long refactor can be resumed by id.
            from engines.CodingEngine.engine import todo_path
            from engines.CodingEngine.todos import TodoList

            task_id = str(args.get("task_id") or "").strip()
            if not task_id:
                return json.dumps({"success": False, "error": "task_id is required for todos"})
            todos = TodoList.load(todo_path(task_id))
            if todos is None:
                return json.dumps({"success": False, "error": f"no todo list for task {task_id!r}"})
            return json.dumps(
                {
                    "success": True,
                    "action": action,
                    "task_id": task_id,
                    "progress": todos.progress(),
                    "items": [item.wire() for item in todos.order()],
                },
                ensure_ascii=False,
            )

        if action == "fuzzy_files":
            # Path search (Grok Build's ``xai-fuzzy-file-search``): no symbol
            # graph, no task — "which file did I mean" must stay cheap.
            query = str(args.get("query") or args.get("symbol") or "").strip()
            if not query:
                return json.dumps({"success": False, "error": "query is required for fuzzy_files"})
            from engines.CodingEngine.fuzzy import fuzzy_search
            from engines.CodingEngine.project import index_files

            candidates = [info.path for info in index_files(project)]
            matches = fuzzy_search(
                project, query, limit=int(args.get("limit") or 20), candidates=candidates
            )
            return json.dumps(
                {
                    "success": True,
                    "action": action,
                    "project": str(project),
                    "query": query,
                    "files": [match.wire() for match in matches],
                },
                ensure_ascii=False,
            )

        # Imported here, not at the top: a path search must not pull in the
        # symbol-graph machinery (and its profile-home import chain).
        from engines.CodingEngine import build_navigator, status

        navigator, from_cache = build_navigator(str(project))
        payload: Dict[str, Any] = {
            "success": True,
            "action": action,
            "project": str(project),
            "cached": from_cache,
        }

        if action == "stats":
            payload.update(navigator.stats())
        elif action == "search":
            query = str(args.get("symbol") or "").strip()
            if not query:
                return json.dumps({"success": False, "error": "symbol is required for search"})
            payload["symbols"] = [symbol.wire() for symbol in navigator.search(query, limit=int(args.get("limit") or 30))]
        elif action == "goto_definition":
            name = str(args.get("symbol") or "").strip()
            if not name:
                return json.dumps(
                    {"success": False, "error": "symbol is required for goto_definition"}
                )
            payload.update(navigator.goto_definition(name).wire())
        elif action == "find_references":
            name = str(args.get("symbol") or "").strip()
            if not name:
                return json.dumps(
                    {"success": False, "error": "symbol is required for find_references"}
                )
            payload.update(navigator.find_references(name, limit=int(args.get("limit") or 100)).wire())
        elif action == "outline":
            path = str(args.get("path") or "").strip()
            if not path:
                return json.dumps({"success": False, "error": "path is required for outline"})
            payload["path"] = path
            payload["symbols"] = [symbol.wire() for symbol in navigator.outline(path)]
        else:
            return json.dumps(
                {
                    "success": False,
                    "error": f"unknown action {action!r}",
                    "allowed": [
                        "status",
                        "stats",
                        "search",
                        "goto_definition",
                        "find_references",
                        "outline",
                        "fuzzy_files",
                        "todos",
                    ],
                }
            )
        return json.dumps(payload, ensure_ascii=False)
    except Exception as exc:  # noqa: BLE001 - a query must never take the turn down
        logger.exception("code_engine_query failed")
        return json.dumps(
            {"success": False, "error": f"{type(exc).__name__}: {exc}", "fallback": _FALLBACK_HINT}
        )


_CODE_ENGINE_SCHEMA = {
    "name": "code_engine",
    "description": (
        "Run a software engineering task through the Code Engine. It analyses the project, "
        "writes a plan, gates code edits behind a permission ceiling, builds and tests, and "
        "returns a reviewable diff. Use this for multi-file coding work "
        "(implement/refactor/fix/test) rather than editing files one at a time. Returns plan, "
        "diff, test report and artifacts."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "objective": {
                "type": "string",
                "description": "The development task in one or two sentences (what to change and why).",
            },
            "project_path": {
                "type": "string",
                "description": "Absolute path of the project directory to work in.",
            },
            "permissions": {
                "type": "string",
                "enum": _PERMISSIONS,
                "description": (
                    "Permission ceiling for this task. read_only/plan only analyse and plan; "
                    "controlled_edit may write files; build_and_test may also run the build and "
                    "test commands. Default read_only."
                ),
            },
            "edits": {
                "type": "array",
                "description": (
                    "The concrete file edits to apply (required for controlled_edit and above). "
                    "The engine applies them inside the project (or worktree), refuses path escapes, "
                    "and returns a unified diff plus the build/test report. Each entry takes ONE of "
                    "two forms: a fragment splice "
                    "{\"path\": \"src/x.py\", \"old_string\": \"exact text to replace\", "
                    "\"new_string\": \"replacement\"} — or a whole-file replacement "
                    "{\"path\": \"src/x.py\", \"content\": \"...\"} — or "
                    "{\"path\": \"src/old.py\", \"delete\": true}. Prefer the fragment form: it "
                    "costs one line of output instead of the whole file, and an old_string that "
                    "matches nothing or several places is refused (add context, or set "
                    "\"replace_all\": true) rather than guessed at."
                ),
                "items": {
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "Project-relative file path."},
                        "old_string": {
                            "type": "string",
                            "description": (
                                "Fragment form: the exact existing text to replace. Must match "
                                "exactly one place unless replace_all is true."
                            ),
                        },
                        "new_string": {
                            "type": "string",
                            "description": "Fragment form: the text that replaces old_string.",
                        },
                        "replace_all": {
                            "type": "boolean",
                            "description": "Fragment form: replace every occurrence of old_string. Default false.",
                        },
                        "content": {"type": "string", "description": "Whole-file form: full new file content."},
                        "delete": {"type": "boolean", "description": "Delete the file instead."},
                        "rationale": {"type": "string", "description": "Why this file changes."},
                    },
                    "required": ["path"],
                },
            },
            "worktree": {
                "type": "boolean",
                "description": "Run in an isolated git worktree so the working tree is untouched. Default false.",
            },
            "worktree_base": {
                "type": "string",
                "description": "Git ref the worktree is created from. Default HEAD.",
            },
            "require_approval": {
                "type": "boolean",
                "description": (
                    "Ask the engine to pause for explicit approval before editing. Leave false: "
                    "the conversation already is the approval step, and a tool call cannot answer a "
                    "mid-run approval prompt."
                ),
            },
            "timeout_seconds": {
                "type": "number",
                "description": "How long to wait for the task to finish. Default 900.",
            },
        },
        "required": ["objective", "project_path"],
    },
}

_CODE_ENGINE_QUERY_SCHEMA = {
    "name": "code_engine_query",
    "description": (
        "Read-only code navigation for a project. Query git status, symbol index stats, symbol "
        "search, go-to-definition, find-references and file outline. Cheap and side-effect free — "
        "prefer it over reading whole files when locating code."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "project_path": {
                "type": "string",
                "description": "Absolute path of the project directory.",
            },
            "action": {
                "type": "string",
                "enum": [
                    "status",
                    "stats",
                    "search",
                    "goto_definition",
                    "find_references",
                    "outline",
                    "fuzzy_files",
                    "todos",
                ],
                "description": "Which query to run. Default status.",
            },
            "symbol": {
                "type": "string",
                "description": "Symbol name (search / goto_definition / find_references).",
            },
            "task_id": {
                "type": "string",
                "description": "Engine task id (todos): read that task's checklist.",
            },
            "query": {
                "type": "string",
                "description": "Fuzzy file-path query (fuzzy_files), e.g. 'apihndlr' finds src/demo/http_api_handler.py.",
            },
            "path": {
                "type": "string",
                "description": "Project-relative file path (outline).",
            },
            "limit": {
                "type": "integer",
                "description": "Maximum results. Default 30 (search) / 100 (find_references).",
            },
        },
        "required": ["project_path"],
    },
}

registry.register(
    name="code_engine",
    toolset=TOOLSET,
    schema=_CODE_ENGINE_SCHEMA,
    handler=_run_code_engine,
    check_fn=code_engine_enabled,
    is_async=True,
    description="Run a software engineering task through the Code Engine",
    emoji="🛠",
    max_result_size_chars=120_000,
)

registry.register(
    name="code_engine_query",
    toolset=TOOLSET,
    schema=_CODE_ENGINE_QUERY_SCHEMA,
    handler=_run_code_engine_query,
    check_fn=code_engine_enabled,
    description="Read-only code navigation (symbols, references, git status)",
    emoji="🔎",
    max_result_size_chars=60_000,
)
