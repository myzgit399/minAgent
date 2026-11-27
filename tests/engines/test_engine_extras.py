"""Worktree GC/locking, diff renderers, and transcript compaction."""

from __future__ import annotations

import subprocess
import time

import pytest

from engines.CodingEngine.compaction import Turn, compact, render_files, render_segment
from engines.CodingEngine.diffview import (
    Attribution,
    ChangeTag,
    DiffHunk,
    DiffLine,
    attribute,
    build_hunks,
    render_gutter,
    render_side_by_side,
)
from engines.CodingEngine.worktree import WorktreeManager


def _git_repo(root):
    root.mkdir(parents=True, exist_ok=True)
    for cmd in (
        ["git", "init", "-q"],
        ["git", "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "--allow-empty", "-m", "init"],
    ):
        subprocess.run(cmd, cwd=root, capture_output=True)
    return root


# ---------------------------------------------------------------------------
# worktree: lock, usage, gc
# ---------------------------------------------------------------------------


def test_lock_serialises_mutation(tmp_path):
    repo = _git_repo(tmp_path / "repo")
    manager = WorktreeManager(repo)

    with manager.locked():
        assert manager.lock_path.exists()
    # Releasing must leave the lock acquirable again.
    with manager.locked(timeout=1.0):
        pass


def test_usage_reports_bytes_and_files(tmp_path):
    repo = _git_repo(tmp_path / "repo")
    manager = WorktreeManager(repo)
    manager.create("task-a")

    usage = manager.usage("task-a")

    assert usage["exists"] is True
    assert usage["files"] >= 1
    assert usage["bytes"] > 0


def test_usage_of_a_missing_worktree_is_zero(tmp_path):
    manager = WorktreeManager(_git_repo(tmp_path / "repo"))

    assert manager.usage("nope") == {"path": str(manager.worktree_path("nope")), "files": 0, "bytes": 0, "exists": False}


def test_gc_dry_run_reports_without_deleting(tmp_path):
    repo = _git_repo(tmp_path / "repo")
    manager = WorktreeManager(repo)
    manager.create("task-a")
    target = manager.worktree_path("task-a")

    report = manager.gc(max_age_seconds=0, dry_run=True)

    assert report["removed"] == ["task-a"]
    assert report["dry_run"] is True
    assert target.exists()


def test_gc_removes_old_worktrees(tmp_path):
    repo = _git_repo(tmp_path / "repo")
    manager = WorktreeManager(repo)
    manager.create("task-a")
    target = manager.worktree_path("task-a")

    report = manager.gc(max_age_seconds=0)

    assert "task-a" in report["removed"]
    assert not target.exists()


def test_gc_keeps_fresh_worktrees(tmp_path):
    repo = _git_repo(tmp_path / "repo")
    manager = WorktreeManager(repo)
    manager.create("task-a")

    report = manager.gc(max_age_seconds=3600)

    assert report["removed"] == []
    assert report["kept"] == ["task-a"]
    assert manager.worktree_path("task-a").exists()


def test_gc_on_a_repo_without_worktrees_is_a_noop(tmp_path):
    manager = WorktreeManager(_git_repo(tmp_path / "repo"))

    assert manager.gc()["removed"] == []


# ---------------------------------------------------------------------------
# diff renderers
# ---------------------------------------------------------------------------


@pytest.fixture
def hunks():
    return build_hunks("def add(a, b):\n    return a - b\n", "def add(a, b):\n    return a + b\n")


def test_gutter_numbers_both_sides(hunks):
    rendered = render_gutter(hunks)

    assert "@@ -1,2 +1,2 @@" in rendered
    assert "1 1  def add(a, b):" in rendered
    assert "2   -    return a - b" in rendered
    assert "  2 +    return a + b" in rendered


def test_side_by_side_pairs_delete_with_insert(hunks):
    lines = render_side_by_side(hunks).splitlines()

    assert "|" in lines[1]
    assert "-    return a - b" in lines[2]
    assert "+    return a + b" in lines[2]


def test_renderers_are_empty_for_no_hunks():
    assert render_gutter([]) == ""
    assert render_side_by_side([]) == ""


def test_attribution_marks_engine_edits():
    hunk = DiffHunk(old_start=1, old_count=1, new_start=1, new_count=1, lines=[])
    hunk.path = "src/calc.py"  # type: ignore[attr-defined]

    assert attribute([hunk], edited_paths=["src/calc.py"])[0].attribution is Attribution.AGENT


def test_attribution_marks_foreign_changes_external():
    hunk = DiffHunk(old_start=1, old_count=1, new_start=1, new_count=1, lines=[])
    hunk.path = "src/other.py"  # type: ignore[attr-defined]

    assert attribute([hunk], edited_paths=["src/calc.py"])[0].attribution is Attribution.EXTERNAL


def test_attribution_handles_backslash_paths():
    hunk = DiffHunk(old_start=1, old_count=1, new_start=1, new_count=1, lines=[])
    hunk.path = "src\\calc.py"  # type: ignore[attr-defined]

    assert attribute([hunk], edited_paths=["src/calc.py"])[0].attribution is Attribution.AGENT


def test_hunk_wire_includes_attribution(hunks):
    hunks[0].attribution = Attribution.AGENT

    assert hunks[0].wire()["attribution"] == "agent"


# ---------------------------------------------------------------------------
# compaction
# ---------------------------------------------------------------------------


def _turns(count):
    return [Turn(role="user" if i % 2 == 0 else "assistant", text=f"message {i}") for i in range(count)]


def test_render_segment_keeps_every_turn_when_it_fits():
    transcript = render_segment(_turns(3))

    assert "message 0" in transcript
    assert "message 2" in transcript
    assert "omitted" not in transcript


def test_render_segment_drops_the_oldest_turns_first():
    transcript = render_segment(_turns(40), total_chars=200)

    assert "message 39" in transcript
    assert "message 0" not in transcript
    assert "earlier turn" in transcript


def test_render_segment_clips_long_turn_text():
    transcript = render_segment([Turn(role="user", text="x" * 5000)], turn_chars=100)

    assert "…" in transcript
    assert len(transcript) < 500


def test_render_segment_lists_tool_calls_and_files():
    transcript = render_segment(
        [Turn(role="assistant", tool_calls=[{"name": "patch", "arguments": "src/a.py"}], files=["src/a.py"])]
    )

    assert "`patch`" in transcript
    assert "`src/a.py`" in transcript


def test_render_files_dedupes_in_order():
    rendered = render_files([Turn(role="a", files=["b.py", "a.py"]), Turn(role="b", files=["b.py"])])

    assert rendered.splitlines() == ["- `b.py`", "- `a.py`"]


def test_render_files_empty():
    assert render_files([]) == ""


def test_compact_splits_old_from_recent():
    transcript, recent = compact(_turns(10), keep_last=3)

    assert len(recent) == 3
    assert recent[0].text == "message 7"
    assert "message 0" in transcript


def test_compact_with_no_older_turns_returns_an_empty_transcript():
    transcript, recent = compact(_turns(2), keep_last=5)

    assert recent and transcript.strip().startswith("##")
    assert "omitted" not in transcript


def test_change_tag_values_are_stable():
    assert {tag.value for tag in ChangeTag} == {"equal", "delete", "insert"}


def test_diff_line_wire_round_trip():
    line = DiffLine(text="x", tag=ChangeTag.INSERT, old_line=0, new_line=3)

    assert line.wire() == {"text": "x", "tag": "insert", "old_line": 0, "new_line": 3}
