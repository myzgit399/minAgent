"""Tests for the side-by-side render mode of tools.tool_diffview.structured_diff.

The desktop review panel (apps/desktop/src/app/right-sidebar/review/) renders a
single unified FileDiffPanel — there is no old|new split view in the frontend —
so the agent asks for one through the tool's read-only ``render`` mode, which
reuses the pure ``engines.CodingEngine.diffview.render_side_by_side``.
"""

from __future__ import annotations

import importlib
import json
import shutil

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
    import os
    import subprocess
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
    _git(d, "add", "-A")
    _git(d, "commit", "-q", "-m", "init")
    (d / "tracked.py").write_text("a\nB\nc\nd\n", encoding="utf-8")
    return d


def _call(**args) -> dict:
    raw = registry.dispatch("structured_diff", args)
    assert isinstance(raw, str)
    return json.loads(raw)


def test_render_mode_registered_in_schema():
    entry = registry.get_entry("structured_diff")
    assert entry is not None
    props = entry.schema["parameters"]["properties"]
    assert "render" in props
    assert set(props["render"]["enum"]) == {"gutter", "side_by_side", "none"}
    assert "render_width" in props


def test_side_by_side_top_level_and_per_hunk(repo):
    out = _call(project_path=str(repo), render="side_by_side")
    assert out["success"] is True
    assert out["render"] == "side_by_side"
    # Top-level split view pairs old/new columns with the '|' separator.
    assert "|" in out["side_by_side"]
    assert "-b" in out["side_by_side"] and "+B" in out["side_by_side"]
    assert "+d" in out["side_by_side"]
    # Each hunk also carries the split view, matching the pure library helper.
    from engines.CodingEngine.diffview import build_hunks, render_side_by_side
    h = next(x for x in out["hunks"] if x["path"] == "tracked.py")
    expected = render_side_by_side(build_hunks("a\nb\nc\n", "a\nB\nc\nd\n"))
    assert h["side_by_side"] == expected
    # Gutter stays available for backwards compatibility.
    assert "@@ -1,3 +1,4 @@" in h["gutter"]


def test_default_and_none_render_modes(repo):
    default = _call(project_path=str(repo))
    assert default["render"] == "gutter"
    assert default["side_by_side"] == ""  # not requested at top level
    assert all("side_by_side" in h for h in default["hunks"])  # still per hunk

    none = _call(project_path=str(repo), render="none")
    assert none["success"] is True
    assert none["render"] == "none"
    assert none["side_by_side"] == ""


def test_render_width_is_bounded(repo):
    out = _call(project_path=str(repo), render="side_by_side", render_width=10000)
    assert out["success"] is True
    h = next(x for x in out["hunks"] if x["path"] == "tracked.py")
    # width clamped to 400 -> half = 198 chars per column; no line exceeds that.
    for line in h["side_by_side"].splitlines():
        if line.startswith("@@"):
            continue
        assert len(line) <= 400


def test_bad_render_mode_is_rejected(repo):
    bad = _call(project_path=str(repo), render="bogus")
    assert bad["success"] is False
    assert "render" in bad["error"]


def test_read_only_no_shell_in_source():
    src = importlib.import_module("tools.tool_diffview").__file__
    text = open(src, encoding="utf-8").read()
    assert "shell=True" not in text
    assert "os.system(" not in text
