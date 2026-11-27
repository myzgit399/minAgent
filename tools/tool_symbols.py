"""Native, read-only symbol navigation tools.

Thin process-layer wrappers over the in-process symbol index in
``engines.CodingEngine.graph``. No subprocess, no JSON-RPC: the engine library
is called directly. Every handler returns a JSON string and never raises to the
agent.

``goto_definition`` / ``find_references`` additionally borrow minAgent's
already-running LSP client (via ``engines.CodingEngine.lsp_nav``) so lookups
resolve through imports and re-exports.  The static index always supplies the
anchor; when the language server is absent or times out the static answer is
returned unchanged.  Results carry ``source: "lsp" | "static"``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict

from tools.registry import registry

TOOLSET = "coding_native"

_DEFAULT_SEARCH_LIMIT = 50
_DEFAULT_REFERENCE_LIMIT = 200


def _resolve_project(raw: str) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = Path.cwd() / path
    path = path.resolve()
    if not path.is_dir():
        raise ValueError(f"project_path is not a directory: {path}")
    return path


def _payload_error(exc: Exception) -> str:
    return json.dumps(
        {"success": False, "error": f"{type(exc).__name__}: {exc}"},
        ensure_ascii=False,
    )


def _lsp_enabled(args: Dict[str, Any]) -> bool:
    """The ``lsp`` switch defaults on; only an explicit False disables it."""
    value = args.get("lsp", True)
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() not in {"0", "false", "no", "off"}
    return bool(value)


def _nav_lsp(project: Path):
    """Borrow the running minAgent LSP client for *project*, or ``None``.

    Kept in one place so ``goto_definition`` and ``find_references`` share the
    exact same wiring.  Every acquisition failure is swallowed: navigation must
    degrade to the static index rather than surface an error to the agent.

    ``lsp_nav.minagent_requestor`` references ``pathlib`` without importing it
    (it only imports ``from pathlib import Path``).  That module is off-limits
    for this change, so bind the name on its module object before calling — a
    local, side-effect-free shim.  ``NameError`` is still caught as a fallback
    in case the module is later fixed or reshaped.
    """
    try:
        from engines.CodingEngine import lsp_nav

        if not getattr(lsp_nav, "pathlib", None):
            import pathlib as _pathlib

            lsp_nav.pathlib = _pathlib
        requestor = lsp_nav.minagent_requestor(project)
        if requestor is None:
            return None
        return lsp_nav.LspNavigator(requestor=requestor, root=project)
    except Exception:  # noqa: BLE001 - LSP is strictly optional
        return None


def _navigator(project: Path, *, lsp: bool = True):
    from engines.CodingEngine.graph import build_navigator

    return build_navigator(
        str(project), use_cache=True, exclude=(), lsp=_nav_lsp(project) if lsp else None
    )


def symbol_search_tool(args: Dict[str, Any], **_kwargs: Any) -> str:
    try:
        project = _resolve_project(str(args.get("project_path") or ""))
        query = str(args.get("query") or "").strip()
        if not query:
            return json.dumps({"success": False, "error": "query is required"})
        limit = min(max(1, int(args.get("limit") or _DEFAULT_SEARCH_LIMIT)), 200)
        navigator, cached = _navigator(project, lsp=False)
        symbols = [symbol.wire() for symbol in navigator.search(query, limit=limit)]
        return json.dumps(
            {
                "success": True,
                "project": str(project),
                "query": query,
                "cached": cached,
                "limit": limit,
                "symbols": symbols,
            },
            ensure_ascii=False,
        )
    except Exception as exc:  # noqa: BLE001 - a tool must never crash the agent
        return _payload_error(exc)


def goto_definition_tool(args: Dict[str, Any], **_kwargs: Any) -> str:
    try:
        project = _resolve_project(str(args.get("project_path") or ""))
        name = str(args.get("symbol") or "").strip()
        if not name:
            return json.dumps({"success": False, "error": "symbol is required"})
        navigator, cached = _navigator(project, lsp=_lsp_enabled(args))
        result = navigator.goto_definition(name)
        return json.dumps(
            {"success": True, "project": str(project), "cached": cached, **result.wire()},
            ensure_ascii=False,
        )
    except Exception as exc:  # noqa: BLE001
        return _payload_error(exc)


def find_references_tool(args: Dict[str, Any], **_kwargs: Any) -> str:
    try:
        project = _resolve_project(str(args.get("project_path") or ""))
        name = str(args.get("symbol") or "").strip()
        if not name:
            return json.dumps({"success": False, "error": "symbol is required"})
        limit = min(
            max(1, int(args.get("limit") or _DEFAULT_REFERENCE_LIMIT)),
            _DEFAULT_REFERENCE_LIMIT,
        )
        navigator, cached = _navigator(project, lsp=_lsp_enabled(args))
        result = navigator.find_references(name, limit=limit)
        return json.dumps(
            {"success": True, "project": str(project), "cached": cached, **result.wire()},
            ensure_ascii=False,
        )
    except Exception as exc:  # noqa: BLE001
        return _payload_error(exc)


def outline_tool(args: Dict[str, Any], **_kwargs: Any) -> str:
    try:
        project = _resolve_project(str(args.get("project_path") or ""))
        path = str(args.get("path") or "").strip()
        if not path:
            return json.dumps({"success": False, "error": "path is required"})
        navigator, cached = _navigator(project, lsp=False)
        symbols = [symbol.wire() for symbol in navigator.outline(path)]
        return json.dumps(
            {
                "success": True,
                "project": str(project),
                "cached": cached,
                "path": path,
                "symbols": symbols,
            },
            ensure_ascii=False,
        )
    except Exception as exc:  # noqa: BLE001
        return _payload_error(exc)


_PROJECT = {
    "type": "string",
    "description": "Absolute path of the existing project directory.",
}
_SYMBOL = {
    "type": "string",
    "description": "Symbol name to look up.",
}
_LSP = {
    "type": "boolean",
    "description": "Use the running LSP client when available (default true; false forces the static index).",
}


def _schema(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {
        "name": name,
        "description": description,
        "parameters": {
            "type": "object",
            "properties": properties,
            "required": required,
        },
    }


registry.register(
    name="symbol_search",
    toolset=TOOLSET,
    schema=_schema(
        "symbol_search",
        "Search indexed code symbols by name (read-only, in-process).",
        {
            "project_path": _PROJECT,
            "query": {"type": "string", "description": "Substring of the symbol name."},
            "limit": {"type": "integer", "description": "Maximum results (default 50, max 200)."},
        },
        ["project_path", "query"],
    ),
    handler=symbol_search_tool,
    description="Search code symbols by name",
    emoji="🔍",
    max_result_size_chars=60_000,
)

registry.register(
    name="goto_definition",
    toolset=TOOLSET,
    schema=_schema(
        "goto_definition",
        "Find where a symbol is defined (read-only; LSP-aware, static fallback).",
        {"project_path": _PROJECT, "symbol": _SYMBOL, "lsp": _LSP},
        ["project_path", "symbol"],
    ),
    handler=goto_definition_tool,
    description="Go to a symbol's definition",
    emoji="📍",
    max_result_size_chars=40_000,
)

registry.register(
    name="find_references",
    toolset=TOOLSET,
    schema=_schema(
        "find_references",
        "Find references to a symbol (read-only; LSP-aware, static fallback).",
        {
            "project_path": _PROJECT,
            "symbol": _SYMBOL,
            "limit": {"type": "integer", "description": "Maximum results (default 200, max 200)."},
            "lsp": _LSP,
        },
        ["project_path", "symbol"],
    ),
    handler=find_references_tool,
    description="Find references to a symbol",
    emoji="🔗",
    max_result_size_chars=80_000,
)

registry.register(
    name="outline",
    toolset=TOOLSET,
    schema=_schema(
        "outline",
        "List top-level symbols of a file (read-only, in-process).",
        {
            "project_path": _PROJECT,
            "path": {"type": "string", "description": "Project-relative file path."},
        },
        ["project_path", "path"],
    ),
    handler=outline_tool,
    description="Outline a file's top-level symbols",
    emoji="📑",
    max_result_size_chars=40_000,
)
