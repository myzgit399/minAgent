"""End-to-end tests for the native worktree_* tools.

All calls go through ``registry.dispatch`` — the same boundary the agent uses —
against real temporary git repos. No mocks of git: the safety verdicts (dirty
detection, path containment, GC) must come from actual filesystem state.
"""

from __future__ import annotations

import importlib
import json
import subprocess

import pytest

from tools.registry import registry


@pytest.fixture(autouse=True)
def _load_worktree_tools():
    importlib.import_module("tools.tool_worktree")
    yield


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """Create a committed git repo; redirect HOME away from the real profile."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes-home"))
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=root, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "a@b"], cwd=root, check=True, capture_output=True
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"], cwd=root, check=True, capture_output=True
    )
    (root / "README.md").write_text("seed\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=root, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-q", "-m", "seed"], cwd=root, check=True, capture_output=True
    )
    return root


def _call(tool_name: str, **args) -> dict:
    raw = registry.dispatch(tool_name, args)
    assert isinstance(raw, str), f"{tool_name} returned {type(raw).__name__}: {raw!r}"
    return json.loads(raw)


def _managed_root(repo):
    return repo.parent / f"{repo.name}.paf-worktrees"


# --- registration ---------------------------------------------------------


def test_all_five_tools_registered():
    for name in (
        "worktree_create",
        "worktree_list",
        "worktree_remove",
        "worktree_gc",
        "worktree_usage",
    ):
        entry = registry.get_entry(name)
        assert entry is not None, f"{name} not registered"
        assert entry.toolset == "coding_native"
        assert len(entry.schema["description"].split(".")[0]) <= 80


# --- create / list / usage ------------------------------------------------


def test_create_then_list_then_usage(repo):
    made = _call("worktree_create", project_path=str(repo), name="task-a")
    assert made["success"] is True, made
    path = made["worktree"]["path"]
    from pathlib import Path

    assert Path(path).is_dir()
    # Worktree must live OUTSIDE the repository.
    assert not Path(path).resolve().is_relative_to(repo.resolve())

    listed = _call("worktree_list", project_path=str(repo))
    assert listed["success"] is True
    assert any(item["path"] == path for item in listed["worktrees"])

    usage = _call("worktree_usage", project_path=str(repo), name="task-a")
    assert usage["success"] is True and usage["exists"] is True
    assert usage["files"] >= 1 and usage["bytes"] > 0

    total = _call("worktree_usage", project_path=str(repo))
    assert total["success"] is True and total["bytes"] >= usage["bytes"]


def test_create_duplicate_name_fails(repo):
    _call("worktree_create", project_path=str(repo), name="dup")
    duplicate = _call("worktree_create", project_path=str(repo), name="dup")
    assert duplicate["success"] is False
    assert "error" in duplicate


# --- remove ---------------------------------------------------------------


def test_remove_a_clean_worktree(repo):
    _call("worktree_create", project_path=str(repo), name="cleanup")
    target = _managed_root(repo) / "cleanup"
    assert target.is_dir()

    removed = _call("worktree_remove", project_path=str(repo), name="cleanup")
    assert removed["success"] is True and removed["removed"] is True
    assert not target.exists()


def test_remove_dirty_worktree_is_refused(repo):
    made = _call("worktree_create", project_path=str(repo), name="dirty")
    assert made["success"] is True
    target = _managed_root(repo) / "dirty"
    (target / "README.md").write_text("uncommitted work\n", encoding="utf-8")

    refused = _call("worktree_remove", project_path=str(repo), name="dirty")
    assert refused["success"] is False
    assert refused["removed"] is False
    assert refused["dirty"] is True
    assert "README.md" in refused["dirty_paths"]
    assert target.is_dir(), "dirty worktree must not be deleted"


# --- path containment / traversal rejection -------------------------------


def test_absolute_path_outside_managed_root_is_rejected(repo, tmp_path):
    _call("worktree_create", project_path=str(repo), name="inside")
    outsider = tmp_path / "outsider"
    outsider.mkdir()

    refused = _call(
        "worktree_remove", project_path=str(repo), name=str(outsider)
    )
    assert refused["success"] is False
    assert "outside" in refused["error"]
    assert outsider.is_dir()


def test_traversal_name_is_rejected(repo):
    for bad in ("../evil", "a/b", "..", "", "has space"):
        refused = _call("worktree_create", project_path=str(repo), name=bad)
        assert refused["success"] is False, bad
        assert "error" in refused


# --- gc -------------------------------------------------------------------


def test_gc_dry_run_reports_without_deleting(repo):
    _call("worktree_create", project_path=str(repo), name="aged")
    target = _managed_root(repo) / "aged"

    preview = _call(
        "worktree_gc", project_path=str(repo), max_age_seconds=0, dry_run=True
    )
    assert preview["success"] is True
    assert preview["dry_run"] is True
    assert "aged" in preview["removed"]
    assert target.is_dir()


def test_gc_keeps_dirty_worktrees(repo):
    _call("worktree_create", project_path=str(repo), name="dirty-aged")
    target = _managed_root(repo) / "dirty-aged"
    (target / "README.md").write_text("precious\n", encoding="utf-8")

    report = _call("worktree_gc", project_path=str(repo), max_age_seconds=0, dry_run=False)
    assert report["success"] is True
    assert "dirty-aged" not in report["removed"]
    assert "dirty-aged" in report["kept"]
    assert any(p["name"] == "dirty-aged" for p in report["protected"])
    assert target.is_dir()
    assert (target / "README.md").read_text(encoding="utf-8") == "precious\n"


def test_gc_removes_old_clean_worktrees(repo):
    _call("worktree_create", project_path=str(repo), name="old")
    target = _managed_root(repo) / "old"

    report = _call("worktree_gc", project_path=str(repo), max_age_seconds=0, dry_run=False)
    assert report["success"] is True
    assert "old" in report["removed"]
    assert not target.exists()
