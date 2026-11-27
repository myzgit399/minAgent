"""Research and Automation engines (PAF §13 Phase 5).

Two non-coding engines on the same contract.  Research is read-only by
construction; Automation is where the permission ceiling and the program
allowlist are load-bearing.
"""

from __future__ import annotations

import asyncio

import pytest

from engines.automation import AutomationEngine, CommandNotAllowed
from engines.CodingEngine import CommandResult
from engines.protocol.models import (
    ArtifactKind,
    EngineCapability,
    EngineContext,
    EngineInfo,
    PermissionLevel,
    ProjectInfo,
    TaskState,
)
from engines.research import ResearchEngine
from engines.runtime import create_engine_app
from engines.runtime.control import ControlHandle, Emitter
from knowledge import KnowledgeStore, StoreKnowledge
from tests.engines.helpers import (
    build_gateway,
    engine_info,
    engine_server,
    gateway_client,
    task_body,
)


class FakeKnowledgeSearch:
    def __init__(self, hits):
        self.hits = hits
        self.queries: list[str] = []

    def search(self, query: str, *, limit: int = 20):
        self.queries.append(query)
        return self.hits[:limit]


class FakeHit:
    def __init__(self, scope, key, title, snippet):
        self.scope = scope
        self.key = key
        self.title = title
        self.snippet = snippet


class FakeFetcher:
    def __init__(self, pages=None, *, fail=()):
        self.pages = pages or {}
        self.fail = set(fail)
        self.fetched: list[str] = []

    async def fetch(self, url: str) -> str:
        self.fetched.append(url)
        if url in self.fail:
            raise RuntimeError("connection refused")
        return self.pages.get(url, "")


class FakeRunner:
    def __init__(self, results):
        self.results = list(results)
        self.calls: list[list[str]] = []

    async def run(self, command, cwd, *, timeout: float = 300.0) -> CommandResult:
        self.calls.append(list(command))
        return self.results.pop(0)


def research_context(**options) -> EngineContext:
    return EngineContext(
        task_id="task-research",
        objective="how does the HTTP API work",
        project=ProjectInfo(path="", name=""),
        permissions=PermissionLevel.READ_ONLY,
        options=options,
    )


async def run(engine, context, *, control=None):
    emit = Emitter(context.task_id, engine.info.engine_id)
    control = control or ControlHandle()
    return await engine.run(context, emit, control), emit


# ---------------------------------------------------------------------------
# Research
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_research_digest_cites_knowledge_and_urls(tmp_path):
    knowledge = FakeKnowledgeSearch(
        [FakeHit("project", "katago", "KataGo", "the HTTP handler is in api.py")]
    )
    fetcher = FakeFetcher(
        {"https://example.test/doc": "Documented behaviour."},
        fail={"https://example.test/gone"},
    )
    engine = ResearchEngine(knowledge=knowledge, fetcher=fetcher)

    result, emit = await run(
        engine, research_context(urls=["https://example.test/doc", "https://example.test/gone"])
    )

    assert result.state is TaskState.COMPLETED
    assert knowledge.queries == ["how does the HTTP API work"]
    assert fetcher.fetched == ["https://example.test/doc", "https://example.test/gone"]
    kinds = [event.data["artifact"]["kind"] for event in emit.events if event.event_type == "artifact.created"]
    assert ArtifactKind.RESEARCH_REPORT.value in kinds

    report = next(
        event.data["artifact"]["content"]
        for event in emit.events
        if event.event_type == "artifact.created" and event.data["artifact"]["kind"] == ArtifactKind.RESEARCH_REPORT.value
    )
    assert "project/katago" in report
    assert "https://example.test/doc" in report
    assert "fetch failed" in report  # a dead link is a finding, not a crash
    assert len(result.data["sources"]) == 3


@pytest.mark.anyio
async def test_research_without_sources_completes_with_zero():
    engine = ResearchEngine(knowledge=FakeKnowledgeSearch([]))

    result, emit = await run(engine, research_context())

    assert result.state is TaskState.COMPLETED
    assert result.data["sources"] == []
    assert not [event for event in emit.events if event.event_type == "artifact.created"]


@pytest.mark.anyio
async def test_research_scans_the_project_for_evidence(tmp_path):
    project = tmp_path / "proj"
    (project / "src").mkdir(parents=True)
    (project / "src" / "http_api.py").write_text("def handler(): pass\n", encoding="utf-8")
    (project / "pyproject.toml").write_text('[project]\nname="p"\n', encoding="utf-8")

    engine = ResearchEngine()
    context = EngineContext(
        task_id="task-scan",
        objective="explain the http api handler",
        project=ProjectInfo(path=str(project), name="p"),
        permissions=PermissionLevel.READ_ONLY,
    )

    result, _emit = await run(engine, context)

    assert result.state is TaskState.COMPLETED
    assert any(source["kind"] == "file" for source in result.data["sources"])


# ---------------------------------------------------------------------------
# Automation
# ---------------------------------------------------------------------------


def automation_context(commands, permissions=PermissionLevel.BUILD_AND_TEST, **options) -> EngineContext:
    return EngineContext(
        task_id="task-auto",
        objective="run the checks",
        project=ProjectInfo(path=".", name="proj"),
        permissions=permissions,
        options={"commands": commands, **options},
    )


