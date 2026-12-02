"""LSP-backed navigation (port of ``xai-grok-tools``' LSP tool).

minAgent already ships a complete LSP stack — server discovery
(``agent/lsp/servers.py``), lifecycle and configuration
(``agent/lsp/manager.py``), and a spec-compliant transport
(``agent/lsp/client.py``) — but it is **diagnostics-only**: nothing calls
``textDocument/definition``.  Grok Build's LSP tool does.  So this module adds
the three navigation requests on top of the transport minAgent already runs,
rather than spawning a second server stack.

Design constraints:

* **No server ownership.**  A :class:`Requestor` is injected; :mod:`graph`
  keeps working with the static index when none is available.  Spawning language
  servers is a deployment decision, not an engine one.
* **Sync facade.**  :class:`Navigator` is synchronous (the query tool is a plain
  function), while LSP is async.  :class:`SyncBridge` runs the coroutines on one
  background loop so call sites stay simple.
* **Degrade, never lie.**  Any transport error returns ``None`` and the caller
  falls back to the static index; a failed LSP never yields an empty success.
"""

from __future__ import annotations

import asyncio
import logging
import pathlib
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Protocol, runtime_checkable

logger = logging.getLogger(__name__)

#: How long one navigation request may take before the static index answers.
DEFAULT_TIMEOUT = 5.0


@runtime_checkable
class Requestor(Protocol):
    """The slice of an LSP client this module needs."""

    async def request(self, method: str, params: Dict[str, Any]) -> Any:
        """Send one JSON-RPC request and return its result."""


@dataclass(frozen=True)
class Location:
    """One ``Location`` from the protocol, in our terms."""

    path: str
    line: int  # 1-based, human-facing
    character: int  # 1-based
    end_line: int = 0
    end_character: int = 0

    def wire(self) -> dict:
        return {
            "path": self.path,
            "line": self.line,
            "character": self.character,
            "end_line": self.end_line,
            "end_character": self.end_character,
        }


def _relative(path: str, root: Path) -> str:
    """Workspace-relative posix path; absolute when it escapes the root."""
    try:
        return Path(path).resolve().relative_to(root).as_posix()
    except (ValueError, OSError):
        return str(path)


def _uri_to_path(uri: str) -> str:
    """``file:///c:/x/y.py`` → ``c:/x/y.py`` (percent-decoded)."""
    from urllib.parse import unquote, urlparse

    parsed = urlparse(uri)
    path = unquote(parsed.path)
    if parsed.netloc:
        path = f"//{parsed.netloc}{path}"
    if len(path) > 2 and path[0] == "/" and path[2] == ":":
        path = path[1:]  # Windows drive letter
    return path


def _path_to_uri(path: Path) -> str:
    from urllib.parse import quote

    return "file:///" + quote(str(path).replace("\\", "/").lstrip("/"), safe="/:")


def _locations(result: Any, root: Path) -> List[Location]:
    """Normalise ``Location`` / ``Location[]`` / ``LocationLink[]`` / ``null``."""
    if result is None:
        return []
    if isinstance(result, dict):
        result = [result]
    if not isinstance(result, list):
        return []

    locations: List[Location] = []
    for item in result:
        if not isinstance(item, dict):
            continue
        # LocationLink uses targetUri/targetRange; Location uses uri/range.
        uri = item.get("uri") or item.get("targetUri")
        span = item.get("range") or item.get("targetRange") or {}
        if not uri or not isinstance(span, dict):
            continue
        start = span.get("start") or {}
        end = span.get("end") or {}
        locations.append(
            Location(
                path=_relative(_uri_to_path(str(uri)), root),
                line=int(start.get("line") or 0) + 1,
                character=int(start.get("character") or 0) + 1,
                end_line=int(end.get("line") or 0) + 1,
                end_character=int(end.get("character") or 0) + 1,
            )
        )
    return locations


