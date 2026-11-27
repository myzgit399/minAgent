"""Capabilities borrowed from Grok Build, ported to the Coding Engine.

Each module came from a Rust crate in ``grok-engine/crates/codegen``:

| module      | source crate                |
|-------------|-----------------------------|
| ``fuzzy``   | ``xai-fuzzy-file-search``   |
| ``graph``   | ``xai-codebase-graph``      |
| ``gitstatus`` | ``xai-gix-status``        |
| ``worktree``| ``xai-fast-worktree``       |
| ``diffview``| ``xai-grok-pager-diff``     |

These pin the behaviour that makes each one worth porting rather than
reimplementing ad hoc.
"""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import pytest

from engines.CodingEngine import (
    CallbackEditProvider,
    Editor,
    build_hunks,
    build_navigator,
    changed_paths,
    compute_thread_limit,
    diff_stat,
    fuzzy_match,
    fuzzy_search,
    get_cache_path,
    hunks_to_patch,
    is_git_repo,
    load_index,
    save_index,
    status,
)
from engines.CodingEngine.diffview import ChangeTag, summarise
from engines.CodingEngine.graph import IndexBuilder
from engines.CodingEngine.worktree import WorktreeManager
from engines.protocol.models import EngineContext, ProjectInfo


# ---------------------------------------------------------------------------
# fuzzy
# ---------------------------------------------------------------------------


def test_fuzzy_requires_a_subsequence():
    assert fuzzy_match("api", "src/http_api.py") is not None
    assert fuzzy_match("xyz", "src/http_api.py") is None
    assert fuzzy_match("apix", "src/http_api.py") is None


def test_fuzzy_prefers_word_boundaries_and_short_paths():
    boundary = fuzzy_match("api", "src/api.py")
    scattered = fuzzy_match("api", "a_p_i_something_long.py")
    assert boundary is not None and scattered is not None
    assert boundary.score > scattered.score


def test_fuzzy_positions_point_at_the_match():
    match = fuzzy_match("api", "src/api.py")
    assert match is not None
    assert "".join("src/api.py"[index] for index in match.positions) == "api"


