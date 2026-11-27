"""Knowledge Layer wire shapes (PAF §5).

Knowledge is PAF's, not an engine's: notes outlive any task, session or model,
so the types here carry no engine or session identity.
"""

from __future__ import annotations

import re
from datetime import datetime
from enum import Enum
from typing import Any, Dict, List, Optional

from pydantic import BaseModel, ConfigDict, Field

from engines.protocol.models import KnowledgeRef, isoformat, utcnow


class KnowledgeScope(str, Enum):
    """PAF §5.1 knowledge classes."""

    PERSONAL = "personal"
    PROJECT = "project"
    EXPERIENCE = "experience"
    SKILL = "skill"


#: Scopes an engine may *write* on its own (PAF §5.3: engines submit experience,
#: never personal preferences).
ENGINE_WRITABLE = frozenset({KnowledgeScope.EXPERIENCE, KnowledgeScope.PROJECT})


class Note(BaseModel):
    """One knowledge document.  ``body`` is Markdown; frontmatter is the rest."""

    model_config = ConfigDict(extra="allow")

    scope: KnowledgeScope
    key: str = Field(..., min_length=1)
    title: str = ""
    body: str = ""
    tags: List[str] = Field(default_factory=list)
    #: Project name for ``project``/``experience`` notes, "" for global.
    project: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)
    metadata: Dict[str, Any] = Field(default_factory=dict)
    #: Absolute path of the backing file, filled in by the store on read.
    path: str = ""

    def wire(self) -> dict:
        payload = self.model_dump(mode="json", exclude_none=True)
        payload["created_at"] = isoformat(self.created_at)
        payload["updated_at"] = isoformat(self.updated_at)
        return payload

    def ref(self) -> KnowledgeRef:
        """Compact pointer for :class:`~engines.protocol.models.EngineContext`."""
        return KnowledgeRef(
            scope=self.scope.value,
            key=self.key,
            title=self.title or self.key,
            summary=_summarise(self.body),
        )


class SearchHit(BaseModel):
    """One scored search result (PAF §5.2 ``Knowledge.search()``)."""

    model_config = ConfigDict(extra="forbid")

    scope: KnowledgeScope
    key: str
    title: str = ""
    score: float = 0.0
    snippet: str = ""

    def wire(self) -> dict:
        return self.model_dump(mode="json")


_SLUG = re.compile(r"[^a-z0-9._-]+")


def slugify_key(value: str) -> str:
    """Filesystem-safe key.  ``""`` is rejected by the store, not silently renamed."""
    cleaned = _SLUG.sub("-", value.strip().lower()).strip("-.")
    return cleaned


def _summarise(body: str, *, limit: int = 280) -> str:
    text = " ".join(body.split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def parse_frontmatter(text: str) -> tuple[Dict[str, Any], str]:
    """Split ``---`` YAML frontmatter from a Markdown body.

    A document without frontmatter is *all* body — never an error, so a
    hand-written note still reads back.
    """
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    try:
        import yaml

        data = yaml.safe_load(parts[1])
    except Exception:  # noqa: BLE001 - a broken header must not hide the body
        return {}, parts[2].lstrip("\n")
    return (data if isinstance(data, dict) else {}), parts[2].lstrip("\n")


def render_frontmatter(note: Note) -> str:
    """Serialise *note* to ``---`` frontmatter + body."""
    import yaml

    header = {
        "key": note.key,
        "title": note.title,
        "scope": note.scope.value,
        "tags": list(note.tags),
        "project": note.project,
        "created_at": isoformat(note.created_at),
        "updated_at": isoformat(note.updated_at),
        "metadata": dict(note.metadata),
    }
    return "---\n" + yaml.safe_dump(header, allow_unicode=True, sort_keys=False) + "---\n" + note.body


__all__ = [
    "ENGINE_WRITABLE",
    "KnowledgeScope",
    "Note",
    "SearchHit",
    "parse_frontmatter",
    "render_frontmatter",
    "slugify_key",
]
