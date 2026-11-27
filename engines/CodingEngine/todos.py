"""Task-scoped todo list for long coding runs (port of Grok Build's ``todo`` tool).

minAgent already has a ``todo_list`` tool, but it is **session**-scoped: the
list lives in the conversation, and a coding task that spans turns, a worktree
switch or an engine restart loses it.  A large refactor needs a plan that
survives all three — an engine task outlives a single turn.

So this is a *task*-scoped list, keyed by ``task_id`` and persisted next to the
engine cache:

* **Dependencies.** ``depends_on`` makes the order a real topological sort, not
  a hand-maintained sequence, and a cycle is refused instead of silently
  deadlocking the run.
* **Readiness.** :meth:`TodoList.ready` answers "what can start now", which is
  what lets independent steps run in parallel (:mod:`parallel`).
* **Persistence.** One JSON file per task, written atomically, so a crashed
  engine resumes instead of re-planning from scratch.

Statuses mirror ``tools/todo_tool.py`` (``pending`` / ``in_progress`` /
``completed`` / ``cancelled``) plus ``blocked``, which Grok Build uses for "waiting
on something outside this list".
"""

from __future__ import annotations

import json
import os
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple


class TodoStatus(str, Enum):
    """Lifecycle of one step."""

    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    BLOCKED = "blocked"
    CANCELLED = "cancelled"


#: Checkbox marker per status — the same glyphs minAgent's todo tool uses.
_STATUS_MARKERS: Dict[TodoStatus, str] = {
    TodoStatus.PENDING: "[ ]",
    TodoStatus.IN_PROGRESS: "[>]",
    TodoStatus.COMPLETED: "[x]",
    TodoStatus.BLOCKED: "[!]",
    TodoStatus.CANCELLED: "[~]",
}

#: Statuses that no longer gate a dependent step.
_TERMINAL = frozenset({TodoStatus.COMPLETED, TodoStatus.CANCELLED})


class TodoError(RuntimeError):
    """Raised for an invalid state transition or a malformed list."""


class TodoCycle(TodoError):
    """Raised when ``depends_on`` contains a cycle — the run would deadlock."""


class TodoNotFound(TodoError):
    """Raised when an item id does not exist."""


