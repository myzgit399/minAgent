"""Todo tool: in-memory, revisioned task list for multi-step work. State lives on the
AIAgent (one per session), is re-injected after context compression, and every write bumps
a monotonic revision so UI clients can reject stale updates. One ``todo_list`` tool: pass
``todos`` to write, omit to read; every call returns the full list. No system-prompt mutation.

Dependency-aware extension (port of ``engines/CodingEngine/todos.py``): items may declare
``depends_on``; :meth:`TodoStore.ready` answers which pending items can start now, and
:meth:`TodoStore.ordered` returns a topological order. Dependency cycles are refused on
write instead of silently deadlocking. Optionally every list is mirrored to disk
(one JSON file per ``task_id`` under ``$HERMES_HOME/todos``) so it survives a process
restart.
"""

import json
import os
from pathlib import Path
from typing import Any, Dict, List, Optional

VALID_STATUSES = {"pending", "in_progress", "completed", "blocked", "cancelled"}
# The list is re-read after every compression (format_for_injection), so unbounded
# content/count would defeat the compression it rides through. Caps apply equally to
# model-authored items and caller-replayed API history.
MAX_TODO_CONTENT_CHARS = 4000
MAX_TODO_ITEMS = 256
# Max single todo tool-result payload accepted during history hydration, so a forged
# oversized result is dropped before parsing (AIAgent._hydrate_todo_store).
MAX_TODO_RESULT_CHARS = 512_000
_TRUNCATION_MARKER = "… [truncated]"
# Persisted as ordinary message content; ContextCompressor keys on this stable header to
# tell the synthetic post-compaction row from a real user message.
TODO_INJECTION_HEADER = "[Your active task list was preserved across context compression]"
_STATUS_MARKERS = {"completed": "[x]", "in_progress": "[>]", "pending": "[ ]",
                   "blocked": "[!]", "cancelled": "[~]"}
_ACTIVE_STATUSES = {"pending", "in_progress", "blocked"}
# "Ready" = a pending step that can be started now. A blocked step is waiting on
# something outside the list and an in_progress step has already started, so neither
# is offered as newly runnable (same rule as CodingEngine.TodoList.ready).
_READY_STATUSES = {"pending"}
# Only completed dependencies unlock a step. Cancelled/blocked/in_progress/pending are
# all "unmet" here (the CodingEngine variant also treats cancelled as terminal; the
# shared tool is deliberately stricter so a dropped prerequisite cannot green-light a
# dependent task).
_TERMINAL = "completed"
# Disk mirror: one JSON per task under $HERMES_HOME/todos/<task_id>.json.
TODO_PERSIST_DIRNAME = "todos"


class TodoCycle(ValueError):
    """Raised when ``depends_on`` contains a cycle — the plan would deadlock."""


def _default_persist_dir() -> Optional[Path]:
    """Resolve ``$HERMES_HOME/todos`` without importing heavy agent modules."""
    home = os.environ.get("HERMES_HOME", "").strip()
    if not home:
        return None
    return Path(home).expanduser() / TODO_PERSIST_DIRNAME


