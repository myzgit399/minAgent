"""Native git worktree tools (create / list / remove / gc / usage).

Thin, lazy wrappers over ``engines.CodingEngine.worktree.WorktreeManager``.
Importing this module only registers schemas; the engine is imported inside
each handler, so the worktree machinery is loaded on first use, not at boot.

Worktrees always live in a sibling ``<repo>.paf-worktrees`` directory (never
inside the repository). Every caller-supplied name/path is validated before it
reaches git, and removal refuses dirty trees instead of force-deleting them.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Callable, Dict

from tools.registry import registry

TOOLSET = "coding_native"
_SAFE_NAME = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
_GC_DEFAULT_AGE = 24 * 3600


# -- validation helpers ----------------------------------------------------


def _resolve_project(raw: str) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    path = path.resolve()
    if not path.is_dir():
        raise ValueError(f"project_path is not a directory: {path}")
    return path


def _managed_root(manager: Any) -> Path:
    from engines.CodingEngine.worktree import WORKTREE_DIR_SUFFIX

    return (manager.parent / f"{manager.repo.name}{WORKTREE_DIR_SUFFIX}").resolve()


def _manager(project_path: str) -> Any:
    """Build a WorktreeManager after asserting its root is outside the repo."""
    from engines.CodingEngine.worktree import WorktreeManager

    manager = WorktreeManager(_resolve_project(str(project_path or "")))
    root = _managed_root(manager)
    try:
        root.relative_to(manager.repo)
    except ValueError:
        pass  # outside the repository: the only allowed layout
    else:
        raise ValueError("managed worktree root would be inside the repository")
    return manager


def _validate_name(name: Any) -> str:
    if not isinstance(name, str) or not _SAFE_NAME.fullmatch(name) or name in (".", ".."):
        raise ValueError("invalid worktree name (1-64 chars from A-Z a-z 0-9 . _ -)")
    return name


def _resolve_target(manager: Any, name_or_path: Any) -> Path:
    """Resolve a remove target to a DIRECT child of the managed root only."""
    raw = str(name_or_path or "")
    if not raw:
        raise ValueError("name is required")
    root = _managed_root(manager)
    candidate = Path(raw).expanduser()
    if candidate.is_absolute():
        candidate = candidate.resolve()
        try:
            rel = candidate.relative_to(root)
        except ValueError as exc:
            raise ValueError("absolute worktree path is outside the managed root") from exc
        if len(rel.parts) != 1 or rel.parts[0] in (".", "..", ".lock"):
            raise ValueError("worktree path must be a direct child of the managed root")
        return candidate
    _validate_name(raw)
    return manager.worktree_path(raw)


def _dirty_paths(path: Path) -> list[str]:
    """Uncommitted paths in a worktree; an unreadable status fails closed."""
    from engines.CodingEngine.gitstatus import status

    report = status(path, timeout=30)
    if not report.ok:
        return [f"<status unavailable: {report.error or 'unknown'}>"]
    return [entry.path for entry in report.entries]


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    return bool(value)


def _as_float(value: Any, default: float) -> float:
    try:
        return float(value) if value is not None else default
    except (TypeError, ValueError):
        return default


# -- action implementation -------------------------------------------------


def _run_action(action: str, args: Dict[str, Any]) -> dict:
    if action == "create":
        manager = _manager(args.get("project_path", ""))
        name = _validate_name(args.get("name", ""))
        report = manager.create(
            name,
            base=str(args.get("base") or "HEAD"),
            branch=args.get("branch") or None,
            copy_dirty=_as_bool(args.get("copy_dirty"), False),
            timeout=_as_float(args.get("timeout_seconds"), 120.0),
        )
        return {"success": report.ok, "action": "create", **report.wire()}

    if action == "list":
        manager = _manager(args.get("project_path", ""))
        items = []
        for worktree in manager.list():
            wire = worktree.wire()
            # git porcelain emits forward slashes on Windows; normalise to the
            # same resolved native form that create/remove use.
            wire["path"] = str(Path(wire["path"]).resolve())
            items.append(wire)
        return {
            "success": True,
            "action": "list",
            "managed_root": str(_managed_root(manager)),
            "count": len(items),
            "worktrees": items,
        }

    if action == "remove":
        manager = _manager(args.get("project_path", ""))
        target = _resolve_target(manager, args.get("name", ""))
        if not target.exists():
            return {"success": False, "action": "remove", "error": f"worktree does not exist: {target}"}
        dirty = _dirty_paths(target)
        if dirty:
            return {
                "success": False,
                "action": "remove",
                "removed": False,
                "dirty": True,
                "dirty_paths": dirty[:50],
                "error": "refusing to remove worktree with uncommitted work; commit, stash or archive it first",
            }
        removed = manager.remove(str(target), force=False)
        return {"success": removed, "action": "remove", "removed": removed, "path": str(target)}

    if action == "gc":
        manager = _manager(args.get("project_path", ""))
        age = _as_float(args.get("max_age_seconds"), _GC_DEFAULT_AGE)
        dry_run = _as_bool(args.get("dry_run"), False)
        # Reuse the engine's mtime-based age verdict, but re-check dirt before
        # deleting: the engine's gc force-removes aged trees, which would lose
        # uncommitted work whose mtime happens to be old.
        preview = manager.gc(max_age_seconds=age, dry_run=True)
        candidates = list(preview["removed"])
        kept = list(preview["kept"])
        protected: list[dict] = []
        safe: list[str] = []
        for name in candidates:
            dirty = _dirty_paths(manager.worktree_path(name))
            if dirty:
                protected.append({"name": name, "dirty_paths": dirty[:20]})
                kept.append(name)
            else:
                safe.append(name)
        removed: list[str] = []
        if not dry_run:
            with manager.locked():
                for name in safe:
                    if manager.remove(str(manager.worktree_path(name)), force=False):
                        removed.append(name)
                    else:
                        kept.append(name)
                manager.cleanup()
        else:
            removed = list(safe)
        return {
            "success": True,
            "action": "gc",
            "root": preview["root"],
            "removed": removed,
            "kept": kept,
            "protected": protected,
            "dry_run": dry_run,
        }

    if action == "usage":
        manager = _manager(args.get("project_path", ""))
        name = str(args.get("name") or "").strip()
        usage = manager.usage(_validate_name(name)) if name else manager.total_usage()
        return {"success": True, "action": "usage", **usage}

    raise ValueError(f"unknown worktree action: {action}")


def _make_handler(action: str) -> Callable[..., str]:
    def handler(args: Dict[str, Any], **_kwargs: Any) -> str:
        try:
            return json.dumps(_run_action(action, args), ensure_ascii=False)
        except Exception as exc:  # a tool must never crash the agent
            return json.dumps(
                {"success": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False
            )

    return handler


# -- schema helpers --------------------------------------------------------


def _schema(name: str, description: str, extra: dict, required: tuple = ("project_path",)) -> dict:
    properties = {
        "project_path": {
            "type": "string",
            "description": "Absolute path of the existing git repository.",
        }
    }
    properties.update(extra)
    return {
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": list(required),
        },
    }


_NAME = {"type": "string", "description": "Worktree name (1-64 safe chars), or an absolute path under the managed root for removal."}


# -- registration (module body: picked up by registry discovery) -----------

registry.register(
    name="worktree_create",
    toolset=TOOLSET,
    schema=_schema(
        "worktree_create",
        "Create an isolated git worktree outside the repository. "
        "Returns its path, branch, commit and any copied dirty files.",
        {
            "name": {"type": "string", "description": "Worktree name (1-64 chars from A-Z a-z 0-9 . _ -)."},
            "base": {"type": "string", "description": "Base ref or commit (default HEAD)."},
            "branch": {"type": "string", "description": "Branch name (default paf/<name>)."},
            "copy_dirty": {"type": "boolean", "description": "Copy uncommitted tracked files into the tree (default false)."},
            "timeout_seconds": {"type": "number", "description": "Git subprocess timeout (default 120s)."},
        },
        ("project_path", "name"),
    ),
    handler=_make_handler("create"),
    description="Create an isolated git worktree",
    emoji="🌱",
    max_result_size_chars=20_000,
)

registry.register(
    name="worktree_list",
    toolset=TOOLSET,
    schema=_schema(
        "worktree_list",
        "List git worktrees known to a repository. "
        "Excludes the main checkout and reports the managed root.",
        {},
    ),
    handler=_make_handler("list"),
    description="List repository git worktrees",
    emoji="📋",
    max_result_size_chars=20_000,
)

registry.register(
    name="worktree_remove",
    toolset=TOOLSET,
    schema=_schema(
        "worktree_remove",
        "Remove a clean worktree; refuse when it has uncommitted work. "
        "Accepts a name or an absolute path under the managed root.",
        {"name": _NAME},
        ("project_path", "name"),
    ),
    handler=_make_handler("remove"),
    description="Remove a clean git worktree safely",
    emoji="🗑️",
    max_result_size_chars=20_000,
)

registry.register(
    name="worktree_gc",
    toolset=TOOLSET,
    schema=_schema(
        "worktree_gc",
        "Garbage-collect aged, clean worktrees. "
        "Dirty trees are kept; dry_run previews without touching disk.",
        {
            "max_age_seconds": {"type": "number", "description": "Collect trees idle longer than this (default 86400s)."},
            "dry_run": {"type": "boolean", "description": "Report what would be removed without deleting (default false)."},
        },
    ),
    handler=_make_handler("gc"),
    description="Garbage-collect aged clean worktrees",
    emoji="🧹",
    max_result_size_chars=20_000,
)

registry.register(
    name="worktree_usage",
    toolset=TOOLSET,
    schema=_schema(
        "worktree_usage",
        "Report disk usage of one worktree or all of them. "
        "Omit name to aggregate the whole managed root.",
        {"name": {"type": "string", "description": "Worktree name; omit to report total usage."}},
    ),
    handler=_make_handler("usage"),
    description="Report worktree disk usage",
    emoji="📊",
    max_result_size_chars=20_000,
)
