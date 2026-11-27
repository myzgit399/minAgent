"""Knowledge Layer — PAF's long-lived, engine-independent knowledge (PAF §5).

Modules:
    models  — ``Note``, ``KnowledgeScope``, frontmatter render/parse
    store   — ``KnowledgeStore``: search / read / create / update / reference / list
    api     — ``create_knowledge_router``: the same surface over HTTP
    adapter — ``StoreKnowledge``: the in-process collaborator an engine uses
"""

from __future__ import annotations

from knowledge.adapter import StoreKnowledge
from knowledge.api import NoteCreate, NoteUpdate, create_knowledge_router
from knowledge.models import (
    ENGINE_WRITABLE,
    KnowledgeScope,
    Note,
    SearchHit,
    parse_frontmatter,
    render_frontmatter,
    slugify_key,
)
from knowledge.store import MAX_INDEX, KnowledgeStore, default_knowledge_root

__all__ = [
    "ENGINE_WRITABLE",
    "MAX_INDEX",
    "KnowledgeScope",
    "KnowledgeStore",
    "Note",
    "NoteCreate",
    "NoteUpdate",
    "SearchHit",
    "StoreKnowledge",
    "create_knowledge_router",
    "default_knowledge_root",
    "parse_frontmatter",
    "render_frontmatter",
    "slugify_key",
]