def test_fuzzy_search_orders_and_limits(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "api.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "src" / "api_client.py").write_text("y = 1\n", encoding="utf-8")
    (tmp_path / "README.md").write_text("# readme\n", encoding="utf-8")

    results = fuzzy_search(tmp_path, "api", limit=2)

    assert [item.path for item in results] == ["src/api.py", "src/api_client.py"]


# ---------------------------------------------------------------------------
# diffview
# ---------------------------------------------------------------------------


def test_build_hunks_tags_and_counts():
    hunks = build_hunks("a\nb\nc\n", "a\nB\nc\n")

    assert len(hunks) == 1
    tags = [line.tag for line in hunks[0].lines]
    assert ChangeTag.DELETE in tags
    assert ChangeTag.INSERT in tags
    stats = summarise(hunks)
    assert (stats["additions"], stats["deletions"]) == (1, 1)


def test_hunk_context_windows_around_the_change():
    before = "".join(f"line{i}\n" for i in range(20))
    after = before.replace("line10\n", "CHANGED\n")

    hunks = build_hunks(before, after, context=2)

    assert hunks[0].old_start == 9  # two lines of context precede the change
    assert sum(1 for line in hunks[0].lines if line.tag is ChangeTag.EQUAL) == 4


def test_hunks_to_patch_renders_unified_diff():
    patch = hunks_to_patch("src/x.py", build_hunks("a\n", "b\n"))
    assert patch.startswith("--- a/src/x.py\n+++ b/src/x.py\n@@")
    assert "-a" in patch and "+b" in patch


def test_no_change_yields_no_hunks():
    assert build_hunks("same\n", "same\n") == []


# ---------------------------------------------------------------------------
# graph
# ---------------------------------------------------------------------------


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture
def project(tmp_path) -> Path:
    root = tmp_path / "proj"
    write(root / "src" / "demo" / "__init__.py", '"""Demo."""\n')
    write(
        root / "src" / "demo" / "api.py",
        "class Handler:\n"
        "    def handle(self, request):\n"
        "        return format_response(request)\n"
        "\n"
        "def format_response(request):\n"
        "    return {'ok': True}\n",
    )
    write(root / "web" / "app.ts", "export function bootstrap(): void {}\n")
    write(root / "README.md", "# demo\n")
    return root


def test_index_finds_python_symbols_with_scopes(project):
    navigator, _cached = build_navigator(project, use_cache=False)

    handler = navigator.goto_definition("Handler").locations
    assert [(item.path, item.kind) for item in handler] == [("src/demo/api.py", "class")]

    scoped = navigator.goto_definition("Handler.handle").locations
    assert [(item.kind, item.scope) for item in scoped] == [("method", "Handler")]
    assert scoped[0].signature == "handle(self, request)"


def test_index_finds_references_and_skips_definitions(project):
    navigator, _cached = build_navigator(project, use_cache=False)

    result = navigator.find_references("format_response")

    locations = {(item.path, item.line) for item in result.locations}
    assert ("src/demo/api.py", 3) in locations  # the call site
    assert ("src/demo/api.py", 5) not in locations  # its own definition


def test_index_indexes_other_languages_and_skips_data_files(project):
    navigator, _cached = build_navigator(project, use_cache=False)

    assert [item.name for item in navigator.goto_definition("bootstrap").locations] == ["bootstrap"]
    assert "README.md" not in navigator.index.parsed


def test_outline_is_top_level_only(project):
    navigator, _cached = build_navigator(project, use_cache=False)

    names = [symbol.name for symbol in navigator.outline("src/demo/api.py")]

    assert names == ["Handler", "format_response"]


def test_index_cache_round_trips(project, tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "home"))

    first, cached_first = build_navigator(project)
    second, cached_second = build_navigator(project)

    assert cached_first is False
    assert cached_second is True
    assert [symbol.wire() for symbol in first.index.symbols] == [
        symbol.wire() for symbol in second.index.symbols
    ]
    # The cache lives under HERMES_HOME, never in the project.
    assert not (project / ".paf").exists()
    assert str(get_cache_path(project)).startswith(str(tmp_path / "home"))


def test_index_reports_syntax_errors_instead_of_raising(project):
    write(project / "src" / "broken.py", "def oops(:\n")

    navigator, _cached = build_navigator(project, use_cache=False)

    assert "src/broken.py" in navigator.index.skipped
    assert navigator.index.parsed  # the rest still indexed


def test_save_and_load_index_rejects_a_stale_version(project, tmp_path):
    index = IndexBuilder().build(project)
    target = tmp_path / "graph.json"
    save_index(index, target)
    assert load_index(target) is not None

    payload = target.read_text(encoding="utf-8").replace('"version": 2', '"version": 1')
    target.write_text(payload, encoding="utf-8")
    assert load_index(target) is None


def test_navigator_stats_and_search(project):
    navigator, _cached = build_navigator(project, use_cache=False)

    assert navigator.stats()["symbols"] >= 3
    assert [symbol.name for symbol in navigator.search("format")][:1] == ["format_response"]


# ---------------------------------------------------------------------------
# gitstatus
# ---------------------------------------------------------------------------


def test_compute_thread_limit_is_always_positive():
    assert compute_thread_limit(1) >= 1
    assert compute_thread_limit(64) == 8  # hard cap
    assert compute_thread_limit(8, soft_nproc=10, threads_used=9) == 1


