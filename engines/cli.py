"""PAF command line: run the Gateway, run an Engine, inspect the contract.

    python -m engines.cli gateway --port 8765
    python -m engines.cli engine coding --port 8766
    python -m engines.cli engine research --port 8767
    python -m engines.cli engine automation --port 8768

    python -m engines.cli contract          # the eight-API JSON contract
    python -m engines.cli models            # the Router's static catalog view

Engines are separate processes on purpose (PAF §14-G): the Gateway must be able
to start, stop and replace one without touching another.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Sequence

from engines.protocol.schema import contract_document

#: ``name -> factory`` so a new engine is one table entry, not an if-ladder.
ENGINE_FACTORIES = {
    "coding": "engines.CodingEngine.engine:CodingEngine",
    "research": "engines.research.engine:ResearchEngine",
    "automation": "engines.automation.engine:AutomationEngine",
}


def _load_engine(name: str):
    """Import and construct the engine named *name*."""
    from importlib import import_module

    try:
        module_path, class_name = ENGINE_FACTORIES[name].split(":")
    except KeyError:
        raise SystemExit(
            f"unknown engine {name!r}; known: {', '.join(sorted(ENGINE_FACTORIES))}"
        ) from None
    engine_class = getattr(import_module(module_path), class_name)
    if name == "coding":
        # The Coding Engine reads knowledge in, archives experience out, and
        # applies the edits a caller (the agent, mid-conversation) authored.
        from engines.CodingEngine import CallbackEditProvider
        from knowledge import KnowledgeStore, StoreKnowledge

        return engine_class(
            knowledge=StoreKnowledge(KnowledgeStore()),
            edit_provider=CallbackEditProvider(),
        )
    if name == "research":
        from knowledge import KnowledgeStore

        return engine_class(knowledge=KnowledgeStore())
    return engine_class()


def _serve(app, *, host: str, port: int) -> None:
    import uvicorn

    uvicorn.run(app, host=host, port=port, log_level="info")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="engines", description="PAF Engine Gateway and engines")
    subparsers = parser.add_subparsers(dest="command", required=True)

    gateway = subparsers.add_parser("gateway", help="serve the Engine Gateway (tasks + knowledge)")
    gateway.add_argument("--host", default="127.0.0.1")
    gateway.add_argument("--port", type=int, default=8765)
    gateway.add_argument("--no-recover", action="store_true", help="do not mark interrupted tasks")

    engine = subparsers.add_parser("engine", help="serve one engine")
    engine.add_argument("name", choices=sorted(ENGINE_FACTORIES))
    engine.add_argument("--host", default="127.0.0.1")
    engine.add_argument("--port", type=int, default=0, help="0 picks a free port")

    subparsers.add_parser("contract", help="print the eight-API contract")
    subparsers.add_parser("models", help="print the Router's static catalog view")

    args = parser.parse_args(argv)

    if args.command == "gateway":
        from engines.paf import create_paf_app

        _dispatcher, app = create_paf_app(recover_on_startup=not args.no_recover)
        print(f"PAF Engine Gateway on http://{args.host}:{args.port}", file=sys.stderr)
        _serve(app, host=args.host, port=args.port)
        return 0

    if args.command == "engine":
        from engines.runtime import create_engine_app

        engine_instance = _load_engine(args.name)
        app = create_engine_app(engine_instance)
        print(f"PAF {args.name} engine on http://{args.host}:{args.port}", file=sys.stderr)
        _serve(app, host=args.host, port=args.port)
        return 0

    if args.command == "contract":
        print(json.dumps(contract_document(), indent=2, ensure_ascii=False))
        return 0

    if args.command == "models":
        from model_router import describe_catalog

        print(json.dumps(describe_catalog(), indent=2, ensure_ascii=False))
        return 0

    return 1  # pragma: no cover - argparse rejects unknown commands


if __name__ == "__main__":
    raise SystemExit(main())
