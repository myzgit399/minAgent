"""Read-only structured diff review for the agent (native migration of ``engines/CodingEngine/diffview``).

``diffview`` already builds line-tagged hunks, attributes them and renders a
gutter, but nothing in ``tools/`` imports it, so an agent cannot call it.
``working_diff`` collects raw unified-diff text but is unregistered and carries
neither structure nor authorship. This module bridges them: collect through
``working_diff`` (git index/worktree vs HEAD), parse into ``diffview`` hunks
with old/new line numbers, then attribute each hunk to ``agent`` (a path the
agent's session edit record says it wrote) or ``external`` (uncommitted work
that was already in the user's worktree).

No writes, no shell, no side effects: every git call goes through the hardened
``working_diff`` helper (argv list, ``shell=False``, filter/hook/credential
drivers disabled).
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

from tools.registry import registry

TOOLSET = "coding_native"

# Bounds so a giant dirty monorepo cannot flood the model's context.
_DEFAULT_MAX_HUNKS = 100
_MAX_LINES_PER_HUNK = 2000

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_GIT_HEADER_RE = re.compile(r"^diff --git a/(.+?) b/(.+)$")


def _resolve_project(raw: str) -> Path:
    path = Path(os.path.expanduser(str(raw or "")))
    if not path.is_absolute():
        path = Path.cwd() / path
    path = path.resolve()
    if not path.is_dir():
        raise ValueError(f"project_path is not a directory: {path}")
    return path


def _norm(path: str, cwd: str) -> str:
    """Comparison key for a path: absolute, case-folded on Windows, forward slashes."""
    p = os.path.expanduser(str(path))
    if not os.path.isabs(p):
        p = os.path.join(cwd, p)
    return os.path.normcase(os.path.normpath(p)).replace("\\", "/")


def _rel(path: str, cwd: str) -> str:
    """Human-facing path relative to the project root (forward slashes)."""
    try:
        return Path(os.path.normpath(os.path.join(cwd, path))).relative_to(cwd).as_posix()
    except (ValueError, TypeError):
        return str(path).replace("\\", "/")


def _header_path(line: str) -> Optional[str]:
    """Path from a ``diff --git a/x b/y`` header (b-side, or a-side for deletions)."""
    m = _GIT_HEADER_RE.match(line.rstrip("\r\n"))
    if not m:
        return None
    b = m.group(2)
    return b if b != "/dev/null" else m.group(1)


def _parse_unified(diff_text: str, cwd: str, *, cap: int) -> Tuple[List[Tuple[str, Any]], bool]:
    """Parse unified-diff text into ``(rel_path, DiffHunk)`` pairs.

    Line numbers come from the ``@@ -old,count +new,count @@`` headers and the
    per-line +/-/space prefixes, so they are the real file positions (unlike a
    text-to-text ``build_hunks``, which cannot know where a git hunk landed).
    """
    from engines.CodingEngine.diffview import ChangeTag, DiffHunk, DiffLine

    out: List[Tuple[str, Any]] = []
    current_rel = ""
    hunk = None
    old_cur = new_cur = 0
    truncated = False

    def flush() -> None:
        nonlocal hunk
        if hunk is not None:
            hunk.lines = hunk.lines[:_MAX_LINES_PER_HUNK]
            out.append((current_rel, hunk))
            hunk = None

    for raw in diff_text.splitlines(keepends=True):
        line = raw.rstrip("\r\n")
        if line.startswith("diff --git "):
            flush()
            current_rel = _header_path(line) or ""
            continue
        if line.startswith("--- ") and line[4:] != "/dev/null":
            # Deleted file: the b-side is /dev/null, so take the a-side path.
            if not current_rel or line.startswith("--- /dev/null"):
                candidate = line[4:]
                current_rel = candidate[2:] if candidate.startswith("a/") else candidate
            continue
        if line.startswith("+++ "):
            value = line[4:]
            if value != "/dev/null":
                current_rel = value[2:] if value.startswith("b/") else value
            continue
        m = _HUNK_RE.match(line)
        if m:
            flush()
            if len(out) >= cap:
                truncated = True
                break
            old_start = int(m.group(1))
            old_count = int(m.group(2) or 1)
            new_start = int(m.group(3))
            new_count = int(m.group(4) or 1)
            hunk = DiffHunk(
                old_start=old_start, old_count=old_count,
                new_start=new_start, new_count=new_count,
            )
            # ``diffview.attribute`` reads ``hunk.path``; keep the same key form
            # as the agent edit-record paths so the library comparison matches.
            hunk.path = _norm(current_rel, cwd)
            old_cur, new_cur = old_start, new_start
            continue
        if hunk is None:
            continue
        if line.startswith("\\"):  # "\ No newline at end of file"
            continue
        if line.startswith("+"):
            hunk.lines.append(DiffLine(text=raw[1:], tag=ChangeTag.INSERT, new_line=new_cur))
            new_cur += 1
        elif line.startswith("-"):
            hunk.lines.append(DiffLine(text=raw[1:], tag=ChangeTag.DELETE, old_line=old_cur))
            old_cur += 1
        else:
            text = raw[1:] if line.startswith(" ") else raw
            hunk.lines.append(
                DiffLine(text=text, tag=ChangeTag.EQUAL, old_line=old_cur, new_line=new_cur))
            old_cur += 1
            new_cur += 1
    flush()
    return out, truncated


def _session_edited(task_id: str, cwd: str, changed: Set[str]) -> Set[str]:
    """Paths in *changed* this task wrote this session, via ``file_state``.

    ``note_write`` is called by the file tools on every successful edit, so the
    registry's last-writer map is the in-process record this session's edits.
    """
    if not task_id or not changed:
        return set()
    try:
        from tools import file_state

        registry_obj = file_state.get_registry()
        lock = getattr(registry_obj, "_state_lock", None)
        if lock is not None:
            with lock:
                writers = list(getattr(registry_obj, "_last_writer", {}).items())
        else:
            writers = list(getattr(registry_obj, "_last_writer", {}).items())
        return {
            norm for path, (writer, _ts) in writers
            if writer == task_id and (norm := _norm(path, cwd)) in changed
        }
    except Exception:
        return set()


def structured_diff(args: Dict[str, Any], **_kwargs: Any) -> str:
    """Collect the working diff and return structured, attributed hunks."""
    try:
        project = _resolve_project(str(args.get("project_path") or ""))
        cwd = str(project)
        mode = str(args.get("mode") or "all")
        cap = int(args.get("max_hunks") or _DEFAULT_MAX_HUNKS)
        if cap < 1:
            return json.dumps({"success": False, "error": "max_hunks must be >= 1"})

        from tools.working_diff import collect_working_diff

        collected = collect_working_diff(cwd, mode=mode)
        if not collected.get("success"):
            return json.dumps(collected, ensure_ascii=False)

        # git index/HEAD is the diff base: mode="all" is worktree+index vs HEAD.
        staged = collect_working_diff(cwd, mode="staged")
        staged_paths = set()
        if staged.get("success"):
            for line in str(staged.get("diff") or "").splitlines():
                if line.startswith("+++ b/"):
                    staged_paths.add(_norm(line[6:], cwd))

        pairs, truncated = _parse_unified(str(collected.get("diff") or ""), cwd, cap=cap)
        # hunk.path is the normalized comparison key (same form as file_state's
        # resolved paths); use it for the attribution set so explicit paths and
        # session-edit records compare like for like.
        changed = {getattr(hunk, "path", "") for _path, hunk in pairs}
        explicit = {
            _norm(p, cwd) for p in (args.get("agent_edited_paths") or []) if str(p).strip()
        }
        task_id = str(args.get("task_id") or "").strip()
        edited = (explicit | _session_edited(task_id, cwd, changed)) & changed

        from engines.CodingEngine.diffview import (
            attribute,
            render_gutter,
            render_side_by_side,
            summarise,
        )

        # Optional read-only render mode. ``gutter`` is already emitted for every
        # hunk (kept for backwards compatibility); ``side_by_side`` pairs the
        # old/new columns using the pure ``diffview.render_side_by_side``. The
        # frontend review panel renders a unified view only, so the agent can
        # ask for a split view here without any UI change or side effect.
        render_mode = str(args.get("render") or "gutter").strip().lower()
        if render_mode not in {"gutter", "side_by_side", "none"}:
            return json.dumps({
                "success": False,
                "error": "render must be one of gutter, side_by_side, none",
            })
        render_width = min(max(10, int(args.get("render_width") or 72)), 400)

        hunks = [hunk for _path, hunk in pairs]
        attribute(hunks, edited_paths=edited)

        wire_hunks = []
        for path, hunk in pairs:
            item = hunk.wire()
            item["path"] = _rel(path, cwd)
            item["staged"] = getattr(hunk, "path", "") in staged_paths
            item["gutter"] = render_gutter([hunk])
            item["side_by_side"] = render_side_by_side([hunk], width=render_width)
            wire_hunks.append(item)

        per_file: Dict[str, dict] = {}
        for item in wire_hunks:
            entry = per_file.setdefault(item["path"], {
                "path": item["path"], "additions": 0, "deletions": 0, "hunks": 0,
                "attribution": item["attribution"], "staged": item["staged"],
            })
            entry["additions"] += item["additions"]
            entry["deletions"] += item["deletions"]
            entry["hunks"] += 1
            if item["attribution"] == "agent":
                entry["attribution"] = "agent"
        summary = summarise(hunks)
        summary["files"] = len(per_file)
        attribution_counts = {
            "agent": sum(1 for h in hunks if h.attribution.value == "agent"),
            "external": sum(1 for h in hunks if h.attribution.value == "external"),
        }

        return json.dumps({
            "success": True,
            "project": cwd,
            "mode": mode,
            "source": "tools.working_diff.collect_working_diff",
            "attribution_basis": (
                "agent = path in this session's edit record (agent_edited_paths or "
                "file_state note_write for task_id); external = other uncommitted work "
                "against the git index/HEAD base"
            ),
            "summary": summary,
            "attribution": attribution_counts,
            "files": list(per_file.values()),
            "hunks": wire_hunks,
            "gutter": render_gutter(hunks),
            "render": render_mode,
            "side_by_side": (
                render_side_by_side(hunks, width=render_width)
                if render_mode == "side_by_side" else ""
            ),
            "stat": collected.get("stat", ""),
            "empty": bool(collected.get("empty")),
            "untracked": collected.get("untracked", []),
            "truncated": truncated,
        }, ensure_ascii=False)
    except Exception as exc:  # noqa: BLE001 - a tool must never crash the agent
        return json.dumps(
            {"success": False, "error": f"{type(exc).__name__}: {exc}"},
            ensure_ascii=False,
        )


registry.register(
    name="structured_diff",
    toolset=TOOLSET,
    schema={
        "name": "structured_diff",
        "description": (
            "Structured git diff review with line numbers and agent/external attribution. "
            "Read-only. Returns hunks tagged equal/delete/insert with old/new line numbers, "
            "addition/deletion counts, and which changes this agent made versus pre-existing "
            "uncommitted user work. Diff base is the git index/HEAD (mode: working/staged/all)."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "project_path": {
                    "type": "string",
                    "description": "Path of the project directory (default: current directory).",
                },
                "mode": {
                    "type": "string",
                    "enum": ["working", "staged", "all"],
                    "description": "Diff base; 'all' (default) compares worktree+index to HEAD.",
                },
                "agent_edited_paths": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Paths this agent edited this session; counted as 'agent'.",
                },
                "task_id": {
                    "type": "string",
                    "description": "Optional task id to auto-detect session edits from file_state.",
                },
                "max_hunks": {
                    "type": "integer",
                    "description": "Maximum hunks to return (default 100).",
                },
                "render": {
                    "type": "string",
                    "enum": ["gutter", "side_by_side", "none"],
                    "description": (
                        "Read-only render mode: 'gutter' (default, line numbers), "
                        "'side_by_side' (old|new columns), or 'none'. Each hunk also "
                        "always carries gutter and side_by_side text."
                    ),
                },
                "render_width": {
                    "type": "integer",
                    "description": "Total character width of a side-by-side view (default 72, 10-400).",
                },
            },
            "required": [],
        },
    },
    handler=structured_diff,
    description="Structured git diff with line numbers and agent/external attribution",
    emoji="📑",
    max_result_size_chars=60_000,
)

__all__ = ["TOOLSET", "structured_diff"]
