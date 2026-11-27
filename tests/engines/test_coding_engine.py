"""Coding Engine behaviour (PAF §7.1 A–E, §14 A–D).

The engine is exercised directly — no HTTP — so each capability is pinned
independently: analysis, planning, permission gating, editing, diffing and
build/test.  A fake edit provider and a fake runner keep it hermetic.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from engines.CodingEngine import (
    CodingEngine,
    CommandResult,
    Editor,
    FileEdit,
    PathEscape,
    analyse,
    plan_commands,
)
from engines.CodingEngine.planner import DeterministicPlanner
from engines.protocol.models import (
    ArtifactKind,
    EngineContext,
    PermissionLevel,
    ProjectInfo,
    TaskState,
)
from engines.runtime.control import ControlHandle, Emitter, TaskRejected

PROJECT = {
    "pyproject.toml": """[project]
name = "sample"
dependencies = ["httpx>=0.25", "pydantic>=2"]

[project.scripts]
sample = "sample.cli:main"
""",
    "src/sample/__init__.py": '"""Sample package."""\n',
    "src/sample/http_api.py": "def handle_request(request):\n    return {'ok': True}\n",
    "tests/test_http_api.py": "def test_ok():\n    assert True\n",
    "README.md": "# sample\n",
}


def make_project(root: Path) -> Path:
    for relative, content in PROJECT.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


class FakeEditProvider:
    """Proposes one deterministic edit — no model involved."""

    def __init__(self, edits: list[FileEdit]) -> None:
        self.edits = edits
        self.calls: list[tuple[str, int]] = []

    async def propose(self, context, analysis, plan) -> list[FileEdit]:
        self.calls.append((context.task_id, len(plan.files_to_change)))
        return list(self.edits)


class FakeRunner:
    def __init__(self, *, exit_code: int = 0, stdout: str = "ok") -> None:
        self.exit_code = exit_code
        self.stdout = stdout
        self.calls: list[list[str]] = []

    async def run(self, command, cwd, *, timeout: float = 300.0) -> CommandResult:
        self.calls.append(list(command))
        return CommandResult(
            command=list(command), cwd=cwd, exit_code=self.exit_code, stdout=self.stdout
        )


def context_for(
    root: Path,
    *,
    permissions: PermissionLevel = PermissionLevel.CONTROLLED_EDIT,
    objective: str = "update the HTTP API",
    require_approval: bool = False,
    **options,
) -> EngineContext:
    """Context for the sample project.

    ``require_approval`` defaults to ``False`` so a test that is not about the
    approval round-trip cannot hang waiting for one; the approval test opts in.
    """
    return EngineContext(
        task_id="task-coding",
        objective=objective,
        project=ProjectInfo(path=str(root), name="sample", vcs="none"),
        permissions=permissions,
        options={"require_approval": require_approval, **options},
    )


async def run_engine(engine: CodingEngine, context: EngineContext, *, control: ControlHandle | None = None):
    emit = Emitter(context.task_id, "coding")
    control = control or ControlHandle()
    result = await engine.run(context, emit, control)
    return result, emit


def test_analysis_detects_structure_dependencies_and_relevance(tmp_path):
    root = make_project(tmp_path / "sample")

    analysis = analyse(root, "update the HTTP API")

    assert analysis.name == "sample"
    assert analysis.file_count == len(PROJECT)
    assert analysis.languages["python"] >= 3
    assert "pyproject.toml" in analysis.manifests
    assert analysis.test_dirs == ["tests"]
    assert "src" in analysis.top_level
    group = next(item for item in analysis.dependencies if item.manifest == "pyproject.toml")
    assert "httpx>=0.25" in group.dependencies
    assert group.ecosystem == "python"
    assert group.scripts == {"sample": "sample.cli:main"}
    # The objective's keywords select the implementation file over the README.
    assert "src/sample/http_api.py" in analysis.relevant_files


def test_analysis_of_a_missing_path_reports_instead_of_raising(tmp_path):
    analysis = analyse(tmp_path / "does-not-exist", "anything")
    assert analysis.file_count == 0
    assert analysis.notes
    assert "not a directory" in analysis.notes[0]


@pytest.mark.anyio
async def test_plan_only_when_permission_is_read_only(tmp_path):
    root = make_project(tmp_path / "sample")
    engine = CodingEngine(edit_provider=FakeEditProvider([FileEdit(path="x.py", content="x")]))

    result, emit = await run_engine(engine, context_for(root, permissions=PermissionLevel.READ_ONLY))

    assert result.state is TaskState.COMPLETED
    assert result.data["edits_applied"] == 0
    assert not (root / "x.py").exists()
    plan_artifact = next(e for e in emit.events if e.event_type == "artifact.created")
    assert plan_artifact.data["artifact"]["kind"] == ArtifactKind.TASK_PLAN.value
    assert any(event.event_type == "task.plan.created" for event in emit.events)


@pytest.mark.anyio
async def test_no_edit_provider_stops_at_the_plan(tmp_path):
    root = make_project(tmp_path / "sample")
    engine = CodingEngine()

    result, emit = await run_engine(engine, context_for(root))

    assert result.state is TaskState.COMPLETED
    assert result.data["edits_applied"] == 0
    assert "plan only" in result.summary
    assert (root / "src/sample/http_api.py").read_text(encoding="utf-8").startswith("def handle_request")


@pytest.mark.anyio
async def test_edits_are_applied_diffed_and_reported(tmp_path):
    root = make_project(tmp_path / "sample")
    target = "src/sample/http_api.py"
    new_body = "def handle_request(request):\n    return {'ok': True, 'version': 2}\n"
    engine = CodingEngine(edit_provider=FakeEditProvider([FileEdit(path=target, content=new_body)]))

    result, emit = await run_engine(
        engine, context_for(root, permissions=PermissionLevel.CONTROLLED_EDIT)
    )

    assert result.state is TaskState.COMPLETED
    assert (root / target).read_text(encoding="utf-8") == new_body
    assert result.data["diff"]["files"] == [target]
    assert result.data["diff"]["additions"] >= 1
    assert result.data["diff"]["deletions"] >= 1

    kinds = [event.data["artifact"]["kind"] for event in emit.events if event.event_type == "artifact.created"]
    assert ArtifactKind.TASK_PLAN.value in kinds
    assert ArtifactKind.CODE_DIFF.value in kinds
    assert ArtifactKind.MODIFIED_FILES.value in kinds
    assert ArtifactKind.FINAL_REPORT.value in kinds

    diff_artifact = next(
        event.data["artifact"]
        for event in emit.events
        if event.event_type == "artifact.created" and event.data["artifact"]["kind"] == ArtifactKind.CODE_DIFF.value
    )
    assert f"--- a/{target}" in diff_artifact["content"]
    assert "version" in diff_artifact["content"]


@pytest.mark.anyio
async def test_build_and_test_failure_fails_the_task(tmp_path):
    root = make_project(tmp_path / "sample")
    engine = CodingEngine(
        edit_provider=FakeEditProvider([FileEdit(path="src/sample/__init__.py", content='""""""\n')]),
        runner=FakeRunner(exit_code=1, stdout="1 failed"),
    )

    result, emit = await run_engine(
        engine, context_for(root, permissions=PermissionLevel.BUILD_AND_TEST)
    )

    assert result.state is TaskState.FAILED
    assert result.error["code"] == "engine_error"
    kinds = [event.data["artifact"]["kind"] for event in emit.events if event.event_type == "artifact.created"]
    assert ArtifactKind.BUILD_LOG.value in kinds
    assert ArtifactKind.TEST_REPORT.value in kinds


@pytest.mark.anyio
async def test_build_and_test_success_completes_with_report(tmp_path):
    root = make_project(tmp_path / "sample")
    runner = FakeRunner(exit_code=0, stdout="1 passed")
    engine = CodingEngine(
        edit_provider=FakeEditProvider([FileEdit(path="README.md", content="# sample v2\n")]),
        runner=runner,
    )

    result, _emit = await run_engine(
        engine, context_for(root, permissions=PermissionLevel.BUILD_AND_TEST)
    )

    assert result.state is TaskState.COMPLETED
    assert result.data["test_report"]["failed"] == 0
    assert runner.calls, "the derived test command must have run"


@pytest.mark.anyio
async def test_rejected_approval_aborts_before_writing(tmp_path):
    root = make_project(tmp_path / "sample")
    engine = CodingEngine(
        edit_provider=FakeEditProvider([FileEdit(path="README.md", content="changed\n")])
    )
    control = ControlHandle()

    async def reject_when_asked() -> None:
        while True:
            await asyncio.sleep(0)
            control.answer({"action": "reject", "reason": "nope"})

    with pytest.raises(TaskRejected):
        await asyncio.wait_for(
            asyncio.gather(
                run_engine(engine, context_for(root, require_approval=True), control=control),
                reject_when_asked(),
            ),
            timeout=5,
        )

    assert (root / "README.md").read_text(encoding="utf-8") == "# sample\n"


@pytest.mark.anyio
async def test_edit_outside_the_project_is_refused(tmp_path):
    root = make_project(tmp_path / "sample")
    engine = CodingEngine(
        edit_provider=FakeEditProvider([FileEdit(path="../escaped.py", content="nope\n")])
    )

    result, _emit = await run_engine(engine, context_for(root))

    assert result.state is TaskState.FAILED
    assert result.error["code"] == "permission_denied"
    assert not (tmp_path / "escaped.py").exists()


def test_editor_revert_restores_the_pre_image(tmp_path):
    root = make_project(tmp_path / "sample")
    editor = Editor(root)
    edit = FileEdit(path="README.md", content="# changed\n")

    diff = editor.apply([edit])
    assert diff.files == ["README.md"]
    assert (root / "README.md").read_text(encoding="utf-8") == "# changed\n"

    editor.revert([edit])
    assert (root / "README.md").read_text(encoding="utf-8") == "# sample\n"


def test_editor_skips_no_op_edits(tmp_path):
    root = make_project(tmp_path / "sample")
    editor = Editor(root)

    diff = editor.apply([FileEdit(path="README.md", content="# sample\n")])

    assert diff.files == []
    assert diff.unified == ""


def test_editor_refuses_absolute_escape(tmp_path):
    root = make_project(tmp_path / "sample")
    editor = Editor(root)

    with pytest.raises(PathEscape):
        editor.apply([FileEdit(path=str(tmp_path / "outside.py"), content="x")])


def test_plan_commands_are_derived_from_manifests(tmp_path):
    root = make_project(tmp_path / "sample")
    analysis = analyse(root, "check")

    build, test = plan_commands(analysis)

    assert build is None  # Python has no separate build step in this table
    assert test and test[0].endswith("python.exe") or test and "python" in test[0]


@pytest.mark.anyio
async def test_planner_reports_edit_requests_as_not_actionable(tmp_path):
    root = make_project(tmp_path / "sample")
    analysis = analyse(root, "refactor the HTTP API")

    plan = await DeterministicPlanner().build("refactor the HTTP API", analysis)

    assert plan.actionable is False
    assert any("model-backed editor" in note for note in plan.risks) or any(
        "model-backed editor" in step.detail for step in plan.steps
    )
    assert plan.test_strategy


@pytest.mark.anyio
async def test_planner_is_actionable_for_pure_analysis(tmp_path):
    root = make_project(tmp_path / "sample")
    analysis = analyse(root, "analyze the HTTP API")

    plan = await DeterministicPlanner().build("analyze the HTTP API", analysis)

    assert plan.actionable is True
    assert plan.steps


@pytest.mark.anyio
async def test_subprocess_runner_keeps_build_droppings_out_of_the_tree(tmp_path):
    """A verification run must not leave ``__pycache__`` / ``.pytest_cache`` behind."""
    import sys

    from engines.CodingEngine.testing import SubprocessRunner

    result = await SubprocessRunner().run(
        [sys.executable, "-c", "import os; print(os.environ.get('PYTHONDONTWRITEBYTECODE'))"],
        str(tmp_path),
    )

    assert result.exit_code == 0
    assert result.stdout.strip() == "1"
