"""LSP wiring tests for the native goto_definition / find_references tools.

No real language server is spawned: a fake ``agent.lsp`` service exposes a
client whose ``_send_request`` either answers with protocol ``Location``
objects or raises (timeout / transport failure).  The assertions go through
the tool handlers themselves, so they cover the whole wiring — including
``minagent_requestor``, ``LspNavigator``, ``SyncBridge`` and the graph
navigator's ``source`` flag.
"""

from __future__ import annotations

import asyncio
import importlib
import json

import pytest

import tools.tool_symbols as ts


@pytest.fixture(autouse=True)
def _native_tool_home(monkeypatch, tmp_path_factory):
    """Isolate navigator caches from the real profile home."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path_factory.mktemp("symbol-lsp-home")))
    yield


@pytest.fixture
def project(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "calc.py").write_text(
        "def compute_total(a, b):\n"
        "    return a + b\n"
        "\n"
        "def caller():\n"
        "    return compute_total(1, 2)\n",
        encoding="utf-8",
    )
    return tmp_path


class _FakeClient:
    """Just enough of ``agent.lsp.client.LSPClient`` for the adapter."""

    def __init__(self, root, *, response=None, error=None):
        self.workspace_root = str(root)
        self.is_running = True
        self._response = response
        self._error = error
        self.calls: list[tuple[str, dict]] = []

    async def _send_request(self, method, params):
        self.calls.append((method, params))
        if self._error is not None:
            raise self._error
        return self._response


class _FakeService:
    def __init__(self, clients):
        self._clients = clients

    def is_active(self) -> bool:
        return True


def _location(path, line):
    return {
        "uri": path.as_uri(),
        "range": {
            "start": {"line": line, "character": 0},
            "end": {"line": line, "character": 8},
        },
    }


def _install_service(monkeypatch, fake_service):
    """Point ``agent.lsp.get_service`` (what minagent_requestor calls) at a fake."""
    import agent.lsp

    monkeypatch.setattr(agent.lsp, "get_service", lambda: fake_service)


def _goto(project, **extra):
    raw = ts.goto_definition_tool({"project_path": str(project), "symbol": "compute_total", **extra})
    return json.loads(raw)


def _refs(project, **extra):
    raw = ts.find_references_tool({"project_path": str(project), "symbol": "compute_total", **extra})
    return json.loads(raw)


def test_lsp_hit_marks_source_lsp(project, monkeypatch):
    """A live client answers definition/references → source='lsp', locations populated."""
    resolved = project / "src" / "resolved.py"
    definition = _location(resolved, 7)
    client = _FakeClient(project, response=definition)
    _install_service(monkeypatch, _FakeService({("pyright", str(project)): client}))

    goto = _goto(project)
    assert goto["success"] is True
    assert goto["source"] == "lsp"
    assert goto["lsp"], "the LSP definition must be surfaced in the payload"
    assert goto["lsp"][0]["path"] == "src/resolved.py"
    assert goto["lsp"][0]["line"] == 8  # protocol 0-based + 1
    assert goto["locations"], "static locations stay as the anchor"
    assert any(method == "textDocument/definition" for method, _ in client.calls)

    refs_client = _FakeClient(project, response=[definition, _location(project / "src" / "calc.py", 4)])
    _install_service(monkeypatch, _FakeService({("pyright", str(project)): refs_client}))
    refs = _refs(project)
    assert refs["success"] is True
    assert refs["source"] == "lsp"
    assert len(refs["lsp"]) == 2
    assert any(method == "textDocument/references" for method, _ in refs_client.calls)
    params = next(p for m, p in refs_client.calls if m == "textDocument/references")
    assert params["context"] == {"includeDeclaration": True}


def test_lsp_timeout_falls_back_to_static(project, monkeypatch):
    """A transport timeout degrades to the static index, never an error."""
    client = _FakeClient(project, error=asyncio.TimeoutError())
    _install_service(monkeypatch, _FakeService({("pyright", str(project)): client}))

    goto = _goto(project)
    assert goto["success"] is True
    assert goto["source"] == "static"
    assert goto["lsp"] == []
    assert any(loc["path"] == "src/calc.py" for loc in goto["locations"])

    refs_client = _FakeClient(project, error=asyncio.TimeoutError())
    _install_service(monkeypatch, _FakeService({("pyright", str(project)): refs_client}))
    refs = _refs(project)
    assert refs["success"] is True
    assert refs["source"] == "static"
    assert refs["lsp"] == []
    assert any(loc["path"] == "src/calc.py" for loc in refs["locations"])


def test_lsp_absent_is_unchanged(project, monkeypatch):
    """No service / no matching client → exactly the pre-wiring behaviour."""
    _install_service(monkeypatch, None)
    goto = _goto(project)
    assert goto["success"] is True
    assert goto["source"] == "static"
    assert goto["locations"][0]["path"] == "src/calc.py"

    refs = _refs(project)
    assert refs["success"] is True
    assert refs["source"] == "static"
    assert any(loc["path"] == "src/calc.py" for loc in refs["locations"])

    # A service with clients for other workspaces is equally "unavailable".
    other = project.parent / "other-workspace"
    other.mkdir(exist_ok=True)
    _install_service(monkeypatch, _FakeService({("pyright", str(other)): _FakeClient(other, response=[])}))
    goto2 = _goto(project)
    assert goto2["success"] is True
    assert goto2["source"] == "static"


def test_explicit_lsp_false_forces_static(project, monkeypatch):
    """The opt-out switch bypasses a perfectly healthy LSP client."""
    client = _FakeClient(project, response=_location(project / "src" / "resolved.py", 7))
    _install_service(monkeypatch, _FakeService({("pyright", str(project)): client}))

    goto = _goto(project, lsp=False)
    assert goto["success"] is True
    assert goto["source"] == "static"
    assert client.calls == []

    refs_client = _FakeClient(project, response=[_location(project / "src" / "calc.py", 4)])
    _install_service(monkeypatch, _FakeService({("pyright", str(project)): refs_client}))
    refs = _refs(project, lsp=False)
    assert refs["success"] is True
    assert refs["source"] == "static"
    assert refs_client.calls == []


def test_schema_exposes_opt_out_without_breaking_required(project):
    """Backward compatibility: existing required fields and result keys stand."""
    importlib.import_module("tools.tool_symbols")
    from tools.registry import registry

    for name in ("goto_definition", "find_references"):
        entry = registry.get_entry(name)
        params = entry.schema["parameters"]
        assert params["required"] == ["project_path", "symbol"]
        assert params["properties"]["lsp"]["type"] == "boolean"
