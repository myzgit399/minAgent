"""Task state machine + eight-API contract (PAF §6.3, §8.3).

The state machine is the Gateway's authority over a task's lifecycle, so every
edge in the SPEC diagram is pinned here — including the ones that must *not*
exist (a completed task never runs again).
"""

from __future__ import annotations

import pytest

from engines.protocol import (
    API_CONTRACT,
    TERMINAL,
    ErrorCode,
    InvalidTransition,
    TaskState,
    allowed_from,
    can_transition,
    contract_document,
    ensure_transition,
    is_terminal,
    permission_at_least,
    routes,
)
from engines.protocol.models import PermissionLevel


def test_every_state_has_an_entry_in_the_transition_table():
    for state in TaskState:
        assert isinstance(allowed_from(state), frozenset)


def test_happy_path_edges_are_legal():
    path = [
        TaskState.CREATED,
        TaskState.QUEUED,
        TaskState.RUNNING,
        TaskState.WAITING_APPROVAL,
        TaskState.RUNNING,
        TaskState.WAITING_INPUT,
        TaskState.RUNNING,
        TaskState.COMPLETED,
    ]
    for current, target in zip(path, path[1:]):
        assert can_transition(current, target), f"{current} -> {target}"


def test_terminal_state_never_moves_forward():
    assert TERMINAL == {TaskState.COMPLETED}
    for target in TaskState:
        assert can_transition(TaskState.COMPLETED, target) is (target is TaskState.COMPLETED)


def test_backwards_edges_are_rejected():
    assert not can_transition(TaskState.RUNNING, TaskState.CREATED)
    assert not can_transition(TaskState.RUNNING, TaskState.QUEUED)
    assert not can_transition(TaskState.COMPLETED, TaskState.RUNNING)


def test_failed_and_interrupted_can_be_retried():
    assert can_transition(TaskState.FAILED, TaskState.QUEUED)
    assert can_transition(TaskState.INTERRUPTED, TaskState.QUEUED)
    assert can_transition(TaskState.CANCELLED, TaskState.QUEUED)


def test_ensure_transition_names_the_edge_and_task():
    with pytest.raises(InvalidTransition) as excinfo:
        ensure_transition(TaskState.COMPLETED, TaskState.RUNNING, task_id="task-9")
    payload = excinfo.value.to_dict()
    assert payload["code"] == ErrorCode.INVALID_TRANSITION.value
    assert payload["detail"] == {"task_id": "task-9", "from": "COMPLETED", "to": "RUNNING"}


def test_is_terminal_matches_the_table():
    for state in TaskState:
        assert is_terminal(state) is (not allowed_from(state))


def test_permission_ladder_is_total_and_ordered():
    order = [
        PermissionLevel.READ_ONLY,
        PermissionLevel.PLAN,
        PermissionLevel.CONTROLLED_EDIT,
        PermissionLevel.BUILD_AND_TEST,
        PermissionLevel.FULL_DEVELOPMENT,
    ]
    for higher_index, higher in enumerate(order):
        for lower_index, lower in enumerate(order):
            assert permission_at_least(higher, lower) is (higher_index >= lower_index)


def test_contract_covers_all_eight_apis():
    """PAF §8.3 names eight APIs; the table must not silently lose one."""
    expected = {
        "engine.register",
        "task.submit",
        "task.status",
        "task.control",
        "task.events",
        "task.artifacts",
        "context.resolve",
        "task.result",
    }
    assert expected <= set(API_CONTRACT)
    assert all(value["method"] in {"GET", "POST", "DELETE"} for value in API_CONTRACT.values())


def test_contract_document_serialises_with_schemas():
    document = contract_document()
    assert set(document) == set(API_CONTRACT)
    submit = document["task.submit"]
    assert submit["method"] == "POST"
    assert submit["path"] == "/v1/tasks"
    assert submit["request_schema"]["type"] == "object"
    assert "objective" in submit["request_schema"]["properties"]
    assert document["task.events"]["sse"] is True
    assert document["task.artifacts"]["response_schema"]["type"] == "array"


def test_routes_are_unique():
    pairs = routes()
    assert len(pairs) == len(set(pairs))
