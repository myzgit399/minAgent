"""PAF composition root: one app serving the Engine Gateway and Knowledge.

The Gateway and the Knowledge Layer are separate layers (PAF §2) but there is
no reason to run two servers: ``create_paf_app`` wires both onto one ASGI app
and hands back the pieces a caller needs.

    dispatcher, app = create_paf_app()
    uvicorn.run(app, host="127.0.0.1", port=8765)
"""

from __future__ import annotations

from pathlib import Path
from typing import Optional, Tuple

from fastapi import FastAPI

from engines.gateway import (
    ArtifactStore,
    EngineRegistry,
    EventBus,
    TaskDispatcher,
    TaskStore,
    create_gateway_app,
)
from engines.gateway.store import default_store_path
from knowledge.api import create_knowledge_router
from knowledge.store import KnowledgeStore, default_knowledge_root


def create_paf_app(
    *,
    store_path: Optional[Path] = None,
    artifacts_root: Optional[Path] = None,
    knowledge_root: Optional[Path] = None,
    recover_on_startup: bool = True,
) -> Tuple[TaskDispatcher, FastAPI]:
    """Build the full PAF stack (Engine Gateway + Knowledge API).

    All three paths default under ``get_hermes_home()``; tests pass ``tmp_path``
    so nothing ever writes the operator's real home.
    """
    store = TaskStore(store_path or default_store_path())
    artifacts = ArtifactStore(store, root=artifacts_root)
    bus = EventBus()
    registry = EngineRegistry()
    dispatcher = TaskDispatcher(store, bus, artifacts, registry)
    knowledge = KnowledgeStore(knowledge_root or default_knowledge_root())

    app = create_gateway_app(
        dispatcher,
        registry=registry,
        recover_on_startup=recover_on_startup,
        extra_routers=[create_knowledge_router(knowledge)],
    )
    app.state.knowledge = knowledge
    return dispatcher, app


__all__ = ["create_paf_app"]
