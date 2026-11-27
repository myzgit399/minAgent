"""End-to-end Gateway <-> Engine contract (PAF §8.4, §14 A–G).

Everything here drives the *real* Gateway app and a *real* engine server over
loopback TCP: submission, live event streaming, artifacts, control verbs,
approval, retry, recovery.  No fake client and no sleeps in the assertions.
"""

from __future__ import annotations

import asyncio

import pytest

from engines.protocol.models import (
    Artifact,
    ArtifactKind,
    EngineCapability,
    EngineContext,
    EngineInfo,
    EngineResult,
    Task,
    TaskState,
)
from engines.runtime import create_engine_app
from tests.engines.helpers import (
    build_gateway,
    engine_info,
    engine_server,
    gateway_client,
    task_body,
)


class RecordingEngine:
    """Emits progress, one artifact, then completes."""

    info = EngineInfo(
        engine_id="recording",
        name="Recording Engine",
        version="1.0.0",
        capabilities=[EngineCapability.PLANNING, EngineCapability.TEST],
        endpoint="http://unset.test",
    )

    def __init__(self, *, steps: int = 3) -> None:
        self.steps = steps
        self.seen: list[EngineContext] = []

    async def run(self, context: EngineContext, emit, control) -> EngineResult:
        self.seen.append(context)
        for index in range(self.steps):
            await control.checkpoint()
            await emit.progress(f"step {index + 1}")

        await emit.artifact(
            Artifact(
                task_id=context.task_id,
                kind=ArtifactKind.TASK_PLAN,
                content="# plan\n",
                media_type="text/markdown",
                title="plan",
            )
        )
        return EngineResult(state=TaskState.COMPLETED, summary="recorded", data={"steps": self.steps})


class CancellingEngine:
    info = EngineInfo(
        engine_id="cancelling",
        name="Cancelling Engine",
        version="1.0.0",
        capabilities=[EngineCapability.PLANNING],
        endpoint="http://unset.test",
    )

    async def run(self, context: EngineContext, emit, control) -> EngineResult:
        while True:
            await control.checkpoint()
            await emit.progress("working")
            await asyncio.sleep(0.01)
        return EngineResult()  # pragma: no cover - unreachable


class ApprovingEngine:
    info = EngineInfo(
        engine_id="approving",
        name="Approving Engine",
        version="1.0.0",
        capabilities=[EngineCapability.CODE_EDITING],
        endpoint="http://unset.test",
    )

    async def run(self, context: EngineContext, emit, control) -> EngineResult:
        await control.request_approval(emit, prompt="apply edits?")
        await emit.progress("edits applied")
        return EngineResult(state=TaskState.COMPLETED, summary="approved and applied")


class FailingEngine:
    info = EngineInfo(
        engine_id="failing",
        name="Failing Engine",
        version="1.0.0",
        capabilities=[EngineCapability.BUILD],
        endpoint="http://unset.test",
    )

    async def run(self, context: EngineContext, emit, control) -> EngineResult:
        raise RuntimeError("compiler exploded")


async def _wait_for_event(queue, event_type: str, *, timeout: float = 10.0):
    """Drain *queue* until *event_type* arrives (stream closed first → fail)."""
    while True:
        event = await asyncio.wait_for(queue.get(), timeout=timeout)
        if event is None:
            pytest.fail(f"event stream closed before {event_type}")
        if event.event_type == event_type:
            return event


@pytest.mark.anyio
async def test_register_then_submit_completes_with_events_and_artifacts(
    store, bus, artifacts, registry
):
    engine = RecordingEngine(steps=2)
    app, dispatcher = build_gateway(store, bus, artifacts, registry)
    async with engine_server(create_engine_app(engine)) as url:
        async with gateway_client(app) as client:
            registered = await client.post("/v1/engines", json=engine_info(engine, url))
            assert registered.status_code == 200
            assert registered.json()["engine_id"] == "recording"
            assert registered.json()["status"] == "available"
            assert registered.json()["endpoint"] == url

            listed = (await client.get("/v1/engines")).json()
            assert [item["engine_id"] for item in listed] == ["recording"]

            submitted = await client.post("/v1/tasks", json=task_body("recording", task_id="task-1"))
            assert submitted.status_code == 201
            task_id = submitted.json()["task_id"]
            assert submitted.json()["state"] == "QUEUED"

            await dispatcher.wait(task_id)

            status = (await client.get(f"/v1/tasks/{task_id}")).json()
            assert status["state"] == "COMPLETED"
            assert status["result"]["summary"] == "recorded"
            assert status["result"]["steps"] == 2

            stored = store.events_after(task_id)
            types = [event.event_type for event in stored]
            assert types[0] == "task.created"
            assert "task.queued" in types
            assert types.count("task.progress") == 2
            assert types[-1] == "task.completed"
            assert [event.sequence for event in stored] == list(range(1, len(stored) + 1))

            artifact_list = (await client.get(f"/v1/tasks/{task_id}/artifacts")).json()
            assert [item["kind"] for item in artifact_list] == ["task_plan"]
            body = (
                await client.get(f"/v1/tasks/{task_id}/artifacts/{artifact_list[0]['artifact_id']}")
            ).json()
            assert body["body"] == "# plan\n"

            result = (await client.get(f"/v1/tasks/{task_id}/result")).json()
            assert result["state"] == "COMPLETED"
            assert result["data"]["steps"] == 2


