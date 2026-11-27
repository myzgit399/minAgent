"""Task-scoped todo list: dependencies, cycles, persistence."""

from __future__ import annotations

import json

import pytest

from engines.CodingEngine.models import Plan, PlanStep
from engines.CodingEngine.todos import (
    TodoCycle,
    TodoError,
    TodoList,
    TodoNotFound,
    TodoStatus,
)


def list_with_dependencies() -> tuple[TodoList, str, str]:
    todos = TodoList(task_id="t")
    first = todos.add("analyse").id
    second = todos.add("edit", depends_on=[first]).id
    return todos, first, second


# ---------------------------------------------------------------------------
# ordering and readiness
# ---------------------------------------------------------------------------


def test_ready_excludes_dependent_steps():
    todos, _first, _second = list_with_dependencies()

    assert [item.title for item in todos.ready()] == ["analyse"]


def test_completing_a_dependency_unlocks_the_next_step():
    todos, first, _second = list_with_dependencies()

    todos.complete(first)

    assert [item.title for item in todos.ready()] == ["edit"]


def test_cancelled_dependency_also_unlocks():
    todos, first, _second = list_with_dependencies()

    todos.cancel(first)

    assert [item.title for item in todos.ready()] == ["edit"]


def test_blocked_dependency_does_not_unlock():
    todos, first, _second = list_with_dependencies()

    todos.block(first, "waiting on upstream")

    assert todos.ready() == []
    assert todos.get(first).note == "waiting on upstream"


def test_starting_a_blocked_step_is_refused():
    todos, _first, second = list_with_dependencies()

    with pytest.raises(TodoError, match="blocked by"):
        todos.start(second)


def test_unknown_dependency_is_refused_at_add_time():
    todos = TodoList()

    with pytest.raises(TodoError, match="unknown dependency"):
        todos.add("edit", depends_on=["nope"])


# ---------------------------------------------------------------------------
# cycles and integrity
# ---------------------------------------------------------------------------


def test_cycle_detection_refuses_the_list():
    todos = TodoList()
    a = todos.add("a").id
    b = todos.add("b", depends_on=[a]).id

    with pytest.raises(TodoCycle):
        todos.depends(a, b)


def test_duplicate_id_is_refused():
    todos = TodoList()
    todos.add("a", item_id="x")

    with pytest.raises(TodoError, match="duplicate"):
        todos.add("b", item_id="x")


def test_declaring_a_backwards_dependency_is_refused():
    todos, first, second = list_with_dependencies()

    with pytest.raises(TodoCycle):
        todos.depends(first, second)  # second already depends on first


def test_remove_refuses_while_referenced():
    todos, first, _second = list_with_dependencies()

    with pytest.raises(TodoError, match="dependency of"):
        todos.remove(first)


def test_remove_works_for_a_leaf():
    todos, _first, second = list_with_dependencies()

    todos.remove(second)

    assert [item.title for item in todos.items()] == ["analyse"]


def test_missing_item_raises():
    with pytest.raises(TodoNotFound):
        TodoList().get("nope")


def test_empty_title_is_refused():
    with pytest.raises(TodoError, match="must not be empty"):
        TodoList().add("   ")


def test_completing_a_cancelled_step_is_refused():
    todos = TodoList()
    item = todos.add("x")
    todos.cancel(item.id)

    with pytest.raises(TodoError, match="cancelled"):
        todos.complete(item.id)


# ---------------------------------------------------------------------------
# progress and rendering
# ---------------------------------------------------------------------------


def test_progress_counts_every_status():
    todos, first, second = list_with_dependencies()
    todos.complete(first)
    todos.start(second)

    progress = todos.progress()

    assert progress["total"] == 2
    assert progress["done"] == 1
    assert progress["percent"] == 50
    assert progress["counts"]["in_progress"] == 1


def test_render_uses_the_shared_markers():
    todos, first, _second = list_with_dependencies()
    todos.complete(first)

    rendered = todos.render()

    assert "- [x] analyse" in rendered
    assert "- [ ] edit" in rendered
    assert "1/2 done (50%)" in rendered


def test_render_lists_files_and_dependencies():
    todos = TodoList()
    base = todos.add("analyse").id
    todos.add("edit", files=["src/a.py"], depends_on=[base])

    rendered = todos.render()

    assert "`src/a.py`" in rendered
    assert "waits on:" in rendered


def test_render_empty_list():
    assert "_(empty)_" in TodoList().render()


# ---------------------------------------------------------------------------
# plan bridge
# ---------------------------------------------------------------------------


def test_from_plan_maps_each_step():
    plan = Plan(
        objective="fix",
        steps=[
            PlanStep(index=1, action="analyse", detail="indexed 3 files"),
            PlanStep(index=2, action="edit", target="src/a.py"),
        ],
    )

    todos = TodoList.from_plan(plan, task_id="p1")

    assert len(todos) == 2
    assert todos.task_id == "p1"
    assert "src/a.py" in todos.items()[1].files


def test_from_plan_with_no_steps_is_empty():
    assert len(TodoList.from_plan(Plan(objective="x"))) == 0


# ---------------------------------------------------------------------------
# persistence
# ---------------------------------------------------------------------------


def test_round_trip_preserves_order_and_state(tmp_path):
    todos, first, second = list_with_dependencies()
    todos.complete(first)
    path = todos.save(tmp_path / "todos.json")

    loaded = TodoList.load(path)

    assert loaded is not None
    assert [item.title for item in loaded.order()] == ["analyse", "edit"]
    assert loaded.get(first).status is TodoStatus.COMPLETED
    assert [item.title for item in loaded.ready()] == ["edit"]


def test_load_missing_file_returns_none(tmp_path):
    assert TodoList.load(tmp_path / "nope.json") is None


def test_load_corrupt_file_returns_none(tmp_path):
    path = tmp_path / "bad.json"
    path.write_text("{not json", encoding="utf-8")

    assert TodoList.load(path) is None


def test_save_is_atomic(tmp_path):
    todos = TodoList()
    todos.add("x")
    path = todos.save(tmp_path / "todos.json")

    assert json.loads(path.read_text(encoding="utf-8"))["task_id"] == ""
    assert not (tmp_path / "todos.json.tmp").exists()


def test_save_creates_parent_directories(tmp_path):
    todos = TodoList()
    todos.add("x")

    path = todos.save(tmp_path / "deep" / "nested" / "todos.json")

    assert path.is_file()


def test_status_values_match_the_todo_tool_vocabulary():
    """minAgent's ``todo_list`` uses these four; ``blocked`` is the addition."""
    assert {status.value for status in TodoStatus} == {
        "pending",
        "in_progress",
        "completed",
        "blocked",
        "cancelled",
    }
