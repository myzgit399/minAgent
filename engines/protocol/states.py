"""Task state machine (PAF §6.3).

The diagram in the SPEC is a *graph*, not a linear order: a long-running task
may bounce between ``RUNNING`` and the two waiting states many times, and both
``FAILED`` and ``INTERRUPTED`` can be retried.  Encoding it once here keeps the
Gateway, the engines and the tests from each re-deriving their own subset.
"""

from __future__ import annotations

from typing import FrozenSet, Mapping

from engines.protocol.errors import InvalidTransition
from engines.protocol.models import TaskState

#: Terminal states never transition again except through an explicit retry.
TERMINAL: FrozenSet[TaskState] = frozenset({TaskState.COMPLETED})

#: ``from -> {allowed to}``.  Anything absent is a programming error.
_TRANSITIONS: Mapping[TaskState, FrozenSet[TaskState]] = {
    TaskState.CREATED: frozenset({TaskState.QUEUED, TaskState.CANCELLED, TaskState.FAILED}),
    TaskState.QUEUED: frozenset(
        {TaskState.RUNNING, TaskState.CANCELLED, TaskState.FAILED, TaskState.INTERRUPTED}
    ),
    TaskState.RUNNING: frozenset(
        {
            TaskState.WAITING_APPROVAL,
            TaskState.WAITING_INPUT,
            TaskState.COMPLETED,
            TaskState.FAILED,
            TaskState.CANCELLED,
            TaskState.INTERRUPTED,
        }
    ),
    # Approval / input are round-trips back into RUNNING.
    TaskState.WAITING_APPROVAL: frozenset(
        {TaskState.RUNNING, TaskState.CANCELLED, TaskState.INTERRUPTED, TaskState.FAILED}
    ),
    TaskState.WAITING_INPUT: frozenset(
        {TaskState.RUNNING, TaskState.CANCELLED, TaskState.INTERRUPTED, TaskState.FAILED}
    ),
    # Retry re-queues; give up cancels or fails.
    TaskState.INTERRUPTED: frozenset(
        {TaskState.QUEUED, TaskState.CANCELLED, TaskState.FAILED}
    ),
    TaskState.FAILED: frozenset({TaskState.QUEUED}),
    TaskState.CANCELLED: frozenset({TaskState.QUEUED}),
    TaskState.COMPLETED: frozenset(),
}


def allowed_from(state: TaskState) -> FrozenSet[TaskState]:
    """States reachable from *state* in one step."""
    return _TRANSITIONS.get(state, frozenset())


def can_transition(current: TaskState, target: TaskState) -> bool:
    """Whether ``current -> target`` is legal.  Idempotent transitions are legal."""
    if current is target:
        return True
    return target in allowed_from(current)


def ensure_transition(current: TaskState, target: TaskState, *, task_id: str = "") -> TaskState:
    """Return *target*, raising :class:`InvalidTransition` when illegal."""
    if not can_transition(current, target):
        raise InvalidTransition(current, target, task_id=task_id)
    return target


def is_terminal(state: TaskState) -> bool:
    return state in TERMINAL
