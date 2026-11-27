"""Knowledge Layer behaviour (PAF §5, §14 F).

Files on disk, deterministic search, and the two directions the engines need:
read referenced knowledge into a plan, and archive a finished task's
experience back.  The HTTP surface is exercised through the same router the
Gateway mounts.
"""

from __future__ import annotations

import httpx
import pytest

from engines.CodingEngine import CodingEngine, FileEdit
from engines.protocol.models import (
    ArtifactKind,
    EngineContext,
    KnowledgeRef,
    PermissionLevel,
    ProjectInfo,
    TaskState,
)
from engines.runtime.control import ControlHandle, Emitter
from knowledge import KnowledgeScope, KnowledgeStore, StoreKnowledge, create_knowledge_router
from knowledge.models import parse_frontmatter, render_frontmatter


def write_note(store: KnowledgeStore, scope, key, title, body, tags=()):
    return store.create(scope, key, title=title, body=body, tags=list(tags))


def test_create_and_read_round_trips_frontmatter(tmp_path):
    store = KnowledgeStore(tmp_path)
    note = write_note(
        store, KnowledgeScope.PROJECT, "katago", "KataGo", "Uses a C++ engine.\n", tags=["go", "engine"]
    )

    assert note.path.endswith(".md")
    reread = store.read("project", "katago")
    assert reread is not None
    assert reread.title == "KataGo"
    assert reread.body == "Uses a C++ engine.\n"
    assert reread.tags == ["go", "engine"]
    assert reread.scope is KnowledgeScope.PROJECT


def test_hand_written_note_without_frontmatter_is_readable(tmp_path):
    directory = tmp_path / "personal"
    directory.mkdir()
    (directory / "loose.md").write_text("# just a note\n", encoding="utf-8")

    note = KnowledgeStore(tmp_path).read("personal", "loose")

    assert note is not None
    assert note.key == "loose"
    assert "# just a note" in note.body


def test_create_refuses_to_clobber_and_update_preserves_creation_time(tmp_path):
    store = KnowledgeStore(tmp_path)
    created = write_note(store, "personal", "style", "Style", "be concise")

    with pytest.raises(FileExistsError):
        write_note(store, "personal", "style", "Style", "other")

    updated = store.update("personal", "style", body="be very concise", tags=["tone"])
    assert updated.body == "be very concise"
    assert updated.tags == ["tone"]
    assert updated.created_at == created.created_at
    assert updated.updated_at >= created.updated_at


def test_update_rejects_unknown_fields(tmp_path):
    store = KnowledgeStore(tmp_path)
    write_note(store, "personal", "style", "Style", "x")
    with pytest.raises(ValueError):
        store.update("personal", "style", nonsense=True)


def test_list_filters_by_scope_tags_and_project(tmp_path):
    store = KnowledgeStore(tmp_path)
    write_note(store, "project", "a", "A", "a", tags=["go"])
    write_note(store, "project", "b", "B", "b", tags=["rust"])
    write_note(store, "experience", "c", "C", "c", tags=["go"])

    assert {note.key for note in store.list()} == {"a", "b", "c"}
    assert {note.key for note in store.list("project")} == {"a", "b"}
    assert {note.key for note in store.list(tags=["go"])} == {"a", "c"}
    assert store.list(tags=["go", "rust"]) == []


def test_delete_is_idempotent(tmp_path):
    store = KnowledgeStore(tmp_path)
    write_note(store, "personal", "temp", "Temp", "x")
    assert store.delete("personal", "temp") is True
    assert store.delete("personal", "temp") is False
    assert store.read("personal", "temp") is None


def test_search_ranks_title_and_tags_above_body(tmp_path):
    store = KnowledgeStore(tmp_path)
    write_note(store, "project", "katago", "KataGo engine", "distributed search", tags=["go"])
    write_note(store, "project", "notes", "Random notes", "the katago thing is mentioned once")

    hits = store.search("katago")

    assert [hit.key for hit in hits][0] == "katago"
    assert hits[0].score > hits[1].score
    assert "katago" in hits[0].snippet.lower() or "katago" in hits[0].title.lower()


def test_search_ignores_stopwords_and_returns_nothing_for_empty_query(tmp_path):
    store = KnowledgeStore(tmp_path)
    write_note(store, "project", "x", "X", "body")
    assert store.search("the and of") == []