@pytest.mark.anyio
async def test_sse_stream_replays_the_durable_log(store, bus, artifacts, registry):
    engine = RecordingEngine(steps=1)
    app, dispatcher = build_gateway(store, bus, artifacts, registry)
    async with engine_server(create_engine_app(engine)) as url:
        async with gateway_client(app) as client:
            await client.post("/v1/engines", json=engine_info(engine, url))
            await client.post("/v1/tasks", json=task_body("recording", task_id="task-sse"))
            await dispatcher.wait("task-sse")

            frames: list[str] = []
            async with client.stream("GET", "/v1/tasks/task-sse/events") as response:
                assert response.status_code == 200
                assert response.headers["content-type"].startswith("text/event-stream")
                async for line in response.aiter_lines():
                    if line.startswith("event:"):
                        frames.append(line.split(":", 1)[1].strip())

            assert frames[0] == "task.created"
            assert frames[-1] == "task.completed"

            # Resume from a cursor: only the events after it come back.
            resumed: list[str] = []
            async with client.stream(
                "GET", "/v1/tasks/task-sse/events", headers={"Last-Event-ID": "2"}
            ) as response:
                async for line in response.aiter_lines():
                    if line.startswith("event:"):
                        resumed.append(line.split(":", 1)[1].strip())
            assert "task.created" not in resumed
            assert resumed[-1] == "task.completed"


@pytest.mark.anyio
async def test_cancel_stops_a_running_task(store, bus, artifacts, registry):
    engine = CancellingEngine()
    app, dispatcher = build_gateway(store, bus, artifacts, registry)
    async with engine_server(create_engine_app(engine)) as url:
        async with gateway_client(app) as client:
            await client.post("/v1/engines", json=engine_info(engine, url))
            queue = bus.subscribe("task-cancel")
            await client.post("/v1/tasks", json=task_body("cancelling", task_id="task-cancel"))

            await _wait_for_event(queue, "task.started")

            cancelled = await client.post(
                "/v1/tasks/task-cancel/control",
                json={"action": "cancel", "payload": {"reason": "user"}},
            )
            assert cancelled.status_code == 200
            await dispatcher.wait("task-cancel")

            status = (await client.get("/v1/tasks/task-cancel")).json()
            assert status["state"] == "CANCELLED"


@pytest.mark.anyio
async def test_approval_round_trip_then_completion(store, bus, artifacts, registry):
    engine = ApprovingEngine()
    app, dispatcher = build_gateway(store, bus, artifacts, registry)
    async with engine_server(create_engine_app(engine)) as url:
        async with gateway_client(app) as client:
            await client.post("/v1/engines", json=engine_info(engine, url))
            queue = bus.subscribe("task-approve")
            await client.post("/v1/tasks", json=task_body("approving", task_id="task-approve"))

            event = await _wait_for_event(queue, "task.approval.required")
            assert event.status is TaskState.WAITING_APPROVAL

            approved = await client.post(
                "/v1/tasks/task-approve/control", json={"action": "approve"}
            )
            assert approved.status_code == 200
            await dispatcher.wait("task-approve")

            status = (await client.get("/v1/tasks/task-approve")).json()
            assert status["state"] == "COMPLETED"
            types = [item.event_type for item in store.events_after("task-approve")]
            assert "task.approved" in types


@pytest.mark.anyio
async def test_rejected_approval_fails_the_task(store, bus, artifacts, registry):
    engine = ApprovingEngine()
    app, dispatcher = build_gateway(store, bus, artifacts, registry)
    async with engine_server(create_engine_app(engine)) as url:
        async with gateway_client(app) as client:
            await client.post("/v1/engines", json=engine_info(engine, url))
            queue = bus.subscribe("task-reject")
            await client.post("/v1/tasks", json=task_body("approving", task_id="task-reject"))

            await _wait_for_event(queue, "task.approval.required")

            await client.post(
                "/v1/tasks/task-reject/control",
                json={"action": "reject", "payload": {"reason": "no"}},
            )
            await dispatcher.wait("task-reject")

            status = (await client.get("/v1/tasks/task-reject")).json()
            assert status["state"] == "FAILED"
            assert status["error"]["code"] == "approval_denied"


