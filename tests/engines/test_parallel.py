"""Bounded parallel fan-out: isolation, caps, timeouts, cancellation."""

from __future__ import annotations

import asyncio
import time

import pytest

from engines.CodingEngine.parallel import (
    TaskOutcome,
    map_parallel,
    run_parallel,
    run_parallel_sync,
    summarise,
)


def _echo(value, delay=0.0):
    async def task():
        if delay:
            await asyncio.sleep(delay)
        return value

    return task()


def _boom(exc: Exception):
    async def task():
        raise exc

    return task()


# ---------------------------------------------------------------------------
# results
# ---------------------------------------------------------------------------


def test_all_tasks_run_in_declaration_order():
    outcomes = run_parallel_sync([("b", _echo(2)), ("a", _echo(1))])

    assert [outcome.name for outcome in outcomes] == ["b", "a"]
    assert [outcome.result for outcome in outcomes] == [2, 1]
    assert all(outcome.ok for outcome in outcomes)


def test_empty_task_list_returns_empty():
    assert run_parallel_sync([]) == []


def test_one_failure_does_not_cancel_siblings():
    async def scenario():
        return await run_parallel(
            [("ok", _echo("fine")), ("bad", _boom(ValueError("nope"))), ("also", _echo("fine"))]
        )

    outcomes = asyncio.run(scenario())

    by_name = {outcome.name: outcome for outcome in outcomes}
    assert by_name["ok"].ok is True
    assert by_name["also"].ok is True
    assert by_name["bad"].ok is False
    assert "ValueError: nope" in by_name["bad"].error


def test_outcome_records_duration():
    async def scenario():
        return await run_parallel([("slow", _echo("x", delay=0.05))])

    outcome = asyncio.run(scenario())[0]

    assert outcome.duration_ms >= 40


# ---------------------------------------------------------------------------
# bounds
# ---------------------------------------------------------------------------


def test_concurrency_cap_is_respected():
    active = 0
    peak = 0

    async def track():
        nonlocal active, peak
        active += 1
        peak = max(peak, active)
        await asyncio.sleep(0.03)
        active -= 1
        return "done"

    async def scenario():
        return await run_parallel([(f"t{i}", track()) for i in range(8)], max_concurrency=3)

    outcomes = asyncio.run(scenario())

    assert all(outcome.ok for outcome in outcomes)
    assert peak <= 3
    assert peak >= 2  # it really did run concurrently


def test_zero_concurrency_is_clamped_to_one():
    async def scenario():
        return await run_parallel([("a", _echo(1)), ("b", _echo(2))], max_concurrency=0)

    assert [outcome.result for outcome in asyncio.run(scenario())] == [1, 2]


def test_timeout_is_per_task_and_reported():
    async def scenario():
        return await run_parallel(
            [("fast", _echo("ok")), ("slow", _echo("late", delay=2.0))], timeout=0.1
        )

    by_name = {outcome.name: outcome for outcome in asyncio.run(scenario())}

    assert by_name["fast"].ok is True
    assert by_name["slow"].ok is False
    assert by_name["slow"].timed_out is True
    assert "timed out" in by_name["slow"].error


# ---------------------------------------------------------------------------
# cancellation
# ---------------------------------------------------------------------------


def test_cancelling_the_caller_cancels_children():
    started = asyncio.Event()

    async def slow():
        started.set()
        await asyncio.sleep(10)

    async def scenario():
        task = asyncio.ensure_future(run_parallel([("slow", slow())]))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())


# ---------------------------------------------------------------------------
# map and summarise
# ---------------------------------------------------------------------------


def test_map_parallel_names_branches():
    async def scenario():
        return await map_parallel([1, 2, 3], lambda value: _echo(value * 2), name_of=str)

    outcomes = asyncio.run(scenario())

    assert [outcome.name for outcome in outcomes] == ["1", "2", "3"]
    assert [outcome.result for outcome in outcomes] == [2, 4, 6]


def test_summarise_counts_failures_and_timeouts():
    outcomes = [
        TaskOutcome(name="a", ok=True, duration_ms=10),
        TaskOutcome(name="b", ok=False, duration_ms=5),
        TaskOutcome(name="c", ok=False, timed_out=True, duration_ms=100),
        TaskOutcome(name="d", ok=False, cancelled=True, duration_ms=0),
    ]

    summary = summarise(outcomes)

    assert summary == {
        "total": 4,
        "ok": 1,
        "failed": 1,
        "timed_out": 1,
        "cancelled": 1,
        "duration_ms": 115,
    }


def test_outcome_wire_is_json_safe():
    outcome = TaskOutcome(name="a", ok=True, result=object(), duration_ms=1)

    assert isinstance(outcome.wire()["result"], str)


def test_outcome_wire_keeps_json_values():
    outcome = TaskOutcome(name="a", ok=True, result={"k": [1, 2]})

    assert outcome.wire()["result"] == {"k": [1, 2]}