def test_reference_is_compact(tmp_path):
    store = KnowledgeStore(tmp_path)
    write_note(store, "project", "katago", "KataGo", "long body " * 100)

    ref = store.reference("project", "katago")

    assert ref.scope == "project"
    assert ref.key == "katago"
    assert ref.title == "KataGo"
    assert len(ref.summary) <= 280

    with pytest.raises(FileNotFoundError):
        store.reference("project", "missing")


def test_store_knowledge_records_experience_once_per_task(tmp_path):
    store = KnowledgeStore(tmp_path)
    adapter = StoreKnowledge(store)

    first = adapter.record_experience(task_id="task-1", objective="fix it", summary="did it")
    second = adapter.record_experience(task_id="task-1", objective="fix it", summary="did it again")

    assert first.key == second.key == "task-task-1"
    notes = store.list("experience")
    assert len(notes) == 1
    assert "did it again" in notes[0].body
    assert KnowledgeScope.EXPERIENCE in adapter.writable_scopes()


@pytest.mark.anyio
async def test_http_router_round_trip(tmp_path):
    store = KnowledgeStore(tmp_path)
    app = __import__("fastapi").FastAPI()
    app.include_router(create_knowledge_router(store))

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://kb.test"
    ) as client:
        created = await client.post(
            "/v1/knowledge",
            json={"scope": "project", "key": "katago", "title": "KataGo", "body": "engine", "tags": ["go"]},
        )
        assert created.status_code == 201

        listed = (await client.get("/v1/knowledge", params={"scope": "project"})).json()
        assert [note["key"] for note in listed] == ["katago"]

        found = (await client.get("/v1/knowledge/search", params={"q": "katago"})).json()
        assert found[0]["key"] == "katago"

        patched = await client.patch("/v1/knowledge/project/katago", json={"body": "engine v2"})
        assert patched.status_code == 200
        assert patched.json()["body"] == "engine v2"

        duplicate = await client.post(
            "/v1/knowledge", json={"scope": "project", "key": "katago", "body": "x"}
        )
        assert duplicate.status_code == 400

        missing = await client.get("/v1/knowledge/project/nope")
        assert missing.status_code == 404

        removed = await client.delete("/v1/knowledge/project/katago")
        assert removed.status_code == 200
        assert (await client.get("/v1/knowledge/project/katago")).status_code == 404


class _EditProvider:
    def __init__(self, edits):
        self.edits = edits

    async def propose(self, context, analysis, plan):
        return list(self.edits)


@pytest.mark.anyio
async def test_coding_engine_reads_knowledge_into_the_plan_and_archives_experience(tmp_path):
    knowledge_root = tmp_path / "kb"
    store = KnowledgeStore(knowledge_root)
    write_note(
        store, "project", "sample", "Sample project", "The HTTP handler lives in src/sample/http_api.py."
    )
    project = tmp_path / "project"
    (project / "src" / "sample").mkdir(parents=True)
    (project / "src" / "sample" / "http_api.py").write_text("x = 1\n", encoding="utf-8")
    (project / "pyproject.toml").write_text('[project]\nname="sample"\n', encoding="utf-8")

    engine = CodingEngine(
        edit_provider=_EditProvider([FileEdit(path="src/sample/http_api.py", content="x = 2\n")]),
        knowledge=StoreKnowledge(store),
    )
    context = EngineContext(
        task_id="task-kb",
        objective="update the HTTP API",
        project=ProjectInfo(path=str(project), name="sample"),
        knowledge=[KnowledgeRef(scope="project", key="sample")],
        permissions=PermissionLevel.CONTROLLED_EDIT,
        options={"require_approval": False},
    )

    result = await engine.run(context, Emitter("task-kb", "coding"), ControlHandle())

    assert result.state is TaskState.COMPLETED
    archived = store.read("experience", "task-task-kb")
    assert archived is not None
    assert "update the HTTP API" in archived.body
    assert (project / "src/sample/http_api.py").read_text(encoding="utf-8") == "x = 2\n"


def test_frontmatter_render_parse_is_a_round_trip(tmp_path):
    from knowledge.models import Note

    note = Note(
        scope=KnowledgeScope.SKILL,
        key="k",
        title="T",
        body="body\n",
        tags=["a"],
        project="p",
        metadata={"x": 1},
    )
    header, body = parse_frontmatter(render_frontmatter(note))

    assert header["key"] == "k"
    assert header["tags"] == ["a"]
    assert header["metadata"] == {"x": 1}
    assert body == "body\n"
