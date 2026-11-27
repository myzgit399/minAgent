"""Long-task lifecycle (PAF §13 Phase 3, §6.3).

Pause / resume / cancel / retry, durable state across a Gateway restart, event
replay, and independent parallel tasks.  Timing-sensitive assertions use
``asyncio.Event`` handshakes rather than sleeps.
"""

from __future__ import annotations

import asyncio

import pytest

from engines.gateway import TaskStore
from engines.protocol.models import (
    EngineCapability,
    EngineContext,
    EngineInfo,
    EngineResult,
    Task,
    TaskState,
)
from engines.runtime import create_engine_app
from engines.runtime.control import ControlHandle, Emitter, TaskCancelled
from tests.engines.helpers import (
    build_gateway,
    engine_info,
    engine_server,
    gateway_client,
    task_body,
)


class StepperEngine:
    """Emits one progress event per step, yielding at every checkpoint."""

    info = EngineInfo(
        engine_id="stepper",
        name="Stepper",
        version="1.0.0",
        capabilities=[EngineCapability.PLANNING],
        endpoint="http://unset.test",
    )

    def __init__(self, steps: int = 2) -> None:
        self.steps = steps
        self.at_first_step = asyncio.Event()

    async def run(self, context: EngineContext, emit, control) -> EngineResult:
        for index in range(self.steps):
            await control.checkpoint()
            await emit.progress(f"step {index + 1}")
            if index == 0:
                self.at_first_step.set()
        return EngineResult(state=TaskState.COMPLETED, summary="stepped", data={"steps": self.steps})


# ---------------------------------------------------------------------------
# ControlHandle unit behaviour
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_checkpoint_blocks_while_paused_and_wakes_on_resume():
    control = ControlHandle()
    passed = asyncio.Event()

    async def worker() -> None:
        await control.checkpoint()
        passed.set()

    task = asyncio.create_task(worker())
    control.pause()

    assert not passed.is_set()
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(passed.wait(), timeout=0.05)

    control.resume()
    await asyncio.wait_for(passed.wait(), timeout=1)
    await task


@pytest.mark.anyio
async def test_cancel_wakes_a_paused_checkpoint_and_raises():
    control = ControlHandle()
    control.pause()

    async def worker() -> None:
        await control.checkpoint()

    task = asyncio.create_task(worker())
    await asyncio.sleep(0)  # let it park
    control.cancel("stop now")

    with pytest.raises(TaskCancelled) as excinfo:
        await asyncio.wait_for(task, timeout=1)
    assert "stop now" in excinfo.value.reason


@pytest.mark.anyio
async def test_approval_and_input_wait_for_an_answer():
    control = ControlHandle()
    emit = Emitter("task-approval", "stepper")

    async def approve() -> None:
        await asyncio.sleep(0)
        control.answer({"action": "approve"})

    await asyncio.gather(
        control.request_approval(emit, prompt="ok?"), approve()
    )
    types = [event.event_type for event in emit.events]
    assert types == ["task.approval.required", "task.approved"]

    answer = await asyncio.gather(
        control.request_input(emit, prompt="which branch?"),
        _answer_soon(control, {"reply": "main"}),
    )
    assert answer[0] == {"reply": "main"}


async def _answer_soon(control: ControlHandle, payload: dict) -> None:
    await asyncio.sleep(0)
    control.answer(payload)


# ---------------------------------------------------------------------------
# Gateway integration
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_pause_and_resume_round_trip(store, bus, artifacts, registry):
    engine = StepperEngine(steps=1)
    app, dispatcher = build_gateway(store, bus, artifacts, registry)
    async with engine_server(create_engine_app(engine)) as url:
        async with gateway_client(app) as client:
            await client.post("/v1/engines", json=engine_info(engine, url))
            queue = bus.subscribe("task-pause")
            await client.post("/v1/tasks", json=task_body("stepper", task_id="task-pause"))

            while True:
                event = await asyncio.wait_for(queue.get(), timeout=10)
                if event is not None and event.event_type == "task.started":
                    break

            assert (await client.post("/v1/tasks/task-pause/control", json={"action": "pause"})).status_code == 200
            assert (await client.post("/v1/tasks/task-pause/control", json={"action": "resume"})).status_code == 200
            await dispatcher.wait("task-pause")

            status = (await client.get("/v1/tasks/task-pause")).json()
            assert status["state"] == "COMPLETED"
            types = [item.event_type for item in store.events_after("task-pause")]
            assert "task.progress" in types


