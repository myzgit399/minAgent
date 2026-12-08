"""Dependency-aware todo_list: readiness, cycles, failure isolation and persistence.

Port of the guarantees from ``tools/coding_lib (native port)`` onto the shared native
``tools.todo_tool.TodoStore``. The counter-example set matters most: one failed
sibling must not hold back an independent sibling, while its dependents stay
pending/blocked.
"""

import json

import pytest

from tools.todo_tool import TodoCycle, TodoStore, todo_tool


def _item(i, status="pending", content=None, depends_on=None):
    d = {"id": i, "content": content or f"task {i}", "status": status}
    if depends_on is not None:
        d["depends_on"] = depends_on
    return d


def _by_id(items):
    return {i["id"]: i for i in items}


# ---------------------------------------------------------------------------
# readiness on a dependency chain
# ---------------------------------------------------------------------------

class TestDependencyReady:
    def test_chain_only_head_is_ready(self):
        store = TodoStore()
        items = store.write([_item("a"), _item("b", depends_on=["a"]),
                             _item("c", depends_on=["b"])])
        assert [i["id"] for i in store.ready()] == ["a"]
        assert _by_id(items)["b"]["blocked_by"] == ["a"]
        assert _by_id(items)["c"]["blocked_by"] == ["b"]

    def test_completing_a_dependency_unlocks_next(self):
        store = TodoStore()
        store.write([_item("a"), _item("b", depends_on=["a"])])
        store.write([{"id": "a", "status": "completed"}], merge=True)
        assert [i["id"] for i in store.ready()] == ["b"]
        assert "blocked_by" not in _by_id(store.read())["b"]

    def test_in_progress_dependency_does_not_unlock(self):
        store = TodoStore()
        store.write([_item("a"), _item("b", depends_on=["a"])])
        store.write([{"id": "a", "status": "in_progress"}], merge=True)
        assert [i["id"] for i in store.ready()] == []
        assert _by_id(store.read())["b"]["blocked_by"] == ["a"]

    def test_cancelled_dependency_does_not_unlock(self):
        store = TodoStore()
        store.write([_item("a"), _item("b", depends_on=["a"])])
        store.write([{"id": "a", "status": "cancelled"}], merge=True)
        assert [i["id"] for i in store.ready()] == []

    def test_ready_reports_via_tool(self):
        store = TodoStore()
        result = json.loads(todo_tool(todos=[_item("a"), _item("b", depends_on=["a"])],
                                      store=store))
        assert result["summary"]["ready"] == 1
        assert result["order"] == ["a", "b"]

    def test_topological_order(self):
        store = TodoStore()
        store.write([_item("c", depends_on=["b"]), _item("b", depends_on=["a"]),
                     _item("a")])
        assert [i["id"] for i in store.ordered()] == ["a", "b", "c"]


# ---------------------------------------------------------------------------
# cycles are refused
# ---------------------------------------------------------------------------

class TestCycleDetection:
    def test_cycle_in_fresh_list_is_refused(self):
        store = TodoStore()
        with pytest.raises(TodoCycle):
            store.write([_item("a", depends_on=["b"]), _item("b", depends_on=["a"])])
        assert store.read() == []  # atomic: rejected write leaves nothing behind

    def test_cycle_in_merge_is_refused_and_preserved(self):
        store = TodoStore()
        before = store.write([_item("a"), _item("b", depends_on=["a"])])
        with pytest.raises(TodoCycle):
            store.write([{"id": "a", "depends_on": ["b"]}], merge=True)
        assert store.read() == before

    def test_self_dependency_is_ignored_not_a_cycle(self):
        store = TodoStore()
        items = store.write([_item("a", depends_on=["a"])])
        assert "depends_on" not in items[0]

    def test_tool_returns_error_for_cycle(self):
        result = json.loads(todo_tool(
            todos=[_item("a", depends_on=["b"]), _item("b", depends_on=["a"])],
            store=TodoStore()))
        assert "error" in result
        assert "cycle" in result["error"]


# ---------------------------------------------------------------------------
# counter-example: one failed sibling must not stall the other branch
# ---------------------------------------------------------------------------

