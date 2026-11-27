"""Knowledge store: Markdown + YAML frontmatter on disk (PAF §5.2).

Files, not a database, because PAF §5.3 requires project knowledge to be
"独立备份、迁移和管理" — a directory of Markdown is diffable, greppable and
portable, and it survives any tool change.  Search builds an in-memory index
per call (bounded by ``max_index`` files) so there is no cache to invalidate
when a user edits a note in their editor.

Layout::

    <root>/<scope>/<key>.md
    <root>/personal/prefers-concise-replies.md
    <root>/project/katago.md
    <root>/experience/task-1f3c9a2b.md
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Optional

from engines.protocol.models import KnowledgeRef, utcnow
from knowledge.models import (
    KnowledgeScope,
    Note,
    SearchHit,
    parse_frontmatter,
    render_frontmatter,
    slugify_key,
)

#: Upper bound on documents considered by one search — a 50k-note vault must
#: not make ``Knowledge.search`` slow.
MAX_INDEX = 5_000

#: Words that carry no signal in a search query.
_STOPWORDS = frozenset(
    {
        "the",
        "a",
        "an",
        "and",
        "or",
        "of",
        "to",
        "in",
        "on",
        "for",
        "with",
        "is",
        "are",
        "was",
        "be",
        "how",
        "what",
        "why",
    }
)

_TITLE_WEIGHT = 3.0
_TAG_WEIGHT = 2.0


def default_knowledge_root() -> Path:
    from hermes_constants import get_hermes_home

    return Path(get_hermes_home()) / "knowledge"


class KnowledgeStore:
    """CRUD + search over a directory of Markdown notes."""

    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = Path(root) if root is not None else default_knowledge_root()

    # -- paths -----------------------------------------------------------
    def _path(self, scope: KnowledgeScope, key: str) -> Path:
        slug = slugify_key(key)
        if not slug:
            raise ValueError(f"knowledge key {key!r} is not slug-able")
        return self.root / scope.value / f"{slug}.md"

    # -- read ------------------------------------------------------------
    def read(self, scope: KnowledgeScope | str, key: str) -> Optional[Note]:
        scope = KnowledgeScope(scope)
        path = self._path(scope, key)
        if not path.is_file():
            return None
        return self._load(path, scope)

    def _load(self, path: Path, scope: KnowledgeScope) -> Note:
        text = path.read_text(encoding="utf-8")
        header, body = parse_frontmatter(text)
        return Note(
            scope=scope,
            key=str(header.get("key") or path.stem),
            title=str(header.get("title") or path.stem),
            body=body,
            tags=[str(tag) for tag in header.get("tags") or []],
            project=str(header.get("project") or ""),
            metadata=dict(header.get("metadata") or {}),
            created_at=_parse_dt(header.get("created_at")),
            updated_at=_parse_dt(header.get("updated_at")),
            path=str(path),
        )

    def list(
        self,
        scope: Optional[KnowledgeScope | str] = None,
        *,
        tags: Optional[Iterable[str]] = None,
        project: Optional[str] = None,
    ) -> List[Note]:
        """Every note, optionally filtered by scope, tags (all of them) or project."""
        scopes = [KnowledgeScope(scope)] if scope is not None else list(KnowledgeScope)
        wanted_tags = {tag.lower() for tag in (tags or ())}
        notes: List[Note] = []

        for current in scopes:
            directory = self.root / current.value
            if not directory.is_dir():
                continue
            for path in sorted(directory.glob("*.md")):
                note = self._load(path, current)
                if wanted_tags and not wanted_tags <= {tag.lower() for tag in note.tags}:
                    continue
                if project is not None and note.project != project:
                    continue
                notes.append(note)
        return notes

    # -- write -----------------------------------------------------------
    def create(
        self,
        scope: KnowledgeScope | str,
        key: str,
        *,
        title: str = "",
        body: str = "",
        tags: Optional[Iterable[str]] = None,
        project: str = "",
        metadata: Optional[Dict] = None,
    ) -> Note:
        """Create a note.  Refuses to clobber an existing key (use :meth:`update`)."""
        scope = KnowledgeScope(scope)
        path = self._path(scope, key)
        if path.exists():
            raise FileExistsError(f"knowledge note already exists: {scope.value}/{key}")
        note = Note(
            scope=scope,
            key=path.stem,
            title=title or path.stem,
            body=body,
            tags=[str(tag) for tag in (tags or ())],
            project=project,
            metadata=dict(metadata or {}),
        )
        self._write(note)
        return note

    def update(self, scope: KnowledgeScope | str, key: str, **fields) -> Note:
        """Patch fields on an existing note; ``created_at`` is preserved."""
        existing = self.read(scope, key)
        if existing is None:
            raise FileNotFoundError(f"knowledge note not found: {scope}/{key}")
        allowed = {"title", "body", "tags", "project", "metadata"}
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"unknown knowledge fields: {sorted(unknown)}")
        updated = existing.model_copy(update=fields)
        updated.updated_at = utcnow()
        self._write(updated)
        return updated

    def delete(self, scope: KnowledgeScope | str, key: str) -> bool:
        path = self._path(KnowledgeScope(scope), key)
        if not path.is_file():
            return False
        path.unlink()
        return True

    def _write(self, note: Note) -> None:
        path = self._path(note.scope, note.key)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".md.tmp")
        tmp.write_text(render_frontmatter(note), encoding="utf-8")
        tmp.replace(path)
        note.path = str(path)

    # -- reference -------------------------------------------------------
    def reference(self, scope: KnowledgeScope | str, key: str) -> KnowledgeRef:
        """Compact pointer for an ``EngineContext`` (PAF §5.2 ``reference()``)."""
        note = self.read(scope, key)
        if note is None:
            raise FileNotFoundError(f"knowledge note not found: {scope}/{key}")
        return note.ref()

    def references(self, refs: Iterable[KnowledgeRef]) -> List[Note]:
        """Resolve context refs to notes, skipping refs that no longer exist."""
        found: List[Note] = []
        for ref in refs:
            note = self.read(ref.scope, ref.key)
            if note is not None:
                found.append(note)
        return found

    # -- search ----------------------------------------------------------
    def search(
        self,
        query: str,
        *,
        scope: Optional[KnowledgeScope | str] = None,
        limit: int = 20,
        max_index: int = MAX_INDEX,
    ) -> List[SearchHit]:
        """Rank notes by term frequency, weighting title and tags.

        Deterministic and dependency-free: PAF §5.3 explicitly does not
        require a vector store in phase one.
        """
        terms = [term for term in re.findall(r"[a-z0-9]+", query.lower()) if term not in _STOPWORDS]
        if not terms:
            return []

        hits: List[SearchHit] = []
        for note in self.list(scope)[:max_index]:
            title = note.title.lower()
            tags = " ".join(note.tags).lower()
            body = note.body.lower()

            score = 0.0
            for term in terms:
                if term in title:
                    score += _TITLE_WEIGHT
                if term in tags:
                    score += _TAG_WEIGHT
                score += min(body.count(term), 5) * 1.0
            if score <= 0:
                continue

            hits.append(
                SearchHit(
                    scope=note.scope,
                    key=note.key,
                    title=note.title,
                    score=round(score, 3),
                    snippet=_snippet(note.body, terms),
                )
            )

        hits.sort(key=lambda hit: (-hit.score, hit.title.lower()))
        return hits[: max(1, limit)]


def _snippet(body: str, terms: List[str], *, radius: int = 160) -> str:
    """A window of *body* around the first matching term."""
    lowered = body.lower()
    for term in terms:
        index = lowered.find(term)
        if index >= 0:
            start = max(0, index - radius // 2)
            end = min(len(body), index + radius)
            prefix = "…" if start else ""
            suffix = "…" if end < len(body) else ""
            return f"{prefix}{' '.join(body[start:end].split())}{suffix}"
    return " ".join(body.split())[:radius]


def _parse_dt(value) -> datetime:
    if not value:
        return utcnow()
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return utcnow()


__all__ = ["KnowledgeStore", "default_knowledge_root", "MAX_INDEX"]