class TodoStore:
    """In-memory todo list, one per AIAgent. List position is priority; items are
    ``{id, content, status, parent?, depends_on?, blocked_by?}`` — ``parent`` nests a
    subtask, ``depends_on`` gates readiness on other ids.

    ``task_id`` (with ``persist=True``) mirrors every write to a single JSON file so a
    coding task survives a turn boundary, worktree switch or restart. Without those
    arguments the store stays in-memory exactly as before — existing callers are
    unaffected.
    """

    def __init__(self, *, task_id: str = "", persist: bool = False,
                 persist_dir: Optional[os.PathLike | str] = None):
        self._items: list[dict[str, str]] = []
        self._revision = 0
        self.task_id = str(task_id or "").strip()
        self._persist_dir = Path(persist_dir) if persist_dir is not None else None
        self._persist = bool(persist)
        if self._persist and self.task_id:
            self._load()

    # -- persistence -----------------------------------------------------
    def _persist_path(self) -> Optional[Path]:
        if not self._persist or not self.task_id:
            return None
        base = self._persist_dir or _default_persist_dir()
        if base is None:
            return None
        return base / f"{self._safe_filename(self.task_id)}.json"

    @staticmethod
    def _safe_filename(task_id: str) -> str:
        """Keep task ids from escaping the persistence directory."""
        safe = "".join(c if c.isalnum() or c in "-_" else "_" for c in task_id)
        return safe or "default"

    def _load(self) -> None:
        """Restore a trusted on-disk snapshot without bumping the revision."""
        path = self._persist_path()
        if path is None or not path.is_file():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            items, revision = data.get("todos", []), data.get("revision", 0)
            if isinstance(items, list):
                self._items = self._fresh_items(items)[:MAX_TODO_ITEMS]
                try:
                    self._revision = max(0, int(revision or 0))
                except (TypeError, ValueError):
                    self._revision = 0
        except (OSError, ValueError, TypeError, KeyError):
            pass  # corrupt/stale state is ignored; never crash the agent on startup

    def _save(self) -> None:
        """Atomic per-task write — a crashed write must not corrupt the list."""
        path = self._persist_path()
        if path is None:
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(path.suffix + ".tmp")
            temporary.write_text(
                json.dumps(self.snapshot(), ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(path)
        except OSError:
            pass  # persistence is best-effort; in-memory state stays authoritative

    # -- core write / read ------------------------------------------------
    def _fresh_items(self, todos: list[dict[str, Any]]) -> list[dict[str, str]]:
        """Validate, dedupe, order and check dependencies of a whole new list."""
        items = self._normalize_order([self._validate(t) for t in self._dedupe_by_id(todos)])
        self._assert_acyclic(items)
        return items

    def write(self, todos: list[dict[str, Any]], merge: bool = False) -> list[dict[str, str]]:
        """Replace the list (default) or merge by id; returns the full list after writing.
        Raises ValueError (leaving the list untouched) if any item is invalid or a
        dependency cycle is introduced."""
        before = self.read()
        try:
            if merge:
                self._merge(todos)
            else:
                self._items = self._fresh_items(todos)
        except ValueError:
            self._items = before  # rejected write must not leave a partial list behind
            raise
        del self._items[MAX_TODO_ITEMS:]  # keep the priority head; replays can't grow unbounded
        self._sanitize_parents(self._items)
        self._refresh_blocked_by(self._items)
        if self._items != before:
            self._revision += 1
            self._save()
        return self.read()

    def _merge(self, todos: list[dict[str, Any]]) -> None:
        """Update existing items only in the fields provided; append new ones (validated)."""
        existing = {item["id"]: item for item in self._items}
        for t in self._dedupe_by_id(todos):
            item_id = str(t.get("id", "")).strip()
            if not item_id:
                continue  # can't merge without an id
            cur = existing.get(item_id)
            if cur is None:
                validated = self._validate(t)
                existing[validated["id"]] = validated
                self._items.append(validated)
                continue
            if t.get("content"):
                cur["content"] = self._cap_content(str(t["content"]).strip())
            if t.get("status") and str(t["status"]).strip().lower() in VALID_STATUSES:
                cur["status"] = str(t["status"]).strip().lower()
            if "parent" in t:
                parent = str(t["parent"] or "").strip()
                if parent:
                    cur["parent"] = parent
                else:
                    cur.pop("parent", None)
            if "depends_on" in t:
                deps = self._coerce_deps(t.get("depends_on"))
                if deps:
                    cur["depends_on"] = deps
                else:
                    cur.pop("depends_on", None)
        # Rebuild preserving original order for existing items (first occurrence wins).
        rebuilt = {item["id"]: existing.get(item["id"], item) for item in self._items}
        merged = self._normalize_order(list(rebuilt.values()))
        self._assert_acyclic(merged)  # refuse a cycle, leaving the caller's state intact
        self._items = merged

    def read(self) -> list[dict[str, str]]:
        return [item.copy() for item in self._items]

    def has_items(self) -> bool:
        return bool(self._items)

    def snapshot(self) -> dict[str, Any]:
        """Full state clients can reconcile atomically."""
        return {"todos": self.read(), "revision": self._revision}

    def restore(self, todos: list[dict[str, Any]], *, revision: Any = 0) -> list[dict[str, str]]:
        """Restore a trusted snapshot without manufacturing a new revision."""
        self._items = self._fresh_items(todos)[:MAX_TODO_ITEMS]
        try:
            self._revision = max(0, int(revision or 0))
        except (TypeError, ValueError):
            self._revision = 0
        return self.read()

    # -- dependency-aware queries ----------------------------------------
    @staticmethod
    def _coerce_deps(value: Any) -> List[str]:
        """Normalize ``depends_on`` to a de-duped list of ids."""
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, (list, tuple, set)):
            return []
        return list(dict.fromkeys(str(v).strip() for v in value if str(v).strip()))

    @staticmethod
    def blocked_by(item: dict[str, str], items: List[dict[str, str]]) -> List[str]:
        """Ids this item still waits on (dependencies that are not completed)."""
        by_id = {i["id"]: i for i in items}
        return [
            dep for dep in item.get("depends_on", [])
            if dep in by_id and by_id[dep]["status"] != _TERMINAL
        ]

    def ready(self) -> List[dict[str, str]]:
        """Pending items whose dependencies are all completed — runnable now."""
        return [
            item.copy() for item in self._items
            if item["status"] in _READY_STATUSES
            and not self.blocked_by(item, self._items)
        ]

    def ordered(self) -> List[dict[str, str]]:
        """Items in topological order (ties broken by authored position).
        Raises :class:`TodoCycle` rather than returning a partial order."""
        items = self.read()
        remaining = {item["id"]: item for item in items}
        resolved: List[dict[str, str]] = []
        while remaining:
            progressed = False
            for identifier in list(remaining):
                item = remaining[identifier]
                if all(dep not in remaining for dep in item.get("depends_on", [])):
                    resolved.append(item)
                    del remaining[identifier]
                    progressed = True
            if not progressed:
                raise TodoCycle(
                    f"dependency cycle among: {', '.join(sorted(remaining))}")
        return resolved

    @staticmethod
    def _assert_acyclic(items: List[dict[str, str]]) -> None:
        """Refuse a dependency cycle (same rule as CodingEngine.TodoList.order)."""
        remaining = {item["id"]: item for item in items}
        while remaining:
            progressed = False
            for identifier in list(remaining):
                item = remaining[identifier]
                if all(dep not in remaining for dep in item.get("depends_on", [])):
                    del remaining[identifier]
                    progressed = True
            if not progressed:
                raise TodoCycle(
                    f"dependency cycle among: {', '.join(sorted(remaining))}")

    @staticmethod
    def _refresh_blocked_by(items: List[dict[str, str]]) -> None:
        """Keep the exposed ``blocked_by`` field in sync with the live dependency state."""
        by_id = {item["id"]: item for item in items}
        for item in items:
            deps = item.get("depends_on", [])
            unmet = [d for d in deps if d in by_id and by_id[d]["status"] != _TERMINAL]
            if unmet:
                item["blocked_by"] = unmet
            else:
                item.pop("blocked_by", None)

    # -- rendering -------------------------------------------------------
    def format_for_injection(self) -> Optional[str]:
        """Render the list for post-compression injection, or None if nothing active. Only
        pending/in_progress/blocked items are injected — finished ones make the model re-do
        work after compression. A parent is kept (with its real status marker) when any
        descendant is active so subtasks keep context."""
        if not self._items:
            return None
        children: dict[str, list[dict[str, str]]] = {}
        for item in self._items:
            if item.get("parent"):
                children.setdefault(item["parent"], []).append(item)

        def render(item: dict[str, str], depth: int, out: list[str]) -> bool:
            kid_lines: list[str] = []
            has_active_kid = False
            for kid in children.get(item["id"], []):
                has_active_kid |= render(kid, depth + 1, kid_lines)
            keep = item["status"] in _ACTIVE_STATUSES or has_active_kid
            if keep:
                marker = _STATUS_MARKERS.get(item["status"], "[?]")
                suffix = ""
                if item.get("blocked_by"):
                    suffix = f" (waits on: {', '.join(item['blocked_by'])})"
                out.append(f"{'  ' * depth}- {marker} {item['id']}. "
                           f"{item['content']} ({item['status']}){suffix}")
                out.extend(kid_lines)
            return keep

        lines = [TODO_INJECTION_HEADER]
        for item in self._items:
            if not item.get("parent"):
                render(item, 0, lines)
        return "\n".join(lines) if len(lines) > 1 else None

    @staticmethod
    def _cap_content(content: str) -> str:
        """Truncate to MAX_TODO_CONTENT_CHARS keeping the head (the actionable part) + marker."""
        if len(content) > MAX_TODO_CONTENT_CHARS:
            return content[:MAX_TODO_CONTENT_CHARS - len(_TRUNCATION_MARKER)] + _TRUNCATION_MARKER
        return content

    @staticmethod
    def _validate(item: dict[str, Any]) -> dict[str, str]:
        """Normalize one item to ``{id, content, status, parent?, depends_on?}``."""
        if not isinstance(item, dict):
            return {"id": "?", "content": "(invalid item)", "status": "pending"}
        item_id = str(item.get("id", "")).strip() or "?"
        content = str(item.get("content", "")).strip()
        if not content:
            raise ValueError(
                f"Todo item '{item_id}' has empty or missing content. "
                "Each item must have a non-empty description."
            )
        status = str(item.get("status", "pending")).strip().lower()
        result = {"id": item_id,
                  "content": TodoStore._cap_content(content),
                  "status": status if status in VALID_STATUSES else "pending"}
        parent = str(item.get("parent") or "").strip()
        if parent and parent != item_id:
            result["parent"] = parent
        deps = [d for d in TodoStore._coerce_deps(item.get("depends_on")) if d != item_id]
        if deps:
            result["depends_on"] = deps
        return result

    @staticmethod
    def _sanitize_parents(items: list[dict[str, str]]) -> None:
        """Drop dangling parent refs and break cycles in place (such items become roots)."""
        by_id = {item["id"]: item for item in items}
        for item in items:
            if item.get("parent") and item["parent"] not in by_id:
                item.pop("parent", None)
        for item in items:
            seen, node = {item["id"]}, item
            while node.get("parent"):
                if node["parent"] in seen:
                    item.pop("parent", None)
                    break
                seen.add(node["parent"])
                node = by_id[node["parent"]]

    @staticmethod
    def _dedupe_by_id(todos: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Collapse duplicate ids, keeping the last occurrence in its position."""
        last_index: dict[str, int] = {}
        for i, item in enumerate(todos):  # non-dicts get a synthetic key; _validate handles them
            key = str(item.get("id", "")).strip() if isinstance(item, dict) else f"__invalid_{i}"
            last_index[key or "?"] = i
        return [todos[i] for i in sorted(last_index.values())]

    @staticmethod
    def _normalize_order(items: list[dict[str, str]]) -> list[dict[str, str]]:
        """Lift the in_progress step ahead of any earlier pending placeholder. Nested lists
        keep authored order — reordering would tear a subtask from its siblings."""
        statuses = [item["status"] for item in items]
        if any(item.get("parent") for item in items) or "in_progress" not in statuses:
            return items
        active_index = statuses.index("in_progress")
        if "pending" not in statuses[:active_index]:
            return items
        normalized = items.copy()
        normalized.insert(statuses.index("pending"), normalized.pop(active_index))
        return normalized


def todo_tool(todos: Optional[list[dict[str, Any]]] = None, merge: bool = False,
              store: Optional[TodoStore] = None, *, task_id: str = "",
              persist: bool = False) -> str:
    """Write ``todos`` (replace, or ``merge`` by id) or read when None -> list + summary JSON.

    ``task_id``/``persist`` switch on per-task disk persistence; existing callers that
    pass only ``todos``/``merge``/``store`` behave exactly as before.
    """
    if store is None:
        return tool_error("TodoStore not initialized")
    if task_id and store.task_id != task_id:
        store.task_id = task_id
        if persist or store._persist:
            store._persist = True
            if todos is None:
                store._load()  # switching task id: read that task's snapshot
    if persist:
        store._persist = True
    if todos is None:
        items = store.read()
    else:
        if not isinstance(todos, list):
            return tool_error(f"todos must be a list, got {type(todos).__name__}")
        try:
            items = store.write(todos, merge)
        except TodoCycle as e:
            return tool_error(str(e))
        except ValueError as e:
            return tool_error(str(e))
    summary = {"total": len(items)}
    for status in ("pending", "in_progress", "completed", "blocked", "cancelled"):
        summary[status] = sum(1 for i in items if i["status"] == status)
    summary["ready"] = sum(1 for i in items if i["id"] in {r["id"] for r in store.ready()})
    payload = {"todos": items, "revision": store.snapshot()["revision"], "summary": summary}
    try:
        payload["order"] = [i["id"] for i in store.ordered()]
    except TodoCycle:
        payload["order"] = []
        payload["error"] = "dependency cycle detected"
    return json.dumps(payload, ensure_ascii=False)


def check_todo_requirements() -> bool:
    """Todo tool has no external requirements -- always available."""
    return True


# Behavioral guidance is baked into the (static, cached) description; item shape and merge
# semantics live ONLY in the parameter schema.
TODO_SCHEMA = {
    "name": "todo_list",
    "description": (
        # See #95681.
        "Track a task list for multi-step work (3+ steps). Use for complex tasks "
        "with 3+ steps or when the user provides multiple tasks. "
        "For 'all N items' tasks, enumerate every instance as its own checklist "
        "item so none are silently dropped. "
        "Call with no parameters to read the current list.\n"
        "List order is priority. Only ONE item in_progress at a time. "
        "Break large phases into subtasks via parent. "
        "Declare dependencies via depends_on: a task is ready only once every "
        "dependency is completed. Use ready/order to see what can start now and "
        "in what sequence; cycles are rejected. Mark an item completed only after "
        "the work is verified done, never based on intent. If something fails, "
        "mark it blocked (or cancel it) and add a revised item; dependents stay "
        "pending/blocked until their dependencies complete. Always returns the full "
        "current list."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "todos": {
                "type": "array",
                "description": "Task items to write.",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {
                            "type": "string"
                        },
                        "content": {
                            "type": "string",
                            "description": "Task description"
                        },
                        "status": {
                            "type": "string",
                            "enum": ["pending", "in_progress", "completed", "blocked", "cancelled"]
                        },
                        "parent": {
                            "type": "string",
                            "description": "Optional id of another item, making this a nested subtask. Omit for top-level."
                        },
                        "depends_on": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "Ids that must be completed before this item is ready."
                        }
                    },
                    "required": ["id", "content", "status"]
                }
            },
            "merge": {
                "type": "boolean",
                "description": (
                    "true: update existing items by id, add new ones. "
                    "false (default): replace the entire list with a fresh plan."
                ),
                "default": False
            },
            "task_id": {
                "type": "string",
                "description": "Optional task id; with persistence enabled, selects the on-disk list."
            },
            "persist": {
                "type": "boolean",
                "description": "Mirror this list to $HERMES_HOME/todos/<task_id>.json so it survives restarts.",
                "default": False
            }
        },
        "required": []
    }
}

# Pre-rename names that replay as the Todo tool. model_tools._LEGACY_TOOL_ALIASES derives its todo
# entries from this, so the alias map and the transcript/TUI predicates below cannot drift.
TODO_LEGACY_ALIASES = ("todo",)
TODO_TOOL_NAMES = frozenset((TODO_SCHEMA["name"], *TODO_LEGACY_ALIASES))


def is_todo_tool_name(name: Any) -> bool:
    """True for the Todo tool's current name or a legacy alias (an already-unwrapped dispatch name)."""
    return isinstance(name, str) and name in TODO_TOOL_NAMES


def is_todo_tool_call(tool_call: Any) -> bool:
    """True when a transcript tool_call entry (dict or object) invoked the Todo tool.

    Covers the current name, legacy aliases, and the ``tool_call`` bridge (``todo_list`` is deferred by
    default, and the transcript keeps the bridge name). The bridge is peeled from the recorded arguments
    only, never live tool-search config, and must wrap exactly one call. Keep this module free of model_tools / agent.tool_executor
    imports: TUI resume and run_agent call this without loading either.
    """
    from agent.message_sanitization import _tc_field

    fn = _tc_field(tool_call, "function")
    name, raw_args = _tc_field(fn, "name") or "", _tc_field(fn, "arguments")
    if is_todo_tool_name(name):
        return True
    # Cheap heuristic before the bridge modules load: skip args without a literal "todo". Only a
    # unicode-escaped name slips past, which json.dumps never writes for ASCII.
    if isinstance(raw_args, str) and "todo" not in raw_args:
        return False
    from tools.tool_search_catalog import TOOL_CALL_NAME

    if name != TOOL_CALL_NAME:
        return False
    try:
        args = json.loads(raw_args) if isinstance(raw_args, str) else raw_args
    except json.JSONDecodeError:
        return False
    if not isinstance(args, dict):
        return False
    from tools.tool_search_validation import normalize_tool_call_entries

    entries, error = normalize_tool_call_entries(args)
    return not error and len(entries) == 1 and is_todo_tool_name(entries[0]["name"])


from tools.registry import registry, tool_error

registry.register(
    name="todo_list", toolset="todo", schema=TODO_SCHEMA, check_fn=check_todo_requirements,
    handler=lambda args, **kw: todo_tool(
        todos=args.get("todos"), merge=args.get("merge", False), store=kw.get("store"),
        task_id=args.get("task_id", ""), persist=args.get("persist", False)),
    emoji="📋")