@pytest.mark.anyio
async def test_engine_exception_becomes_a_failed_task(store, bus, artifacts, registry):
    app, dispatcher = build_gateway(store, bus, artifacts, registry)
    async with engine_server(create_engine_app(FailingEngine())) as url:
        async with gateway_client(app) as client:
            await client.post("/v1/engines", json=engine_info(FailingEngine(), url))
            await client.post("/v1/tasks", json=task_body("failing", task_id="task-fail"))
            await dispatcher.wait("task-fail")

            status = (await client.get("/v1/tasks/task-fail")).json()
            assert status["state"] == "FAILED"
            assert "compiler exploded" in status["error"]["message"]


@pytest.mark.anyio
async def test_retry_after_failure_requeues_the_task(store, bus, artifacts, registry):
    app, dispatcher = build_gateway(store, bus, artifacts, registry)
    async with engine_server(create_engine_app(FailingEngine())) as url:
        async with gateway_client(app) as client:
            await client.post("/v1/engines", json=engine_info(FailingEngine(), url))
            await client.post("/v1/tasks", json=task_body("failing", task_id="task-retry"))
            await dispatcher.wait("task-retry")
            assert (await client.get("/v1/tasks/task-retry")).json()["state"] == "FAILED"

            retried = await client.post("/v1/tasks/task-retry/control", json={"action": "retry"})
            assert retried.status_code == 200
            await dispatcher.wait("task-retry")

            types = [item.event_type for item in store.events_after("task-retry")]
            assert types.count("task.queued") == 2
            assert (await client.get("/v1/tasks/task-retry")).json()["state"] == "FAILED"


@pytest.mark.anyio
async def test_unknown_engine_and_task_map_to_404(store, bus, artifacts, registry):
    app, _dispatcher = build_gateway(store, bus, artifacts, registry)
    async with engine_server(create_engine_app(RecordingEngine())) as url:
        async with gateway_client(app) as client:
            missing_engine = await client.post("/v1/tasks", json=task_body("ghost"))
            assert missing_engine.status_code == 404
            assert missing_engine.json()["code"] == "engine_not_found"

            missing_task = await client.get("/v1/tasks/task-nope")
            assert missing_task.status_code == 404
            assert missing_task.json()["code"] == "task_not_found"


@pytest.mark.anyio
async def test_control_rejects_stale_revision(store, bus, artifacts, registry):
    engine = RecordingEngine(steps=1)
    app, dispatcher = build_gateway(store, bus, artifacts, registry)
    async with engine_server(create_engine_app(engine)) as url:
        async with gateway_client(app) as client:
            await client.post("/v1/engines", json=engine_info(engine, url))
            await client.post("/v1/tasks", json=task_body("recording", task_id="task-rev"))
            await dispatcher.wait("task-rev")

            stale = await client.post(
                "/v1/tasks/task-rev/control", json={"action": "pause", "if_revision": 0}
            )
            assert stale.status_code == 409
            assert stale.json()["code"] == "task_not_controllable"


@pytest.mark.anyio
async def test_recovery_marks_mid_flight_tasks_interrupted(store, bus, artifacts, registry):
    """A Gateway that dies mid-task must not leave a task RUNNING forever."""
    store.create_task(
        Task(task_id="task-zombie", engine_id="recording", state=TaskState.RUNNING, objective="x")
    )
    app, _dispatcher = build_gateway(store, bus, artifacts, registry, recover=True)
    # httpx's ASGITransport does not run lifespan events, so drive the real
    # startup handler the way the server does.
    async with app.router.lifespan_context(app):
        async with gateway_client(app) as client:
            status = (await client.get("/v1/tasks/task-zombie")).json()
            assert status["state"] == "INTERRUPTED"
            assert status["error"]["code"] == "interrupted"


def test_implemented_routes_match_the_published_contract(store, bus, artifacts, registry):
    """Every route in ``API_CONTRACT`` must exist on the app, verbatim.

    Guards the one drift that matters: the contract is documentation *and* the
    thing tests assert against, so a rename in either place has to be deliberate.
    """
    from engines.protocol.schema import routes

    app, _dispatcher = build_gateway(store, bus, artifacts, registry)
    implemented = {
        (method, route.path)
        for route in app.routes
        if getattr(route, "methods", None)
        for method in route.methods
    }
    missing = [pair for pair in routes() if pair not in implemented]
    assert missing == [], f"contract routes missing from the app: {missing}"
