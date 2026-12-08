"""Tests for tools.tool_project_search.project_search (scored relevance).

tool_fuzzy_files only uses project.index_files() + a subsequence fuzzy scorer;
it cannot rank "fix the broken add() implementation and prove the tests pass"
to the file that *defines* add() while penalising a mere tests/ path hit.
tools.coding_lib.project.analyse/search provide that scoring model; these tests
prove the tool exposes it via registry.dispatch against real temp projects.
"""

from __future__ import annotations

import importlib
import json

import pytest

from tools.registry import registry


@pytest.fixture(autouse=True)
def _load_tool():
    importlib.import_module("tools.tool_project_search")
    yield


def _call(**args) -> dict:
    raw = registry.dispatch("project_search", args)
    assert isinstance(raw, str)
    return json.loads(raw)


@pytest.fixture()
def py_project(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "tests").mkdir()
    (tmp_path / "pyproject.toml").write_text('[project]\nname="x"\ndependencies=[]\n', encoding="utf-8")
    (tmp_path / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (tmp_path / "tests" / "test_calc.py").write_text(
        "from src.calc import add\n\ndef test_add():\n    assert add(1, 2) == 3\n",
        encoding="utf-8",
    )
    (tmp_path / "AGENTS.md").write_text("project instructions\n", encoding="utf-8")
    return tmp_path


# --- registration ---------------------------------------------------------


def test_registered_readonly_coding_native():
    entry = registry.get_entry("project_search")
    assert entry is not None
    assert entry.toolset == "coding_native"
    props = entry.schema["parameters"]["properties"]
    assert set(props["action"]["enum"]) == {"analyse", "search"}
    assert {"project_path", "objective"} <= set(entry.schema["parameters"]["required"])


# --- analyse --------------------------------------------------------------


def test_analyse_returns_bounded_context_and_relevant_files(py_project):
    out = _call(
        project_path=str(py_project),
        objective="fix the broken add() implementation and prove the tests pass",
    )
    assert out["success"] is True
    assert out["action"] == "analyse"
    assert out["file_count"] == 4
    assert out["languages"].get("python") == 2
    assert "pyproject.toml" in out["manifests"]
    assert "AGENTS.md" in out["instructions"]
    assert out["test_dirs"] == ["tests"]
    # The objective names add() -> the file defining it ranks first, NOT the
    # tests/ file that merely mentions it (test penalty when only running tests).
    assert out["relevant_files"][0] == "src/calc.py"


def test_analyse_bad_path_is_reported(py_project):
    out = _call(project_path=str(py_project / "missing"), objective="anything")
    assert out["success"] is False
    assert "not a directory" in out["error"]


# --- search (the fuzzy-vs-scored distinction) -----------------------------


def test_search_scores_symbol_definition_over_test_path(py_project):
    out = _call(
        project_path=str(py_project),
        action="search",
        objective="fix the broken add() implementation and prove the tests pass",
    )
    assert out["success"] is True
    assert out["action"] == "search"
    assert "add" in out["symbols"]  # extracted from call syntax in the objective
    assert out["edits_tests"] is False
    assert out["files"] and out["files"][0] == "src/calc.py"
    # Scoring model is disclosed so the model can interpret the ranking.
    assert out["scoring"]["symbol_definition"] == 4
    assert out["scoring"]["basename"] == 3
    assert out["scoring"]["test_file_penalty_when_only_running_tests"] == 6


def test_search_editing_tests_lifts_test_file(py_project):
    objective = "add a test for add()"
    out = _call(project_path=str(py_project), action="search", objective=objective)
    assert out["edits_tests"] is True
    assert "tests/test_calc.py" in out["files"]


def test_search_respects_limit_and_keyword_override(py_project):
    out = _call(
        project_path=str(py_project),
        action="search",
        objective="unrelated",
        keywords=["calc"],
        symbols=[],
        limit=1,
    )
    assert out["keywords"] == ["calc"]
    assert len(out["files"]) <= 1


# --- validation -----------------------------------------------------------


def test_missing_objective_and_bad_action(py_project):
    # Both cases are refused: either at the dispatch schema boundary (error key,
    # handler never invoked) or inside the handler (success=false).
    missing = _call(project_path=str(py_project))
    assert missing.get("success") is False or "error" in missing
    bad = _call(project_path=str(py_project), objective="x", action="bogus")
    assert bad.get("success") is False or "error" in bad