@dataclass
class TodoItem:
    """One step of the task."""

    id: str
    title: str
    status: TodoStatus = TodoStatus.PENDING
    #: Files this step touches — lets the reviewer see the blast radius.
    files: Tuple[str, ...] = ()
    #: Ids that must reach a terminal status before this one is ready.
    depends_on: Tuple[str, ...] = ()
    note: str = ""
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def wire(self) -> dict:
        return {
            "id": self.id,
            "title": self.title,
            "status": self.status.value,
            "files": list(self.files),
            "depends_on": list(self.depends_on),
            "note": self.note,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_wire(cls, data: dict) -> "TodoItem":
        return cls(
            id=str(data["id"]),
            title=str(data.get("title") or ""),
            status=TodoStatus(str(data.get("status") or "pending")),
            files=tuple(data.get("files") or ()),
            depends_on=tuple(data.get("depends_on") or ()),
            note=str(data.get("note") or ""),
            created_at=float(data.get("created_at") or 0.0),
            updated_at=float(data.get("updated_at") or 0.0),
        )


class TodoList:
    """An ordered, dependency-aware task list."""

    def __init__(self, items: Iterable[TodoItem] = (), *, task_id: str = "") -> None:
        self.task_id = task_id
        # Materialise first: ``items`` is often a generator, and consuming it
        # twice (dict, then order) left ``_order`` empty — the list loaded from
        # disk looked empty while ``len()`` said otherwise.
        materialised = list(items)
        self._items: Dict[str, TodoItem] = {item.id: item for item in materialised}
        self._order: List[str] = [item.id for item in materialised]

    # -- construction ----------------------------------------------------
    @classmethod
    def from_plan(cls, plan: object, *, task_id: str = "") -> "TodoList":
        """Build a list from a :class:`~engines.CodingEngine.models.Plan`.

        Each ``PlanStep`` becomes a pending item; dependencies are left empty
        because a deterministic plan is already a sequence.  A model-backed
        planner can set them later via :meth:`depends`.
        """
        todos = cls(task_id=task_id)
        for step in getattr(plan, "steps", ()) or ():
            target = str(getattr(step, "target", "") or "")
            files = tuple(part.strip() for part in target.split(",") if part.strip())
            todos.add(
                f"{getattr(step, 'action', 'step')}: {target or getattr(step, 'detail', '')}".strip(": "),
                files=files,
                note=str(getattr(step, "detail", "") or ""),
            )
        return todos

    # -- mutation --------------------------------------------------------
    def add(
        self,
        title: str,
        *,
        files: Sequence[str] = (),
        depends_on: Sequence[str] = (),
        note: str = "",
        item_id: Optional[str] = None,
    ) -> TodoItem:
        """Append a pending item."""
        title = str(title).strip()
        if not title:
            raise TodoError("todo title must not be empty")
        identifier = item_id or f"t{len(self._items) + 1}-{uuid.uuid4().hex[:6]}"
        if identifier in self._items:
            raise TodoError(f"duplicate todo id: {identifier}")
        for dependency in depends_on:
            if dependency not in self._items:
                raise TodoError(f"unknown dependency {dependency!r} for {identifier!r}")
        item = TodoItem(
            id=identifier,
            title=title,
            files=tuple(str(path) for path in files),
            depends_on=tuple(str(dependency) for dependency in depends_on),
            note=note,
        )
        self._items[identifier] = item
        self._order.append(identifier)
        self._assert_acyclic()
        return item

    def depends(self, item_id: str, *dependency_ids: str) -> TodoItem:
        """Declare that *item_id* waits on *dependency_ids*."""
        item = self.get(item_id)
        item.depends_on = tuple(dict.fromkeys((*item.depends_on, *dependency_ids)))
        item.updated_at = time.time()
        self._assert_acyclic()
        return item

    def set_status(self, item_id: str, status: TodoStatus | str) -> TodoItem:
        """Move an item to *status*.

        ``in_progress`` on a step whose dependencies are unmet is refused: the
        list is the ordering authority, and silently starting early is how a
        parallel run corrupts its own worktree.
        """
        item = self.get(item_id)
        # ``str(TodoStatus.COMPLETED)`` is "TodoStatus.COMPLETED" under
        # ``(str, Enum)`` — pass the member through, coerce only raw strings.
        resolved = status if isinstance(status, TodoStatus) else TodoStatus(str(status))
        if resolved is TodoStatus.IN_PROGRESS:
            unmet = self.blocked_by(item)
            if unmet:
                raise TodoError(f"{item_id} is blocked by {', '.join(unmet)}")
        if resolved is TodoStatus.COMPLETED and item.status is TodoStatus.CANCELLED:
            raise TodoError(f"{item_id} was cancelled; reopen it instead of completing it")
        item.status = resolved
        item.updated_at = time.time()
        return item

    def start(self, item_id: str) -> TodoItem:
        return self.set_status(item_id, TodoStatus.IN_PROGRESS)

    def complete(self, item_id: str) -> TodoItem:
        return self.set_status(item_id, TodoStatus.COMPLETED)

    def block(self, item_id: str, note: str = "") -> TodoItem:
        item = self.set_status(item_id, TodoStatus.BLOCKED)
        if note:
            item.note = note
        return item

    def cancel(self, item_id: str) -> TodoItem:
        return self.set_status(item_id, TodoStatus.CANCELLED)

    def remove(self, item_id: str) -> TodoItem:
        item = self.get(item_id)
        dangling = [other.id for other in self.items() if item_id in other.depends_on]
        if dangling:
            raise TodoError(f"{item_id} is a dependency of {', '.join(dangling)}")
        del self._items[item_id]
        self._order.remove(item_id)
        return item

    # -- queries ---------------------------------------------------------
    def get(self, item_id: str) -> TodoItem:
        try:
            return self._items[item_id]
        except KeyError as exc:
            raise TodoNotFound(item_id) from exc

    def items(self) -> List[TodoItem]:
        """Items in declaration order."""
        return [self._items[identifier] for identifier in self._order]

    def blocked_by(self, item: TodoItem) -> List[str]:
        """Ids this item still waits on."""
        return [
            dependency
            for dependency in item.depends_on
            if dependency in self._items and self._items[dependency].status not in _TERMINAL
        ]

    def ready(self) -> List[TodoItem]:
        """Pending items whose dependencies are all terminal — runnable now."""
        return [
            item
            for item in self.items()
            if item.status is TodoStatus.PENDING and not self.blocked_by(item)
        ]

    def order(self) -> List[TodoItem]:
        """Topological order, ties broken by declaration.

        Raises :class:`TodoCycle` rather than returning a partial order — a
        silently truncated plan is worse than a refused one.
        """
        remaining = {item.id: item for item in self.items()}
        resolved: List[TodoItem] = []
        while remaining:
            progressed = False
            for identifier in list(remaining):
                item = remaining[identifier]
                if all(
                    dependency not in remaining for dependency in item.depends_on
                ):
                    resolved.append(item)
                    del remaining[identifier]
                    progressed = True
            if not progressed:
                raise TodoCycle(f"dependency cycle among: {', '.join(sorted(remaining))}")
        return resolved

    def progress(self) -> dict:
        counts = {status.value: 0 for status in TodoStatus}
        for item in self.items():
            counts[item.status.value] += 1
        total = len(self._order)
        done = counts[TodoStatus.COMPLETED.value] + counts[TodoStatus.CANCELLED.value]
        return {
            "task_id": self.task_id,
            "total": total,
            "done": done,
            "percent": round(100 * done / total) if total else 0,
            "counts": counts,
            "ready": [item.id for item in self.ready()],
        }

    # -- rendering -------------------------------------------------------
    def render(self, *, title: str = "Task list") -> str:
        """Markdown checklist, in dependency order."""
        if not self._items:
            return f"### {title}\n\n_(empty)_\n"
        lines: List[str] = [f"### {title}", ""]
        for item in self.order():
            marker = _STATUS_MARKERS[item.status]
            suffix = f" — {item.note}" if item.note else ""
            lines.append(f"- {marker} {item.title}{suffix}")
            if item.files:
                lines.append("  - files: " + ", ".join(f"`{path}`" for path in item.files))
            unmet = self.blocked_by(item)
            if unmet:
                lines.append("  - waits on: " + ", ".join(unmet))
        progress = self.progress()
        lines.extend(["", f"_{progress['done']}/{progress['total']} done ({progress['percent']}%)_"])
        return "\n".join(lines) + "\n"

    # -- persistence -----------------------------------------------------
    def to_dict(self) -> dict:
        return {"task_id": self.task_id, "items": [item.wire() for item in self.items()]}

    @classmethod
    def from_dict(cls, data: dict) -> "TodoList":
        return cls(
            (TodoItem.from_wire(entry) for entry in data.get("items") or ()),
            task_id=str(data.get("task_id") or ""),
        )

    def save(self, path: str | os.PathLike[str]) -> Path:
        """Write atomically — a crashed write must not corrupt the list."""
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_suffix(target.suffix + ".tmp")
        temporary.write_text(json.dumps(self.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(target)
        return target

    @classmethod
    def load(cls, path: str | os.PathLike[str]) -> Optional["TodoList"]:
        """Load a saved list, or ``None`` when absent/unreadable."""
        target = Path(path)
        if not target.is_file():
            return None
        try:
            return cls.from_dict(json.loads(target.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError):
            return None

    # -- internals -------------------------------------------------------
    def _assert_acyclic(self) -> None:
        self.order()  # raises TodoCycle

    def __len__(self) -> int:
        return len(self._items)

    def __iter__(self):
        return iter(self.items())


__all__ = [
    "TodoCycle",
    "TodoError",
    "TodoItem",
    "TodoList",
    "TodoNotFound",
    "TodoStatus",
]