def git_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for args in (
        ("init", "-q"),
        ("config", "user.email", "t@example.com"),
        ("config", "user.name", "t"),
    ):
        subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)
    (root / "a.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=root, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=root, check=True, capture_output=True)
    return root


def test_status_reports_branch_and_changes(tmp_path):
    repo = git_repo(tmp_path / "repo")
    (repo / "a.py").write_text("x = 2\n", encoding="utf-8")
    (repo / "b.py").write_text("new = 1\n", encoding="utf-8")

    report = status(repo)

    assert report.ok
    assert report.branch in {"main", "master"}
    entries = report.by_path()
    assert entries["a.py"].unstaged
    assert entries["b.py"].untracked
    assert "a.py" in changed_paths(repo)
    assert "b.py" in changed_paths(repo)


def test_status_of_a_non_repo_degrades(tmp_path):
    report = status(tmp_path)
    assert report.ok is False
    assert report.error
    assert is_git_repo(tmp_path) is False


def test_diff_stat_counts_lines(tmp_path):
    repo = git_repo(tmp_path / "repo")
    (repo / "a.py").write_text("x = 1\ny = 2\n", encoding="utf-8")

    stat = diff_stat(repo)

    assert stat["files"] == 1
    assert stat["insertions"] >= 1


# ---------------------------------------------------------------------------
# worktree
# ---------------------------------------------------------------------------


def test_worktree_create_list_remove(tmp_path):
    repo = git_repo(tmp_path / "repo")
    manager = WorktreeManager(repo)

    report = manager.create("task-1")

    assert report.ok, report.error
    assert report.worktree is not None
    worktree_path = Path(report.worktree.path)
    assert worktree_path.is_dir()
    assert (worktree_path / "a.py").read_text(encoding="utf-8") == "x = 1\n"
    assert [Path(item.path) for item in manager.list()] == [worktree_path]

    assert manager.remove(report.worktree.path) is True
    assert not worktree_path.exists()
    assert manager.list() == []


def test_worktree_copies_dirty_files(tmp_path):
    repo = git_repo(tmp_path / "repo")
    (repo / "a.py").write_text("dirty = True\n", encoding="utf-8")

    report = WorktreeManager(repo).create("task-dirty", copy_dirty=True)

    assert report.ok, report.error
    assert report.copied == ["a.py"]
    assert (Path(report.worktree.path) / "a.py").read_text(encoding="utf-8") == "dirty = True\n"


def test_worktree_refuses_a_non_repo(tmp_path):
    report = WorktreeManager(tmp_path).create("x")
    assert report.ok is False
    assert "not a git repository" in report.error


# ---------------------------------------------------------------------------
# CallbackEditProvider (the conversation → engine bridge)
# ---------------------------------------------------------------------------


def _context(root: Path, **options) -> EngineContext:
    return EngineContext(
        task_id="task-cb",
        objective="update things",
        project=ProjectInfo(path=str(root), name="proj"),
        options=options,
    )


@pytest.mark.anyio
async def test_callback_provider_returns_authored_edits(project):
    provider = CallbackEditProvider()
    context = _context(
        project,
        edits=[
            {"path": "src/demo/api.py", "content": "x = 1\n", "rationale": "simplify"},
            {"path": "README.md", "delete": True},
        ],
    )

    edits = await provider.propose(context, analysis=None, plan=None)  # type: ignore[arg-type]

    assert [edit.path for edit in edits] == ["src/demo/api.py", "README.md"]
    assert edits[0].content == "x = 1\n"
    assert edits[1].delete is True


@pytest.mark.anyio
async def test_callback_provider_rejects_malformed_edits(project):
    from engines.CodingEngine import EditNotAvailable

    provider = CallbackEditProvider()

    with pytest.raises(EditNotAvailable):
        await provider.propose(_context(project, edits=[]), analysis=None, plan=None)  # type: ignore[arg-type]
    with pytest.raises(EditNotAvailable):
        await provider.propose(
            _context(project, edits=[{"path": "x.py"}]), analysis=None, plan=None  # type: ignore[arg-type]
        )
    with pytest.raises(EditNotAvailable):
        await provider.propose(
            _context(project, edits=[{"content": "x"}]), analysis=None, plan=None  # type: ignore[arg-type]
        )


def test_editor_applies_callback_edits_end_to_end(project):
    editor = Editor(project)
    from engines.CodingEngine import FileEdit

    diff = editor.apply([FileEdit(path="src/demo/api.py", content="x = 2\n")])

    assert diff.files == ["src/demo/api.py"]
    assert (project / "src/demo/api.py").read_text(encoding="utf-8") == "x = 2\n"
