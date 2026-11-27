"""Research Engine — read-only, cited investigation (PAF §13 Phase 5)."""

from __future__ import annotations

from engines.research.engine import (
    VERSION,
    Fetcher,
    KnowledgeSearch,
    ResearchEngine,
)

__all__ = ["Fetcher", "KnowledgeSearch", "ResearchEngine", "VERSION"]
