"""The engine tool never takes a turn down: it reports, and tells the model to fall back."""

from __future__ import annotations

import asyncio
import json

import pytest

from tools import code_engine_tool


@pytest.fixture(autouse=True)
def _isolated_home(monkeypatch, tmp_path_factory):
    """Importing ``engines.CodingEngine`` resolves the profile home; keep it temp."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path_factory.mktemp("home")))
    yield


class _RaisingClient:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc

    async def run_task(self, **_kwargs):
        raise self.exc

    async def aclose(self) -> None:
        return None


def _run(monkeypatch, tmp_path, exc: Exception) -> dict:
    import engines.client as client_module

    monkeypatch.setattr(client_module, "EngineClient", lambda: _RaisingClient(exc))
    raw = asyncio.run(
        code_engine_tool._run_code_engine(
            {"objective": "refactor the planner", "project_path": str(tmp_path)}
        )
    )
    return json.loads(raw)


def test_engine_error_payload_carries_the_fallback_hint(monkeypatch, tmp_path):
    from engines.client import EngineClientError

    payload = _run(monkeypatch, tmp_path, EngineClientError("down"))

    assert payload["success"] is False
    assert payload["fallback"] == code_engine_tool._FALLBACK_HINT
    assert "patch" in payload["fallback"]


def test_engine_crash_payload_carries_the_fallback_hint(monkeypatch, tmp_path):
    payload = _run(monkeypatch, tmp_path, RuntimeError("boom"))

    assert payload["success"] is False
    assert payload["fallback"] == code_engine_tool._FALLBACK_HINT


# ---------------------------------------------------------------------------
# fuzzy_files: the path search the engine ported but never exposed
# ---------------------------------------------------------------------------


def _query(tmp_path, **args) -> dict:
    return json.loads(
        code_engine_tool._run_code_engine_query({"project_path": str(tmp_path), **args})
    )


def test_fuzzy_files_ranks_the_intended_path_first(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "http_api_handler.py").write_text("def handle():\n    pass\n", encoding="utf-8")
    (tmp_path / "src" / "unrelated.py").write_text("x = 1\n", encoding="utf-8")

    payload = _query(tmp_path, action="fuzzy_files", query="apihandlr", limit=5)

    assert payload["success"] is True
    assert payload["files"][0]["path"] == "src/http_api_handler.py"
    assert payload["files"][0]["positions"]  # highlight offsets for the UI


def test_fuzzy_files_requires_a_query(tmp_path):
    payload = _query(tmp_path, action="fuzzy_files")

    assert payload["success"] is False
    assert "query is required" in payload["error"]


def test_unknown_action_advertises_fuzzy_files(tmp_path):
    payload = _query(tmp_path, action="nonsense")

    assert payload["success"] is False
    assert "fuzzy_files" in payload["allowed"]


def test_writing_permission_without_edits_explains_the_two_step_shape(monkeypatch, tmp_path):
    """The engine plans and verifies; the model writes the fragments. Asking to write with
    no `edits` used to dead-end on the engine's own 'options.edits is empty', which never
    told the model what to do next."""
    import engines.client as client_module

    def _must_not_run():
        raise AssertionError("the engine must not be spawned without edits")

    monkeypatch.setattr(client_module, "EngineClient", _must_not_run)

    raw = asyncio.run(
        code_engine_tool._run_code_engine(
            {
                "objective": "fix add()",
                "project_path": str(tmp_path),
                "permissions": "build_and_test",
            }
        )
    )
    payload = json.loads(raw)

    assert payload["success"] is False
    assert payload["error"] == "edits required"
    assert "old_string" in payload["detail"]
    assert payload["fallback"] == code_engine_tool._FALLBACK_HINT


def test_plan_permission_needs_no_edits(monkeypatch, tmp_path):
    """`plan` analyses only — the guard must not fire for it."""
    import engines.client as client_module

    class _Report:
        async def run_task(self, **_kwargs):
            return {"state": "COMPLETED", "task_id": "t1", "result": {"plan": "p"}, "artifacts": []}

        async def aclose(self) -> None:
            return None

    monkeypatch.setattr(client_module, "EngineClient", _Report)

    raw = asyncio.run(
        code_engine_tool._run_code_engine(
            {"objective": "plan the refactor", "project_path": str(tmp_path), "permissions": "plan"}
        )
    )
    payload = json.loads(raw)

    assert payload["success"] is True
    assert payload["plan"] == "p"
