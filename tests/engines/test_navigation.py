"""Navigation: incremental indexing (fsnotify stand-in) and LSP resolution."""

from __future__ import annotations

import time

import pytest

from engines.CodingEngine.graph import IndexBuilder, Navigator, build_navigator
from engines.CodingEngine.lsp_nav import Location, LspNavigator, SyncBridge, _locations, _uri_to_path


@pytest.fixture
def project(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8")
    (tmp_path / "src" / "use.py").write_text("from calc import add\n\nprint(add(1, 2))\n", encoding="utf-8")
    return tmp_path


# ---------------------------------------------------------------------------
# incremental index
# ---------------------------------------------------------------------------


def test_fingerprint_covers_every_indexed_file(project):
    index = IndexBuilder().build(project)

    assert set(index.fingerprint) == {"src/calc.py", "src/use.py"}
    assert index.built_at > 0


def test_rebuild_without_changes_reuses_every_symbol(project):
    first = IndexBuilder().build(project)
    second = IndexBuilder().build(project, previous=first)

    assert first.fingerprint == second.fingerprint
    assert [s.wire() for s in first.symbols] == [s.wire() for s in second.symbols]


def test_changing_one_file_reindexes_only_that_file(project):
    first = IndexBuilder().build(project)
    time.sleep(0.01)
    (project / "src" / "calc.py").write_text(
        "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n", encoding="utf-8"
    )

    second = IndexBuilder().build(project, previous=first)

    assert {s.name for s in second.symbols} == {"add", "sub"}
    assert second.fingerprint["src/calc.py"] != first.fingerprint["src/calc.py"]
    assert second.fingerprint["src/use.py"] == first.fingerprint["src/use.py"]


def test_deleted_file_disappears_from_the_index(project):
    first = IndexBuilder().build(project)
    (project / "src" / "use.py").unlink()

    second = IndexBuilder().build(project, previous=first)

    assert "src/use.py" not in second.fingerprint
    assert "src/use.py" not in second.parsed


def test_previous_index_for_another_root_is_ignored(project, tmp_path_factory):
    other = tmp_path_factory.mktemp("other")
    (other / "x.py").write_text("def other():\n    pass\n", encoding="utf-8")
    foreign = IndexBuilder().build(other)

    rebuilt = IndexBuilder().build(project, previous=foreign)

    assert {s.name for s in rebuilt.symbols} == {"add"}


def test_build_navigator_reports_cache_hit_only_when_nothing_changed(project):
    navigator, from_cache = build_navigator(project)
    assert from_cache is False  # first build

    _again, second_cache = build_navigator(project)
    assert second_cache is True

    time.sleep(0.01)
    (project / "src" / "calc.py").write_text("def add(a, b):\n    return a + b + 0\n", encoding="utf-8")
    _third, third_cache = build_navigator(project)
    assert third_cache is False  # stale cache is not a hit


# ---------------------------------------------------------------------------
# LSP navigation
# ---------------------------------------------------------------------------


class FakeRequestor:
    """Records requests; returns canned protocol payloads."""

    def __init__(self, results=None, *, explode: bool = False) -> None:
        self.results = results or {}
        self.explode = explode
        self.calls: list[tuple[str, dict]] = []

    async def request(self, method, params):
        self.calls.append((method, params))
        if self.explode:
            raise RuntimeError("server down")
        return self.results.get(method)


def test_definition_converts_lsp_positions_to_one_based(project):
    requestor = FakeRequestor(
        {
            "textDocument/definition": {
                "uri": "file:///" + str(project / "src" / "calc.py").replace("\\", "/"),
                "range": {"start": {"line": 0, "character": 4}, "end": {"line": 0, "character": 7}},
            }
        }
    )
    navigator = LspNavigator(requestor, project)

    locations = navigator.definition_sync("src/use.py", 1, 5)

    assert locations is not None
    assert locations[0].line == 1  # 0-based LSP → 1-based ours
    assert locations[0].character == 5
    assert locations[0].path == "src/calc.py"


def test_definition_returns_none_when_the_server_fails(project):
    navigator = LspNavigator(FakeRequestor(explode=True), project)

    assert navigator.definition_sync("src/use.py", 1, 1) is None


def test_references_requests_the_declaration_flag(project):
    requestor = FakeRequestor({"textDocument/references": []})
    navigator = LspNavigator(requestor, project)

    navigator.references_sync("src/use.py", 1, 1, include_declaration=False)

    method, params = requestor.calls[0]
    assert method == "textDocument/references"
    assert params["context"] == {"includeDeclaration": False}


def test_location_payload_shapes_are_normalised(project):
    """`null`, `Location` and `LocationLink` all arrive on the wire."""
    uri = "file:///" + str(project / "a.py").replace("\\", "/")
    span = {"start": {"line": 2, "character": 1}, "end": {"line": 2, "character": 9}}

    assert _locations(None, project) == []
    assert len(_locations({"uri": uri, "range": span}, project)) == 1
    assert len(_locations([{"targetUri": uri, "targetRange": span}], project)) == 1


def test_uri_decoding_handles_windows_drive_letters():
    assert _uri_to_path("file:///C:/repo/src/a%20b.py") == "C:/repo/src/a b.py"


# ---------------------------------------------------------------------------
# navigator prefers LSP, falls back to the index
# ---------------------------------------------------------------------------


def test_navigator_uses_lsp_when_attached(project):
    class Fake:
        def definition_sync(self, path, line, character):
            return [Location(path="src/resolved.py", line=9, character=3)]

    navigator = Navigator(IndexBuilder().build(project), lsp=Fake())
    result = navigator.goto_definition("add")

    assert result.source == "lsp"
    assert result.lsp[0]["path"] == "src/resolved.py"
    assert result.locations  # the static answer is still reported


def test_navigator_falls_back_when_lsp_returns_nothing(project):
    class Silent:
        def definition_sync(self, path, line, character):
            return None

    navigator = Navigator(IndexBuilder().build(project), lsp=Silent())
    result = navigator.goto_definition("add")

    assert result.source == "static"
    assert result.lsp == []


def test_navigator_falls_back_when_lsp_raises(project):
    class Exploding:
        def definition_sync(self, *args, **kwargs):
            raise RuntimeError("boom")

        def references_sync(self, *args, **kwargs):
            raise RuntimeError("boom")

    navigator = Navigator(IndexBuilder().build(project), lsp=Exploding())

    assert navigator.goto_definition("add").source == "static"
    assert navigator.find_references("add").source == "static"


def test_sync_bridge_runs_coroutines_from_sync_code():
    async def compute():
        return 42

    assert SyncBridge().call(compute()) == 42
