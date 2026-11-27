"""Adapter: KnowledgeStore → the collaborator an Engine consumes.

The Coding Engine must not import ``knowledge`` (PAF §14-G: an engine is
replaceable and the Gateway independent of engine internals).  It declares the
narrow protocol it needs, and this adapter satisfies it — so knowledge can be
swapped for another implementation without touching the engine.
"""

from __future__ import annotations

from typing import Dict, List, Sequence

from engines.protocol.models import KnowledgeRef
from knowledge.models import ENGINE_WRITABLE, KnowledgeScope, Note
from knowledge.store import KnowledgeStore


class StoreKnowledge:
    """Load referenced notes and archive task experience."""

    def __init__(self, store: KnowledgeStore) -> None:
        self._store = store

    def load(self, refs: Sequence[KnowledgeRef]) -> List[Note]:
        """Resolve context refs to notes; missing refs are skipped, never fatal."""
        return self._store.references(refs)

    def record_experience(
        self,
        *,
        task_id: str,
        objective: str,
        summary: str,
        details: Dict[str, str] | None = None,
    ) -> Note:
        """Archive what a finished task learned (PAF §5.1 Experience Knowledge).

        Re-recording the same task updates its note instead of failing, so a
        retried task does not leave duplicates behind.
        """
        key = f"task-{task_id}"
        body_lines = [f"# {objective}", "", summary]
        for name, value in (details or {}).items():
            body_lines.extend(["", f"## {name}", "", value])

        body = "\n".join(body_lines) + "\n"
        fields = {
            "title": objective[:120],
            "body": body,
            "tags": ["task", "coding"],
            "project": "",
        }
        if self._store.read(KnowledgeScope.EXPERIENCE, key) is None:
            return self._store.create(KnowledgeScope.EXPERIENCE, key, **fields)
        return self._store.update(KnowledgeScope.EXPERIENCE, key, **fields)

    @staticmethod
    def writable_scopes() -> frozenset[KnowledgeScope]:
        """Scopes an engine may write on its own (PAF §5.3)."""
        return ENGINE_WRITABLE


__all__ = ["StoreKnowledge"]
