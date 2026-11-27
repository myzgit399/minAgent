"""End-to-end tests for the native coding tools (Phase 1 + Phase 3).

Every assertion goes through ``registry.dispatch`` — the same boundary the agent
uses — against real temp projects. No gateway, no engine process, no network:
the engine libraries are imported in-process.
"""

from __future__ import annotations

import importlib
import json
import subprocess

import pytest

from tools.registry import registry

_TOOL_MODULES = (
    "tools.tool_symbols",
    "tools.tool_fuzzy_files",
    "tools.tool_git_status",
    "tools.tool_run_checks",
)


@pytest.fixture(autouse=True)
def _native_tool_home(monkeypatch, tmp_path_factory):
    """Keep navigator caches and analysis scratch out of the real profile home."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path_factory.mktemp("native-home")))
    yield


@pytest.fixture(autouse=True)
def _load_native_tools():
    """Importing a tool module is what registers it in the global registry."""
    for name in _TOOL_MODULES:
        importlib.import_module(name)
    yield


def _call(name: str, **args) -> dict:
    raw = registry.dispatch(name, args)
    assert isinstance(raw, str), f"{name} returned {type(raw).__name__}: {raw!r}"
    return json.loads(raw)


@pytest.fixture
def py_project(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "calc.py").write_text(
        "def compute_total(a, b):\n"
        "    return a + b\n"
        "\n"
        "\n"
        "class Ledger:\n"
        "    def add(self, value):\n"
        "        return compute_total(value, 1)\n",
        encoding="utf-8",
    )
    return tmp_path


def _manifest_project(tmp_path) -> None:
    (tmp_path / "requirements.txt").write_text("pytest\n", encoding="utf-8")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_smoke.py").write_text(
        "def test_ok():\n    assert True\n", encoding="utf-8"
    )


# --- symbol tools ---------------------------------------------------------


def test_symbol_search_finds_defined_symbol(py_project):
    payload = _call(
        "symbol_search", project_path=str(py_project), query="compute_total"
    )

    assert payload["success"] is True
    assert "compute_total" in [item["name"] for item in payload["symbols"]]


def test_goto_definition_resolves_symbol(py_project):
    payload = _call(
        "goto_definition", project_path=str(py_project), symbol="compute_total"
    )

    assert payload["success"] is True
    assert payload["locations"]
    assert payload["locations"][0]["path"] == "src/calc.py"


def test_find_references_and_outline(py_project):
    refs = _call(
        "find_references", project_path=str(py_project), symbol="compute_total"
    )
    assert refs["success"] is True
    assert any(item["path"] == "src/calc.py" for item in refs["locations"])

    outline = _call("outline", project_path=str(py_project), path="src/calc.py")
    assert outline["success"] is True
    assert any(item["name"] == "Ledger" for item in outline["symbols"])


# --- fuzzy files ----------------------------------------------------------


def test_fuzzy_files_ranks_intended_path_first(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "http_api_handler.py").write_text(
        "def handle():\n    pass\n", encoding="utf-8"
    )
    (src / "unrelated.py").write_text("x = 1\n", encoding="utf-8")

    payload = _call(
        "fuzzy_files", project_path=str(tmp_path), query="apihandlr"
    )

    assert payload["success"] is True
    assert payload["files"][0]["path"] == "src/http_api_handler.py"
    assert payload["files"][0]["positions"]


def test_fuzzy_files_requires_query(tmp_path):
    payload = _call("fuzzy_files", project_path=str(tmp_path))

    # The registry refuses a missing required argument before the handler runs;
    # either boundary must refuse with a JSON error, never crash or invent files.
    assert "error" in payload
    assert "query" in payload["error"]
    assert payload.get("success") is not True


# --- git status -----------------------------------------------------------


def test_git_status_reports_a_real_repo(tmp_path):
    subprocess.run(
        ["git", "init", "-q"], cwd=tmp_path, check=True, capture_output=True
    )
    (tmp_path / "app.py").write_text("x = 1\n", encoding="utf-8")

    payload = _call("git_status", project_path=str(tmp_path))

    assert payload["success"] is True
    assert payload["ok"] is True
    assert any(entry["path"] == "app.py" for entry in payload["entries"])


# --- run checks -----------------------------------------------------------


def test_run_checks_plans_argv_commands_without_shell(tmp_path):
    _manifest_project(tmp_path)

    payload = _call("run_checks", project_path=str(tmp_path), plan_only=True)

    assert payload["success"] is True
    assert payload["shell"] is False
    assert payload["commands"]
    test_cmd = next(cmd for cmd in payload["commands"] if cmd["name"] == "test")
    assert isinstance(test_cmd["argv"], list)
    assert "pytest" in test_cmd["argv"]
    assert test_cmd["shell"] is False


def test_run_checks_executes_a_passing_check(tmp_path):
    _manifest_project(tmp_path)

    payload = _call(
        "run_checks",
        project_path=str(tmp_path),
        only=["test"],
        timeout_seconds=60,
    )

    assert payload["success"] is True
    assert payload["failed"] == 0
    assert payload["passed"] >= 1


# --- errors never crash the agent ----------------------------------------


def test_native_tools_return_json_error_for_a_missing_project(tmp_path):
    missing = tmp_path / "does-not-exist"
    for name in ("symbol_search", "fuzzy_files", "git_status", "run_checks"):
        args = {"project_path": str(missing)}
        if name == "fuzzy_files":
            args["query"] = "anything"
        if name == "symbol_search":
            args["query"] = "anything"
        payload = _call(name, **args)

        assert "error" in payload
        assert payload.get("success") is not True
