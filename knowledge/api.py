"""HTTP surface for the Knowledge Layer (PAF §5.2).

Mounted on the Engine Gateway so an Engine or the Agent Layer reaches knowledge
over the same host and the same auth as tasks — no second service to deploy.
"""

from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from knowledge.models import KnowledgeScope, Note
from knowledge.store import KnowledgeStore


class NoteCreate(BaseModel):
    """``POST /v1/knowledge`` body."""

    model_config = ConfigDict(extra="forbid")

    scope: KnowledgeScope
    key: str = Field(..., min_length=1)
    title: str = ""
    body: str = ""
    tags: List[str] = Field(default_factory=list)
    project: str = ""
    metadata: dict = Field(default_factory=dict)


class NoteUpdate(BaseModel):
    """``PATCH /v1/knowledge/{scope}/{key}`` body — every field optional."""

    model_config = ConfigDict(extra="forbid")

    title: Optional[str] = None
    body: Optional[str] = None
    tags: Optional[List[str]] = None
    project: Optional[str] = None
    metadata: Optional[dict] = None


def _error(status: int, code: str, message: str) -> JSONResponse:
    """Wire-consistent error body: ``{code, message}``, never ``{detail}``."""
    return JSONResponse(status_code=status, content={"code": code, "message": message})


def create_knowledge_router(store: KnowledgeStore) -> APIRouter:
    """Build the ``/v1/knowledge`` router for *store*."""
    router = APIRouter(prefix="/v1/knowledge", tags=["knowledge"])

    @router.get("", response_model=List[Note])
    async def list_notes(
        scope: Optional[KnowledgeScope] = None,
        tags: Optional[List[str]] = Query(default=None),
        project: Optional[str] = None,
    ) -> list:
        return [note.wire() for note in store.list(scope, tags=tags, project=project)]

    @router.get("/search")
    async def search_notes(
        q: str = Query(..., min_length=1),
        scope: Optional[KnowledgeScope] = None,
        limit: int = Query(default=20, ge=1, le=200),
    ) -> list:
        return [hit.wire() for hit in store.search(q, scope=scope, limit=limit)]

    @router.get("/{scope}/{key}", response_model=Note)
    async def read_note(scope: KnowledgeScope, key: str):
        note = store.read(scope, key)
        if note is None:
            return _error(404, "artifact_not_found", f"knowledge note not found: {scope.value}/{key}")
        return note.wire()

    @router.post("", response_model=Note, status_code=201)
    async def create_note(body: NoteCreate):
        try:
            note = store.create(
                body.scope,
                body.key,
                title=body.title,
                body=body.body,
                tags=body.tags,
                project=body.project,
                metadata=body.metadata,
            )
        except FileExistsError as exc:
            return _error(400, "invalid_request", str(exc))
        return note.wire()

    @router.patch("/{scope}/{key}", response_model=Note)
    async def update_note(scope: KnowledgeScope, key: str, body: NoteUpdate):
        fields = {name: value for name, value in body.model_dump().items() if value is not None}
        try:
            note = store.update(scope, key, **fields)
        except FileNotFoundError as exc:
            return _error(404, "artifact_not_found", str(exc))
        return note.wire()

    @router.delete("/{scope}/{key}")
    async def delete_note(scope: KnowledgeScope, key: str):
        if not store.delete(scope, key):
            return _error(404, "artifact_not_found", f"knowledge note not found: {scope.value}/{key}")
        return {"ok": True, "scope": scope.value, "key": key}

    return router


__all__ = ["NoteCreate", "NoteUpdate", "create_knowledge_router"]