@pytest.mark.anyio
async def test_parallel_tasks_have_independent_sequences(store, bus, artifacts, registry):
    engine = StepperEngine(steps=2)
    app, dispatcher = build_gateway(store, bus, artifacts, registry)
    async with engine_server(create_engine_app(engine)) as url:
        async with gateway_client(app) as client:
            await client.post("/v1/engines", json=engine_info(engine, url))
            await asyncio.gather(
                client.post("/v1/tasks", json=task_body("stepper", task_id="task-a")),
                client.post("/v1/tasks", json=task_body("stepper", task_id="task-b")),
            )
            await asyncio.gather(dispatcher.wait("task-a"), dispatcher.wait("task-b"))

            for task_id in ("task-a", "task-b"):
                events = store.events_after(task_id)
                assert [event.sequence for event in events] == list(range(1, len(events) + 1))
                assert events[-1].event_type == "task.completed"
                assert (await client.get(f"/v1/tasks/{task_id}")).json()["state"] == "COMPLETED"

            listed = (await client.get("/v1/tasks")).json()
            assert {item["task_id"] for item in listed} == {"task-a", "task-b"}


def test_task_state_survives_a_store_reopen(tmp_path):
    path = tmp_path / "gateway.db"
    first = TaskStore(path)
    first.create_task(
        Task(task_id="task-persist", engine_id="stepper", state=TaskState.RUNNING, objective="long job")
    )
    from engines.protocol.models import TaskEvent

    first.append_event(
        TaskEvent(event_id="evt-1", task_id="task-persist", engine_id="stepper", event_type="task.started", sequence=1)
    )
    first.close()

    second = TaskStore(path)
    try:
        task = second.get_task("task-persist")
        assert task is not None
        assert task.state is TaskState.RUNNING
        assert task.objective == "long job"
        assert [event.event_type for event in second.events_after("task-persist")] == ["task.started"]
        assert [item.task_id for item in second.unfinished_tasks()] == ["task-persist"]
    finally:
        second.close()


def test_recovery_skips_tasks_that_never_started(store, bus, artifacts, registry):
    from engines.gateway import (
        ArtifactStore,
        EngineRegistry,
        EventBus,
        TaskDispatcher,
    )

    store.create_task(
        Task(task_id="task-new", engine_id="stepper", state=TaskState.CREATED, objective="queued")
    )
    dispatcher = TaskDispatcher(store, EventBus(), ArtifactStore(store, root=artifacts.root), EngineRegistry())

    assert dispatcher.recover() == []
    assert store.get_task("task-new").state is TaskState.CREATED


def test_heartbeat_advances_and_marks_status(registry):
    from engines.protocol.models import EngineStatus

    info = EngineInfo(
        engine_id="stepper",
        name="Stepper",
        version="1",
        capabilities=[EngineCapability.PLANNING],
        endpoint="http://stepper.test",
    )
    registry.register(info)

    first = registry.heartbeat("stepper")
    second = registry.heartbeat("stepper", status=EngineStatus.BUSY)

    assert second.heartbeat == first.heartbeat + 1
    assert second.status is EngineStatus.BUSY
    assert [item.engine_id for item in registry.with_capability(EngineCapability.PLANNING)] == ["stepper"]
    assert registry.with_capability(EngineCapability.RESEARCH) == []


def test_register_requires_an_endpoint(registry):
    info = EngineInfo(engine_id="noendpoint", name="X", version="1")
    with pytest.raises(ValueError):
        registry.register(info)


@pytest.mark.anyio
async def test_event_stream_reconnect_does_not_duplicate(store, bus, artifacts, registry):
    engine = StepperEngine(steps=1)
    app, dispatcher = build_gateway(store, bus, artifacts, registry)
    async with engine_server(create_engine_app(engine)) as url:
        async with gateway_client(app) as client:
            await client.post("/v1/engines", json=engine_info(engine, url))
            await client.post("/v1/tasks", json=task_body("stepper", task_id="task-replay"))
            await dispatcher.wait("task-replay")

            all_ids = [event.sequence for event in store.events_after("task-replay")]
            cursor = all_ids[1]

            resumed = []
            async with client.stream(
                "GET", "/v1/tasks/task-replay/events", headers={"Last-Event-ID": str(cursor)}
            ) as response:
                async for line in response.aiter_lines():
                    if line.startswith("id:"):
                        resumed.append(int(line.split(":", 1)[1]))

            assert resumed == [value for value in all_ids if value > cursor]
