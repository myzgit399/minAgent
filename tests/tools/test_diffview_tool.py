"""Tests for tools.tool_diffview.structured_diff — the native structured-review tool.

Runs against real temporary git repos (no mocked git) so the line numbers and
agent/external attribution are proven against actual git output. Also checks
consistency with ``tools.working_diff.collect_working_diff`` (the shared source)
and that the tool is registered read-only in ``coding_native``.
"""

from __future__ import annotations

import importlib
import json
import os
import shutil
import subprocess

import pytest

from tools.registry import registry

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None, reason="git required for structured-diff tests"
)


@pytest.fixture(autouse=True)
def _load_tool():
    importlib.import_module("tools.tool_diffview")
    yield


def _git(repo, *args):
    subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True,
        env={
            "HOME": str(repo), "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
            "PATH": os.environ["PATH"],
        },
    )


@pytest.fixture()
def repo(tmp_path):
    d = tmp_path / "repo"
    d.mkdir()
    _git(d, "init", "-q")
    _git(d, "config", "core.autocrlf", "false")
    (d / "tracked.py").write_text("a\nb\nc\n", encoding="utf-8")
    (d / "user_work.py").write_text("keep\n", encoding="utf-8")
    _git(d, "add", "-A")
    _git(d, "commit", "-q", "-m", "init")
    return d


def _call(**args) -> dict:
    raw = registry.dispatch("structured_diff", args)
    assert isinstance(raw, str)
    return json.loads(raw)


# --- registration ---------------------------------------------------------


def test_registered_readonly_coding_native():
    entry = registry.get_entry("structured_diff")
    assert entry is not None
    assert entry.toolset == "coding_native"
    assert len(entry.schema["description"].split(".")[0]) <= 80
    assert "project_path" in entry.schema["parameters"]["properties"]


# --- hunk structure -------------------------------------------------------


def test_hunks_have_line_numbers_and_tags(repo):
    (repo / "tracked.py").write_text("a\nB\nc\nd\n", encoding="utf-8")
    out = _call(project_path=str(repo), mode="all")
    assert out["success"] is True
    h = next(x for x in out["hunks"] if x["path"] == "tracked.py")
    assert h["old_start"] == 1 and h["new_start"] == 1
    assert h["additions"] == 2 and h["deletions"] == 1
    tags = [(line["tag"], line["old_line"], line["new_line"]) for line in h["lines"]]
    assert ("equal", 1, 1) in tags
    assert ("delete", 2, 0) in tags
    assert ("insert", 0, 2) in tags  # B landed on new line 2
    assert ("insert", 0, 4) in tags  # d landed on new line 4
    assert "@@ -1,3 +1,4 @@" in h["gutter"]
    assert " 2 -b" in h["gutter"] or "-b" in h["gutter"]


def test_summary_counts(repo):
    (repo / "tracked.py").write_text("a\nB\nc\nd\n", encoding="utf-8")
    out = _call(project_path=str(repo), mode="all")
    assert out["summary"]["hunks"] == 1
    assert out["summary"]["additions"] == 2
    assert out["summary"]["deletions"] == 1
    assert out["summary"]["files"] == 1
    assert out["attribution"]["external"] == 1


def test_staged_and_untracked_paths(repo):
    (repo / "tracked.py").write_text("a\nB\nc\n", encoding="utf-8")
    _git(repo, "add", "tracked.py")
    (repo / "brand_new.py").write_text("print('new')\n", encoding="utf-8")
    out = _call(project_path=str(repo), mode="all")
    assert out["success"] is True
    h = next(x for x in out["hunks"] if x["path"] == "tracked.py")
    assert h["staged"] is True
    new = next(x for x in out["hunks"] if x["path"] == "brand_new.py")
    assert new["lines"][0]["tag"] == "insert"
    assert new["additions"] == 1


# --- attribution ----------------------------------------------------------


def test_agent_vs_external_attribution(repo):
    (repo / "tracked.py").write_text("a\nB\nc\n", encoding="utf-8")
    (repo / "user_work.py").write_text("changed by user\n", encoding="utf-8")
    out = _call(project_path=str(repo), mode="all", agent_edited_paths=["tracked.py"])
    assert out["success"] is True
    by_path = {h["path"]: h["attribution"] for h in out["hunks"]}
    assert by_path["tracked.py"] == "agent"
    assert by_path["user_work.py"] == "external"
    assert out["attribution"] == {"agent": 1, "external": 1}


def test_agent_absolute_path_matches(repo):
    (repo / "tracked.py").write_text("a\nB\nc\n", encoding="utf-8")
    out = _call(project_path=str(repo), agent_edited_paths=[str(repo / "tracked.py")])
    assert next(h for h in out["hunks"] if h["path"] == "tracked.py")["attribution"] == "agent"


def test_attribution_from_session_edit_record(repo):
    """A task_id with a file_state note_write is recognised as an agent edit."""
    from tools import file_state

    (repo / "tracked.py").write_text("a\nB\nc\n", encoding="utf-8")
    task_id = "test-structured-diff-task"
    file_state.note_write(task_id, str(repo / "tracked.py"))
    try:
        out = _call(project_path=str(repo), task_id=task_id)
        h = next(x for x in out["hunks"] if x["path"] == "tracked.py")
        assert h["attribution"] == "agent"
    finally:
        file_state.get_registry().forget_task(task_id)


def test_no_edit_record_defaults_to_external(repo):
    (repo / "tracked.py").write_text("a\nB\nc\n", encoding="utf-8")
    out = _call(project_path=str(repo))
    assert all(h["attribution"] == "external" for h in out["hunks"])


# --- consistency with working_diff ---------------------------------------


def test_consistent_with_working_diff(repo):
    from tools.working_diff import collect_working_diff

    (repo / "tracked.py").write_text("a\nB\nc\n", encoding="utf-8")
    (repo / "user_work.py").write_text("changed by user\n", encoding="utf-8")
    raw = collect_working_diff(str(repo), mode="all")
    out = _call(project_path=str(repo), mode="all")

    assert out["success"] is raw["success"]
    assert out["stat"] == raw["stat"]
    assert set(out["untracked"]) == set(raw["untracked"])
    # Every changed path in the raw diff appears in the structured result.
    raw_paths = set()
    for line in raw["diff"].splitlines():
        if line.startswith("+++ b/") and line[6:] != "/dev/null":
            raw_paths.add(line[6:])
    assert raw_paths <= {h["path"] for h in out["hunks"]}
    # Counts reconcile with the +/- lines of the raw diff (excluding headers).
    raw_adds = sum(1 for l in raw["diff"].splitlines() if l.startswith("+") and not l.startswith("+++"))
    raw_dels = sum(1 for l in raw["diff"].splitlines() if l.startswith("-") and not l.startswith("---"))
    assert out["summary"]["additions"] == raw_adds
    assert out["summary"]["deletions"] == raw_dels


def test_clean_repo_is_empty(repo):
    out = _call(project_path=str(repo))
    assert out["success"] is True
    assert out["empty"] is True
    assert out["hunks"] == []
    assert out["summary"]["hunks"] == 0


# --- guards ---------------------------------------------------------------


def test_bad_mode_and_bad_path(repo):
    bad = _call(project_path=str(repo), mode="bogus")
    assert bad["success"] is False
    missing = _call(project_path=str(repo / "does-not-exist"))
    assert missing["success"] is False


def test_no_shell_true_in_source():
    src = importlib.import_module("tools.tool_diffview").__file__
    text = open(src, encoding="utf-8").read()
    assert "shell=True" not in text
    assert "os.system(" not in text
