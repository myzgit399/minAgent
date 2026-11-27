"""Subagent fan-out: ready-step dispatch, bounded concurrency, todo bookkeeping."""

from __future__ import annotations

import asyncio

import pytest

from engines.CodingEngine.subagents import (
    DelegateTaskDispatcher,
    SubagentRequest,
    fan_out,
    fan_out_sync,
)
from engines.CodingEngine.todos import TodoList, TodoStatus


class FakeDispatcher:
    """Records requests; optionally fails selected ones."""

    def __init__(self, *, fail: set[str] | None = None, summary: str = "done") -> None:
        self.requests: list[SubagentRequest] = []
        self.fail = fail or set()
        self.summary = summary

    async def dispatch(self, request: SubagentRequest) -> str:
        self.requests.append(request)
        if request.name in self.fail:
            raise RuntimeError(f"{request.name} exploded")
        return f"{self.summary}:{request.name}"


def ready_list() -> tuple[TodoList, str, str]:
    todos = TodoList(task_id="fan")
    first = todos.add("port module A", files=["a.py"]).id
    second = todos.add("port module B", files=["b.py"]).id
    return todos, first, second


# ---------------------------------------------------------------------------
# dispatch
# ---------------------------------------------------------------------------


def test_ready_items_are_dispatched():
    todos, first, second = ready_list()
    dispatcher = FakeDispatcher()

    report = fan_out_sync(todos, dispatcher)

    assert report.ok is True
    assert {request.name for request in dispatcher.requests} == {first, second}
    assert todos.get(first).status is TodoStatus.COMPLETED
    assert todos.get(second).status is TodoStatus.COMPLETED


def test_dependent_items_wait_their_turn():
    todos = TodoList(task_id="fan")
    base = todos.add("analyse").id
    todos.add("edit", depends_on=[base])
    dispatcher = FakeDispatcher()

    report = fan_out_sync(todos, dispatcher)

    assert report.started == [base]
    assert len(dispatcher.requests) == 1


def test_files_are_passed_to_the_subagent():
    todos, _first, _second = ready_list()
    dispatcher = FakeDispatcher()

    fan_out_sync(todos, dispatcher)

    assert dispatcher.requests[0].files in (("a.py",), ("b.py",))


def test_limit_caps_how_many_start():
    todos, _first, _second = ready_list()
    dispatcher = FakeDispatcher()

    report = fan_out_sync(todos, dispatcher, limit=1)

    assert len(report.started) == 1
    assert len(report.skipped) == 1
    assert len(dispatcher.requests) == 1


# ---------------------------------------------------------------------------
# failures
# ---------------------------------------------------------------------------


def test_a_failed_subagent_blocks_its_item_not_the_others():
    todos, first, second = ready_list()
    dispatcher = FakeDispatcher(fail={first})

    report = fan_out_sync(todos, dispatcher)

    assert report.ok is False
    assert todos.get(first).status is TodoStatus.BLOCKED
    assert "exploded" in todos.get(first).note
    assert todos.get(second).status is TodoStatus.COMPLETED


def test_blocked_item_does_not_unlock_its_dependents():
    todos = TodoList(task_id="fan")
    base = todos.add("analyse").id
    dependent = todos.add("edit", depends_on=[base]).id
    dispatcher = FakeDispatcher(fail={base})

    fan_out_sync(todos, dispatcher)

    assert todos.get(base).status is TodoStatus.BLOCKED
    assert todos.ready() == []
    assert todos.get(dependent).status is TodoStatus.PENDING


def test_timeout_blocks_the_item():
    class Slow:
        async def dispatch(self, request):
            await asyncio.sleep(5)
            return "late"

    todos = TodoList(task_id="fan")
    item = todos.add("slow").id

    report = fan_out_sync(todos, Slow(), timeout=0.05)

    assert report.ok is False
    assert todos.get(item).status is TodoStatus.BLOCKED


# ---------------------------------------------------------------------------
# report shape
# ---------------------------------------------------------------------------


def test_report_wire_shape():
    todos, _first, _second = ready_list()

    payload = fan_out_sync(todos, FakeDispatcher()).wire()

    assert payload["ok"] is True
    assert len(payload["outcomes"]) == 2
    assert payload["skipped"] == []


def test_empty_list_is_a_noop():
    dispatcher = FakeDispatcher()

    report = fan_out_sync(TodoList(task_id="empty"), dispatcher)

    assert report.started == []
    assert dispatcher.requests == []


# ---------------------------------------------------------------------------
# DelegateTaskDispatcher: the minAgent adapter
# ---------------------------------------------------------------------------


def test_delegate_dispatcher_shapes_the_tool_call():
    calls: list[dict] = []

    async def delegate(**kwargs):
        calls.append(kwargs)
        return "summary text"

    dispatcher = DelegateTaskDispatcher(delegate)
    request = SubagentRequest(name="t1", prompt="port A", files=["a.py"], context="ctx")

    result = asyncio.run(dispatcher.dispatch(request))

    assert result == "summary text"
    assert calls[0]["goal"] == "port A"
    assert "a.py" in calls[0]["context"]
    assert "ctx" in calls[0]["context"]


def test_delegate_dispatcher_unwraps_dict_results():
    async def delegate(**_kwargs):
        return {"summary": "from dict"}

    dispatcher = DelegateTaskDispatcher(delegate)

    assert asyncio.run(dispatcher.dispatch(SubagentRequest(name="t", prompt="p"))) == "from dict"


def test_delegate_dispatcher_forwards_toolsets():
    calls: list[dict] = []

    async def delegate(**kwargs):
        calls.append(kwargs)
        return "ok"

    dispatcher = DelegateTaskDispatcher(delegate)

    asyncio.run(dispatcher.dispatch(SubagentRequest(name="t", prompt="p", toolsets=["file"])))

    assert calls[0]["toolsets"] == ["file"]
