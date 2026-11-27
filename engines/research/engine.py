"""Research Engine — read-only investigation with citations (PAF §13 Phase 5).

It exists to prove the Gateway is general: the same protocol, the same
permission model, a completely different capability set.  Read-only by
construction — it has no editor and no command runner, so a research task
*cannot* mutate the workspace even if it wanted to (PAF §11).

Sources are injected.  With no fetcher it still produces a real, cited digest
from the Knowledge Layer and the project's own files, which is exactly what an
offline operator wants.
"""

from __future__ import annotations

import logging
from typing import List, Optional, Protocol, Sequence

from engines.protocol.models import (
    Artifact,
    ArtifactKind,
    EngineCapability,
    EngineContext,
    EngineInfo,
    EngineResult,
    EventType,
    TaskState,
)
from engines.runtime.control import ControlHandle, Emitter

logger = logging.getLogger(__name__)

VERSION = "0.1.0"


class Fetcher(Protocol):
    """Fetches one URL as Markdown/text.  Injected so tests stay offline."""

    async def fetch(self, url: str) -> str:
        """Return the page body for *url*."""


class KnowledgeSearch(Protocol):
    """The slice of the Knowledge Layer a research task needs."""

    def search(self, query: str, *, limit: int = 20) -> Sequence[object]:
        """Return hits with ``title``, ``key``, ``snippet``."""


class ResearchEngine:
    """Collect evidence, then write a cited digest."""

    info = EngineInfo(
        engine_id="research",
        name="Research Engine",
        version=VERSION,
        capabilities=[EngineCapability.RESEARCH],
        description="Read-only investigation: knowledge, project files and (optionally) URLs.",
    )

    def __init__(
        self,
        *,
        knowledge: Optional[KnowledgeSearch] = None,
        fetcher: Optional[Fetcher] = None,
    ) -> None:
        self._knowledge = knowledge
        self._fetcher = fetcher

    async def run(
        self, context: EngineContext, emit: Emitter, control: ControlHandle
    ) -> EngineResult:
        await control.checkpoint()
        sources: List[dict] = []

        # --- 1. Knowledge Layer --------------------------------------
        if self._knowledge is not None:
            await emit.progress("searching knowledge", phase="knowledge")
            try:
                hits = list(self._knowledge.search(context.objective, limit=20))
            except Exception:  # noqa: BLE001 - knowledge is an aid, not a precondition
                logger.exception("knowledge search failed for task %s", context.task_id)
                hits = []
            for hit in hits:
                sources.append(
                    {
                        "kind": "knowledge",
                        "ref": f"{getattr(hit, 'scope', '')}/{getattr(hit, 'key', '')}".strip("/"),
                        "title": getattr(hit, "title", ""),
                        "excerpt": getattr(hit, "snippet", ""),
                    }
                )

        # --- 2. Project files ---------------------------------------
        project_path = context.project.path
        if project_path:
            await control.checkpoint()
            await emit.progress("scanning project", phase="project")
            from engines.CodingEngine.project import analyse

            analysis = await _in_thread(analyse, project_path, context.objective)
            for relative in analysis.relevant_files:
                sources.append(
                    {
                        "kind": "file",
                        "ref": relative,
                        "title": relative.rsplit("/", 1)[-1],
                        "excerpt": "",
                    }
                )

        # --- 3. Explicit URLs ---------------------------------------
        urls = [str(url) for url in (context.options.get("urls") or []) if str(url).strip()]
        if urls and self._fetcher is not None:
            for url in urls:
                await control.checkpoint()
                await emit.progress(f"fetching {url}", phase="fetch", url=url)
                try:
                    body = await self._fetcher.fetch(url)
                except Exception as exc:  # noqa: BLE001 - a dead link is a finding
                    sources.append(
                        {"kind": "url", "ref": url, "title": url, "excerpt": f"(fetch failed: {exc})"}
                    )
                    continue
                sources.append(
                    {"kind": "url", "ref": url, "title": url, "excerpt": _excerpt(body)}
                )

        # --- 4. Digest ----------------------------------------------
        if not sources:
            return EngineResult(
                state=TaskState.COMPLETED,
                summary="no evidence found; the question is unanswerable from configured sources",
                data={"sources": []},
            )

        report = _render_report(context.objective, sources)
        await emit.artifact(
            Artifact(
                task_id=context.task_id,
                kind=ArtifactKind.RESEARCH_REPORT,
                media_type="text/markdown",
                title="Research digest",
                content=report,
            )
        )
        await emit.emit(
            EventType.TASK_PROGRESS,
            status=TaskState.RUNNING,
            data={"phase": "digest", "source_count": len(sources)},
        )
        return EngineResult(
            state=TaskState.COMPLETED,
            summary=f"{len(sources)} source(s) collected",
            data={"sources": sources},
        )


def _excerpt(body: str, *, limit: int = 400) -> str:
    text = " ".join(body.split())
    return text[: limit - 1].rstrip() + "…" if len(text) > limit else text


def _render_report(objective: str, sources: Sequence[dict]) -> str:
    """Markdown digest.  Every claim sits next to its citation (PAF §14 F)."""
    lines = [f"# Research digest — {objective}", "", f"{len(sources)} source(s).", ""]
    for index, source in enumerate(sources, start=1):
        lines.append(f"## [{index}] {source['title'] or source['ref']}")
        lines.append(f"- kind: `{source['kind']}`")
        lines.append(f"- ref: `{source['ref']}`")
        if source.get("excerpt"):
            lines.extend(["", source["excerpt"]])
        lines.append("")
    return "\n".join(lines)


async def _in_thread(func, *args):
    import asyncio

    return await asyncio.to_thread(func, *args)


__all__ = ["Fetcher", "KnowledgeSearch", "ResearchEngine", "VERSION"]