@pytest.mark.anyio
async def test_automation_runs_allowlisted_commands_and_logs():
    runner = FakeRunner(
        [
            CommandResult(command=["git", "status"], cwd=".", exit_code=0, stdout="clean"),
            CommandResult(command=["python", "-V"], cwd=".", exit_code=0, stdout="3.11.9"),
        ]
    )
    engine = AutomationEngine(runner=runner)

    result, emit = await run(engine, automation_context([["git", "status"], "python -V"]))

    assert result.state is TaskState.COMPLETED
    assert runner.calls == [["git", "status"], ["python", "-V"]]
    log = next(
        event.data["artifact"]["content"]
        for event in emit.events
        if event.event_type == "artifact.created"
    )
    assert "$ git status" in log
    assert "clean" in log


@pytest.mark.anyio
async def test_automation_refuses_a_non_allowlisted_program():
    runner = FakeRunner([])
    engine = AutomationEngine(runner=runner)

    result, _emit = await run(engine, automation_context([["rm", "-rf", "/"]]))

    assert result.state is TaskState.FAILED
    assert result.error["code"] == "permission_denied"
    assert "not allowlisted" in result.error["message"]
    assert runner.calls == []


@pytest.mark.anyio
async def test_automation_refuses_below_build_and_test_permission():
    runner = FakeRunner([])
    engine = AutomationEngine(runner=runner)

    result, _emit = await run(engine, automation_context([["git", "status"]], permissions=PermissionLevel.PLAN))

    assert result.state is TaskState.FAILED
    assert result.error["code"] == "permission_denied"
    assert runner.calls == []


@pytest.mark.anyio
async def test_automation_stops_at_the_first_failure():
    runner = FakeRunner(
        [
            CommandResult(command=["git", "status"], cwd=".", exit_code=0),
            CommandResult(command=["python", "x.py"], cwd=".", exit_code=2, stderr="boom"),
        ]
    )
    engine = AutomationEngine(runner=runner)

    result, emit = await run(engine, automation_context([["git", "status"], ["python", "x.py"], ["echo", "never"]]))

    assert result.state is TaskState.FAILED
    assert "exit 2" in result.summary
    assert runner.calls == [["git", "status"], ["python", "x.py"]]
    assert [event.event_type for event in emit.events].count("artifact.created") == 1


@pytest.mark.anyio
async def test_automation_rejects_an_empty_command_list():
    engine = AutomationEngine(runner=FakeRunner([]))
    result, _emit = await run(engine, automation_context([]))
    assert result.state is TaskState.FAILED
    assert result.error["code"] == "invalid_request"


def test_allowlist_check_accepts_paths_but_compares_programs():
    engine = AutomationEngine(runner=FakeRunner([]))
    engine.check([["C:/Program Files/Git/bin/git.exe", "status"]])
    with pytest.raises(CommandNotAllowed):
        engine.check([["powershell", "-c", "rm -rf /"]])


# ---------------------------------------------------------------------------
# Gateway routes by capability across all three engines
# ---------------------------------------------------------------------------


@pytest.mark.anyio
async def test_gateway_routes_each_engine_over_the_same_contract(store, bus, artifacts, registry):
    engines = [
        ResearchEngine(knowledge=FakeKnowledgeSearch([FakeHit("project", "k", "K", "s")])),
        AutomationEngine(
            runner=FakeRunner([CommandResult(command=["echo", "hi"], cwd=".", exit_code=0, stdout="hi")])
        ),
    ]
    app, dispatcher = build_gateway(store, bus, artifacts, registry)

    servers = []
    try:
        urls = []
        for engine in engines:
            ctx = engine_server(create_engine_app(engine))
            urls.append(await ctx.__aenter__())
            servers.append(ctx)

        async with gateway_client(app) as client:
            for engine, url in zip(engines, urls):
                response = await client.post("/v1/engines", json=engine_info(engine, url))
                assert response.status_code == 200

            listed = (await client.get("/v1/engines")).json()
            assert {item["engine_id"] for item in listed} == {"research", "automation"}
            assert registry.with_capability(EngineCapability.RESEARCH)[0].engine_id == "research"
            assert registry.with_capability(EngineCapability.AUTOMATION)[0].engine_id == "automation"

            research_body = task_body("research", task_id="task-r", objective="explain the http api")
            research_body["permissions"] = "read_only"
            await client.post("/v1/tasks", json=research_body)
            await dispatcher.wait("task-r")

            auto_body = task_body("automation", task_id="task-a", objective="run checks")
            auto_body["permissions"] = "build_and_test"
            auto_body["options"] = {"commands": [["echo", "hi"]]}
            await client.post("/v1/tasks", json=auto_body)
            await dispatcher.wait("task-a")

            for task_id, report_kind in (("task-r", "research_report"), ("task-a", "log")):
                status = (await client.get(f"/v1/tasks/{task_id}")).json()
                assert status["state"] == "COMPLETED", status
                kinds = [
                    item["kind"] for item in (await client.get(f"/v1/tasks/{task_id}/artifacts")).json()
                ]
                assert report_kind in kinds
    finally:
        for ctx in servers:
            await ctx.__aexit__(None, None, None)