class TestFailureIsolation:
    def test_failed_sibling_completes_while_dependent_stays_blocked(self):
        store = TodoStore()
        # a (root) -> b (sibling that will fail) -> d (downstream of b)
        #         -> c (independent sibling) -> e (downstream of c)
        store.write([
            _item("a"),
            _item("b", depends_on=["a"]),
            _item("c", depends_on=["a"]),
            _item("d", depends_on=["b"]),
            _item("e", depends_on=["c"]),
        ])
        store.write([{"id": "a", "status": "completed"}], merge=True)
        # "b" fails: mark it blocked, its dependent stays pending/blocked.
        store.write([{"id": "b", "status": "blocked"}], merge=True)
        # "c" is on an independent branch: finish it and its downstream.
        store.write([{"id": "c", "status": "completed"}], merge=True)
        store.write([{"id": "e", "status": "completed"}], merge=True)

        items = _by_id(store.read())
        assert items["c"]["status"] == "completed"
        assert items["e"]["status"] == "completed"
        assert items["b"]["status"] == "blocked"
        assert items["d"]["status"] == "pending"
        assert items["d"]["blocked_by"] == ["b"]
        # Independent branch is drained; the failed branch's dependent stays
        # pending and nothing new is runnable.
        assert {i["id"] for i in store.ready()} == set()

    def test_blocked_item_appears_in_injection(self):
        store = TodoStore()
        store.write([_item("a", status="blocked"), _item("b", depends_on=["a"])])
        text = store.format_for_injection()
        assert "[!]" in text
        assert "waits on:" in text  # b is pending but blocked by a


# ---------------------------------------------------------------------------
# persistence under HERMES_HOME, keyed by task_id
# ---------------------------------------------------------------------------

class TestPersistence:
    def test_reload_survives_new_store(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
        store = TodoStore(task_id="task-1", persist=True)
        store.write([_item("a"), _item("b", depends_on=["a"])])
        store.write([{"id": "a", "status": "completed"}], merge=True)

        on_disk = tmp_path / "home" / "todos" / "task-1.json"
        assert on_disk.is_file()
        assert json.loads(on_disk.read_text(encoding="utf-8"))["revision"] == store.snapshot()["revision"]

        fresh = TodoStore(task_id="task-1", persist=True)
        assert [i["id"] for i in fresh.ready()] == ["b"]
        assert fresh.snapshot()["revision"] == store.snapshot()["revision"]

    def test_persist_dir_override(self, tmp_path):
        store = TodoStore(task_id="t", persist=True, persist_dir=tmp_path / "state")
        store.write([_item("x")])
        assert (tmp_path / "state" / "t.json").is_file()
        fresh = TodoStore(task_id="t", persist=True, persist_dir=tmp_path / "state")
        assert [i["id"] for i in fresh.read()] == ["x"]

    def test_corrupt_disk_state_is_ignored(self, tmp_path):
        target = tmp_path / "t.json"
        target.write_text("{not json", encoding="utf-8")
        store = TodoStore(task_id="t", persist=True, persist_dir=tmp_path)
        assert store.read() == []

    def test_no_task_id_does_not_touch_disk(self, tmp_path, monkeypatch):
        monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))
        store = TodoStore()  # legacy construction
        store.write([_item("x")])
        assert not (tmp_path / "home" / "todos").exists()


# ---------------------------------------------------------------------------
# backward compatibility with the old todo format / call signatures
# ---------------------------------------------------------------------------

class TestBackwardCompatibility:
    def test_old_format_items_unchanged(self):
        store = TodoStore()
        result = store.write([
            {"id": "1", "content": "First", "status": "pending"},
            {"id": "2", "content": "Second", "status": "in_progress"},
        ])
        assert result == [
            {"id": "2", "content": "Second", "status": "in_progress"},
            {"id": "1", "content": "First", "status": "pending"},
        ]
        assert "depends_on" not in result[0] and "blocked_by" not in result[0]

    def test_signature_todos_merge_store_still_works(self):
        store = TodoStore()
        result = json.loads(todo_tool(todos=[_item("a")], merge=False, store=store))
        assert result["summary"]["total"] == 1
        assert result["revision"] == 1
        result2 = json.loads(todo_tool(todos=[{"id": "a", "status": "completed"}],
                                       merge=True, store=store))
        assert result2["summary"]["completed"] == 1

    def test_replay_of_tool_result_preserves_dependencies(self):
        store = TodoStore()
        out = json.loads(todo_tool(todos=[_item("a"), _item("b", depends_on=["a"])],
                                   store=store))
        fresh = TodoStore()
        replayed = fresh.write(out["todos"], merge=False)
        assert _by_id(replayed)["b"]["depends_on"] == ["a"]

    def test_blocked_is_a_valid_status_via_tool(self):
        result = json.loads(todo_tool(todos=[_item("a", status="blocked")],
                                      store=TodoStore()))
        assert "error" not in result
        assert result["summary"]["blocked"] == 1

    def test_string_depends_on_coerced(self):
        store = TodoStore()
        items = store.write([_item("a"), {"id": "b", "content": "b",
                                          "status": "pending", "depends_on": "a"}])
        assert _by_id(items)["b"]["depends_on"] == ["a"]