class SyncBridge:
    """Run async navigation on one private loop so the caller stays sync."""

    def __init__(self) -> None:
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._lock = threading.Lock()

    def _ensure(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._loop is not None and self._loop.is_running():
                return self._loop
            self._ready.clear()
            self._loop = asyncio.new_event_loop()
            self._thread = threading.Thread(
                target=self._run, args=(self._loop,), name="coding-engine-lsp", daemon=True
            )
            self._thread.start()
            self._ready.wait(timeout=5.0)
            return self._loop

    def _run(self, loop: asyncio.AbstractEventLoop) -> None:
        asyncio.set_event_loop(loop)
        self._ready.set()  # the loop exists; ``call`` may now schedule onto it
        loop.run_forever()

    def call(self, coro, *, timeout: float = DEFAULT_TIMEOUT) -> Any:
        """Await *coro* from synchronous code."""
        loop = self._ensure()
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        return future.result(timeout=timeout)


@dataclass
class LspNavigator:
    """Navigation over one workspace, backed by an injected LSP requestor."""

    requestor: Requestor
    root: str | Path
    bridge: SyncBridge = field(default_factory=SyncBridge)

    def __post_init__(self) -> None:
        self.root = Path(self.root).expanduser().resolve()

    # -- async core ------------------------------------------------------
    async def definition(self, path: str, line: int, character: int) -> List[Location]:
        """``textDocument/definition``; 1-based in, 1-based out."""
        return await self._ask(
            "textDocument/definition", self._position_params(path, line, character)
        )

    async def references(
        self, path: str, line: int, character: int, *, include_declaration: bool = True
    ) -> List[Location]:
        """``textDocument/references``."""
        params = self._position_params(path, line, character)
        params["context"] = {"includeDeclaration": include_declaration}
        return await self._ask("textDocument/references", params)

    async def document_symbols(self, path: str) -> List[Location]:
        """``textDocument/documentSymbol`` — names with their spans."""
        try:
            result = await self.requestor.request(
                "textDocument/documentSymbol", {"textDocument": self._text_document(path)}
            )
        except Exception as exc:  # noqa: BLE001 - navigation must degrade
            logger.debug("documentSymbol failed for %s: %s", path, exc)
            return []
        return _locations(result, self.root) if result else []

    # -- sync facade -----------------------------------------------------
    def definition_sync(self, path: str, line: int, character: int) -> Optional[List[Location]]:
        """``None`` means "the server could not answer" — not "no results"."""
        return self._call(self.definition(path, line, character))

    def references_sync(
        self, path: str, line: int, character: int, *, include_declaration: bool = True
    ) -> Optional[List[Location]]:
        return self._call(self.references(path, line, character, include_declaration=include_declaration))

    # -- internals -------------------------------------------------------
    def _call(self, coro) -> Optional[List[Location]]:
        try:
            return self.bridge.call(coro)
        except Exception as exc:  # noqa: BLE001 - fall back to the static index
            logger.debug("LSP navigation unavailable: %s", exc)
            return None

    def _text_document(self, path: str) -> Dict[str, str]:
        candidate = Path(path)
        if not candidate.is_absolute():
            candidate = self.root / candidate
        return {"uri": _path_to_uri(candidate)}

    def _position_params(self, path: str, line: int, character: int) -> Dict[str, Any]:
        return {
            "textDocument": self._text_document(path),
            "position": {"line": max(0, line - 1), "character": max(0, character - 1)},
        }

    async def _ask(self, method: str, params: Dict[str, Any]) -> List[Location]:
        try:
            return _locations(await self.requestor.request(method, params), self.root)
        except Exception as exc:  # noqa: BLE001 - degrade to the static index
            logger.debug("%s failed: %s", method, exc)
            raise


# ---------------------------------------------------------------------------
# adapter: borrow minAgent's already-running LSP client for a workspace
# ---------------------------------------------------------------------------


class _ClientRequestor:
    """Adapts ``agent.lsp.client.LSPClient`` to :class:`Requestor`.

    ``LSPClient`` exposes requests only through ``_send_request`` — there is no
    public ``request`` method and no navigation helper (the stack is
    diagnostics-only).  Calling the private coroutine is deliberate and
    contained here: everything above this class speaks :class:`Requestor`.
    """

    def __init__(self, client: Any) -> None:
        self._client = client

    async def request(self, method: str, params: Dict[str, Any]) -> Any:
        send = getattr(self._client, "_send_request", None)
        if send is None:
            raise RuntimeError("LSP client exposes no request method")
        return await send(method, params)


def minagent_requestor(root: str | pathlib.Path) -> Optional[Requestor]:
    """A requestor backed by minAgent's running LSP client for *root*, or ``None``.

    Best-effort by design: LSP is gated on config and workspace trust, and a
    caller that gets ``None`` uses the static index.  Never spawns a server —
    that stays a deployment concern (``agent/lsp/install.py``).
    """
    try:
        from agent.lsp import get_service  # local: keeps the engine importable alone

        service = get_service()
        if service is None or not service.is_active():
            return None
        target = pathlib.Path(root).expanduser().resolve()
        for client in list(getattr(service, "_clients", {}).values()):
            workspace = getattr(client, "workspace_root", "")
            if not workspace or not getattr(client, "is_running", False):
                continue
            try:
                if pathlib.Path(workspace).expanduser().resolve() != target:
                    continue
            except OSError:
                continue
            return _ClientRequestor(client)
    except Exception as exc:  # noqa: BLE001 - navigation is optional
        logger.debug("no minAgent LSP client for %s: %s", root, exc)
    return None


__all__ = [
    "DEFAULT_TIMEOUT",
    "Location",
    "LspNavigator",
    "Requestor",
    "SyncBridge",
    "minagent_requestor",
]
