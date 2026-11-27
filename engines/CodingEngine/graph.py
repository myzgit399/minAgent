"""Codebase symbol graph, ported from ``xai-codebase-graph``.

The Rust crate builds a tree-sitter scope graph and answers *go to definition*
and *find references* from it.  No tree-sitter here, so this module keeps the
parts that carry the value and are language-agnostic in practice:

* **Python** is parsed for real (``ast``): class/function/method definitions
  with line numbers and signatures.
* **Other languages** fall back to anchored regex definitions
  (``fn``/``func``/``function``/``class``/``interface``/``struct``/``trait``/
  ``enum``/``const``).

**References are not stored.**  An earlier version kept every identifier and
produced a 252 MB cache for a 4.6k-file repo — slower to load than to rebuild,
and useless as a cache.  They are resolved on demand by a bounded
word-boundary scan of the indexed files instead.

The index is a plain dataclass tree serialised as JSON at
``<project>/.paf/graph.json``.
"""

from __future__ import annotations

import ast
import json
import logging
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from engines.CodingEngine.models import language_of
from engines.CodingEngine.project import SKIP_DIRS

logger = logging.getLogger(__name__)

#: Cache format version — a bump invalidates every saved index.
INDEX_VERSION = 2

#: Source-only, 8k files: a fresh index stays in the low seconds on a laptop.
MAX_FILES = 8_000
MAX_FILE_BYTES = 512 * 1024

#: Languages the symbol index understands.  ``other`` is never read.
INDEXED_LANGUAGES = frozenset(
    {
        "python",
        "typescript",
        "javascript",
        "rust",
        "go",
        "java",
        "csharp",
        "ruby",
        "kotlin",
        "swift",
        "scala",
        "php",
        "c",
        "cpp",
    }
)

CACHE_DIR = ".paf"

#: Vendored or generated trees that dominate a monorepo without holding the
#: user's own symbols.  *Indexing* wants a narrower scope than *analysis*.
INDEX_SKIP_DIRS = SKIP_DIRS | frozenset(
    {
        "grok-engine",
        "website",
        "optional-mcps",
        "optional-skills",
        "plugin-catalog",
        "owned",
        "locales",
        "assets",
        "pics",
        "scratch",
        "specs",
        "docker",
        "nix",
        ".paf",
    }
)


@dataclass(frozen=True)
class Symbol:
    """One definition."""

    name: str
    kind: str  # module | class | function | method | const
    path: str
    line: int
    column: int = 0
    scope: str = ""  # enclosing class/function, "" at module level
    signature: str = ""

    @property
    def qualified(self) -> str:
        return f"{self.scope}.{self.name}" if self.scope else self.name

    def wire(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Reference:
    """One use site (resolved on demand, never cached)."""

    name: str
    path: str
    line: int
    column: int = 0

    def wire(self) -> dict:
        return asdict(self)


@dataclass
class CodeGraphIndex:
    """Everything the navigator needs, serialisable as JSON."""

    root: str = ""
    version: int = INDEX_VERSION
    symbols: List[Symbol] = field(default_factory=list)
    #: ``path -> language`` for files that parsed cleanly.
    parsed: Dict[str, str] = field(default_factory=dict)
    #: ``path -> why it was skipped`` (syntax error, too large, …).
    skipped: Dict[str, str] = field(default_factory=dict)
    #: ``path -> "mtime_ns:size"`` — what a rebuild compares to skip unchanged
    #: files.  This is the cheap stand-in for a filesystem watcher: a full
    #: ``xai-fsnotify`` stream needs a daemon, a stat per file does not.
    fingerprint: Dict[str, str] = field(default_factory=dict)
    #: ``time.time()`` of the build, for cache-age diagnostics.
    built_at: float = 0.0

    # -- serialisation ---------------------------------------------------
    def to_dict(self) -> dict:
        return {
            "root": self.root,
            "version": self.version,
            "symbols": [symbol.wire() for symbol in self.symbols],
            "parsed": dict(self.parsed),
            "skipped": dict(self.skipped),
            "fingerprint": dict(self.fingerprint),
            "built_at": self.built_at,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "CodeGraphIndex":
        return cls(
            root=str(data.get("root") or ""),
            version=int(data.get("version") or 0),
            symbols=[Symbol(**item) for item in data.get("symbols") or []],
            parsed={str(key): str(value) for key, value in (data.get("parsed") or {}).items()},
            skipped={str(key): str(value) for key, value in (data.get("skipped") or {}).items()},
            fingerprint={str(key): str(value) for key, value in (data.get("fingerprint") or {}).items()},
            built_at=float(data.get("built_at") or 0.0),
        )

    # -- lookups ---------------------------------------------------------
    def by_name(self, name: str) -> List[Symbol]:
        return [symbol for symbol in self.symbols if symbol.name == name]

    def by_qualified(self, qualified: str) -> List[Symbol]:
        return [symbol for symbol in self.symbols if symbol.qualified == qualified]

    def symbols_in(self, path: str) -> List[Symbol]:
        return [symbol for symbol in self.symbols if symbol.path == path]

    def __len__(self) -> int:
        return len(self.symbols)


# ---------------------------------------------------------------------------
# builders
# ---------------------------------------------------------------------------

_CLASS_KINDS = {"class", "interface", "struct", "trait", "enum", "impl", "module"}

_DEF_PATTERNS: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    (
        "class",
        re.compile(
            r"^\s*(?:export\s+)?(?:public\s+|private\s+|protected\s+)?"
            r"(?:abstract\s+|final\s+)?class\s+([A-Za-z_$][\w$]*)"
        ),
    ),
    ("interface", re.compile(r"^\s*(?:export\s+)?interface\s+([A-Za-z_$][\w$]*)")),
    ("struct", re.compile(r"^\s*(?:pub\s+)?struct\s+([A-Za-z_]\w*)")),
    ("trait", re.compile(r"^\s*(?:pub\s+)?trait\s+([A-Za-z_]\w*)")),
    ("enum", re.compile(r"^\s*(?:pub\s+)?enum\s+([A-Za-z_]\w*)")),
    ("impl", re.compile(r"^\s*impl(?:<[^>]*>)?\s+(?:[\w:<>]+\s+for\s+)?([A-Za-z_]\w*)")),
    ("function", re.compile(r"^\s*(?:export\s+)?(?:async\s+)?function\s+([A-Za-z_$][\w$]*)")),
    ("function", re.compile(r"^\s*(?:pub\s+)?(?:async\s+)?fn\s+([A-Za-z_]\w*)")),
    ("function", re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?([A-Za-z_]\w*)")),
    ("const", re.compile(r"^\s*(?:export\s+)?(?:pub\s+)?(?:const|static|let)\s+([A-Za-z_$][\w$]*)")),
)


def _symbol_from_node(
    name: Optional[str], kind: str, path: str, line: int, column: int, scope: str, signature: str
) -> Optional[Symbol]:
    if not name:
        return None
    return Symbol(
        name=name, kind=kind, path=path, line=line, column=column, scope=scope, signature=signature
    )


def _index_python(path: Path, relative: str) -> List[Symbol]:
    """Real parse: every class/function/method, with its enclosing scope."""
    tree = ast.parse(path.read_text(encoding="utf-8", errors="replace"), filename=relative)
    symbols: List[Symbol] = []
    scopes: List[str] = []

    def visit(node: ast.AST) -> None:
        symbol: Optional[Symbol] = None
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            name = node.name
            is_method = not isinstance(node, ast.ClassDef) and bool(scopes)
            kind = "class" if isinstance(node, ast.ClassDef) else ("method" if is_method else "function")
            signature = ""
            if kind in {"function", "method"}:
                arguments = [arg.arg for arg in node.args.posonlyargs + node.args.args]
                signature = f"{name}({', '.join(arguments)})"
            symbol = _symbol_from_node(
                name, kind, relative, node.lineno, node.col_offset, scopes[-1] if scopes else "", signature
            )
            if symbol is not None:
                symbols.append(symbol)
                scopes.append(name)

        for child in ast.iter_child_nodes(node):
            visit(child)

        if symbol is not None:
            scopes.pop()

    visit(tree)
    return symbols


def _index_regex(path: Path, relative: str, language: str = "") -> List[Symbol]:
    """Declarations for non-Python sources.

    Prefers the **tree-sitter** backend (``xai-codebase-graph`` parity) and
    falls back to :mod:`engines.CodingEngine.languages` — the hand-written
    scanner — when no grammar is installed.  Both return the same
    :class:`~engines.CodingEngine.languages.SymbolHit`, so the caller never
    branches on which one answered.
    """
    from engines.CodingEngine import treesitter
    from engines.CodingEngine.languages import extract_symbols

    resolved = language or language_of(relative).value
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    hits = treesitter.extract_symbols(text, resolved)
    if not hits:
        # No grammar (or an empty file): the scanner still gets declarations.
        hits = extract_symbols(text, resolved)

    symbols: List[Symbol] = []
    for hit in hits:
        symbol = _symbol_from_node(
            hit.name, hit.kind, relative, hit.line, hit.column, hit.scope, hit.signature
        )
        if symbol is not None:
            symbols.append(symbol)
    return symbols


class IndexBuilder:
    """Walk a repository and produce a :class:`CodeGraphIndex`."""

    def __init__(self, *, max_files: int = MAX_FILES, exclude: Sequence[str] = ()) -> None:
        self.max_files = max_files
        self.exclude = tuple(exclude)

    def build(
        self, root: str | os.PathLike[str], previous: Optional["CodeGraphIndex"] = None
    ) -> CodeGraphIndex:
        """Index *root*, reusing *previous* for files whose stat is unchanged.

        A rebuild after one edit parses one file, not the repository: the
        fingerprint (mtime + size) is the whole mechanism, so it needs no
        daemon, no watcher and no inotify handle — and it degrades to a full
        build when the cache is missing or belongs to another root.
        """
        import time as _time

        base = Path(root).expanduser().resolve()
        index = CodeGraphIndex(root=str(base), built_at=_time.time())
        seen = 0

        reusable: Dict[str, tuple[str, List[Symbol], str, str]] = {}
        if previous is not None and previous.version == INDEX_VERSION and previous.root == str(base):
            by_path: Dict[str, List[Symbol]] = {}
            for symbol in previous.symbols:
                by_path.setdefault(symbol.path, []).append(symbol)
            for path, fingerprint in previous.fingerprint.items():
                reusable[path] = (
                    fingerprint,
                    by_path.get(path, []),
                    previous.parsed.get(path, ""),
                    previous.skipped.get(path, ""),
                )

        for path in _iter_files(base, exclude=self.exclude):
            seen += 1
            if seen > self.max_files:
                index.skipped["<truncated>"] = f"stopped after {self.max_files} files"
                break

            relative = path.relative_to(base).as_posix()
            language = language_of(relative).value
            if language not in INDEXED_LANGUAGES:
                continue

            try:
                stat = path.stat()
            except OSError as exc:
                index.skipped[relative] = f"{type(exc).__name__}: {exc}"
                continue

            fingerprint = f"{stat.st_mtime_ns}:{stat.st_size}"
            index.fingerprint[relative] = fingerprint

            cached = reusable.get(relative)
            if cached is not None and cached[0] == fingerprint:
                _fp, symbols, cached_language, reason = cached
                index.symbols.extend(symbols)
                if cached_language:
                    index.parsed[relative] = cached_language
                if reason:
                    index.skipped[relative] = reason
                continue

            try:
                if stat.st_size > MAX_FILE_BYTES:
                    index.skipped[relative] = "too large"
                    continue
                symbols = (
                    _index_python(path, relative)
                    if language == "python"
                    else _index_regex(path, relative, language)
                )
            except SyntaxError as exc:
                index.skipped[relative] = f"syntax error: {exc.msg} (line {exc.lineno})"
                continue
            except (OSError, UnicodeError, RecursionError, ValueError) as exc:
                index.skipped[relative] = f"{type(exc).__name__}: {exc}"
                continue

            index.symbols.extend(symbols)
            index.parsed[relative] = language

        return index


def _iter_files(root: Path, *, exclude: Sequence[str] = ()) -> Iterable[Path]:
    """Breadth-first walk, so shallow (usually first-party) files are indexed first."""
    from collections import deque

    excluded = {item.strip("/\\") for item in exclude if item.strip()}
    queue: deque[Path] = deque([root])
    while queue:
        directory = queue.popleft()
        try:
            entries = sorted(directory.iterdir(), key=lambda item: item.name.lower())
        except (OSError, PermissionError):
            continue
        for entry in entries:
            if entry.is_symlink():
                continue
            relative = entry.relative_to(root).as_posix()
            if entry.is_dir():
                if (
                    entry.name not in INDEX_SKIP_DIRS
                    and not entry.name.startswith(".")
                    and relative not in excluded
                ):
                    queue.append(entry)
                continue
            if relative in excluded:
                continue
            yield entry


# ---------------------------------------------------------------------------
# cache
# ---------------------------------------------------------------------------


def get_cache_path(root: str | os.PathLike[str]) -> Path:
    """Index cache path for *root*.

    Under ``<HERMES_HOME>/engines/graphs/`` keyed by the project path, **not**
    inside the project: a coding task must not leave untracked files in the
    user's working tree (``git status`` stayed clean except for the edit itself).
    """
    import hashlib

    base = Path(root).expanduser().resolve()
    digest = hashlib.sha1(str(base).encode("utf-8")).hexdigest()[:16]
    try:
        from hermes_constants import get_hermes_home

        return Path(get_hermes_home()) / "engines" / "graphs" / f"{digest}.json"
    except Exception:  # noqa: BLE001 - no profile home: fall back beside the project
        return base / CACHE_DIR / "graph.json"


def save_index(index: CodeGraphIndex, path: str | os.PathLike[str]) -> Path:
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(index.to_dict(), ensure_ascii=False), encoding="utf-8")
    tmp.replace(target)
    return target


def load_index(path: str | os.PathLike[str]) -> Optional[CodeGraphIndex]:
    """Load a cached index, or ``None`` when absent/stale/unreadable."""
    target = Path(path)
    if not target.is_file():
        return None
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if int(data.get("version") or 0) != INDEX_VERSION:
        return None
    return CodeGraphIndex.from_dict(data)


# ---------------------------------------------------------------------------
# navigator
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DefinitionResult:
    """``goto_definition`` answer.

    ``locations`` is the static index's view (always available).  ``lsp`` holds
    the language server's answer when one is attached — it resolves through
    imports and re-exports, which a text index cannot.  ``source`` says which
    one to trust.
    """

    name: str
    locations: List[Symbol] = field(default_factory=list)
    lsp: List[dict] = field(default_factory=list)
    source: str = "static"

    def wire(self) -> dict:
        return {
            "name": self.name,
            "source": self.source,
            "locations": [item.wire() for item in self.locations],
            "lsp": list(self.lsp),
        }


@dataclass(frozen=True)
class ReferenceResult:
    """``find_references`` answer."""

    name: str
    locations: List[Reference] = field(default_factory=list)
    #: ``True`` when the scan stopped at ``limit`` — the caller should say "more".
    truncated: bool = False
    #: The language server's answer, when one is attached (see ``DefinitionResult``).
    lsp: List[dict] = field(default_factory=list)
    source: str = "static"

    def wire(self) -> dict:
        return {
            "name": self.name,
            "source": self.source,
            "truncated": self.truncated,
            "locations": [item.wire() for item in self.locations],
            "lsp": list(self.lsp),
        }


class Navigator:
    """Queries over a :class:`CodeGraphIndex` (mirrors the Rust navigator).

    ``lsp`` is an optional :class:`~engines.CodingEngine.lsp_nav.LspNavigator`.
    The static index supplies the *position* (it always can: it knows where a
    name is defined), the language server supplies the *resolution* (through
    imports, re-exports and generated stubs).  When the server is silent the
    static answer stands — navigation degrades, it never fails.
    """

    def __init__(self, index: CodeGraphIndex, lsp: Optional[object] = None) -> None:
        self.index = index
        self.lsp = lsp

    # -- definitions -----------------------------------------------------
    def goto_definition(self, name: str) -> DefinitionResult:
        """Definitions of *name* (``Class.method`` also resolves)."""
        if "." in name:
            scope, _, short = name.rpartition(".")
            matches = [symbol for symbol in self.index.by_name(short) if symbol.scope == scope]
        else:
            matches = self.index.by_name(name)
        matches.sort(key=lambda symbol: (symbol.path, symbol.line))
        if matches and self.lsp is not None:
            anchor = matches[0]
            resolved = self._ask_lsp("definition_sync", anchor.path, anchor.line, anchor.column or 1)
            if resolved:
                return DefinitionResult(
                    name=name,
                    locations=matches,
                    lsp=[location.wire() for location in resolved],
                    source="lsp",
                )
        return DefinitionResult(name=name, locations=matches)

    def definition_at(self, path: str, line: int) -> Optional[Symbol]:
        """Innermost symbol enclosing *path*:*line* — "where am I?"."""
        candidates = [
            symbol
            for symbol in self.index.symbols_in(path)
            if symbol.line <= line and symbol.kind not in {"const", "module"}
        ]
        return max(candidates, key=lambda symbol: symbol.line) if candidates else None

    # -- references ------------------------------------------------------
    def find_references(self, name: str, *, limit: int = 200) -> ReferenceResult:
        """Word-boundary references to *name* across the indexed files.

        Definition sites and comment lines are excluded; the scan is bounded by
        ``limit`` and by the indexed file set, so it never walks the whole disk.
        """
        if not name.strip():
            return ReferenceResult(name=name, locations=[])

        base = Path(self.index.root) if self.index.root else None
        if base is None or not base.is_dir():
            return ReferenceResult(name=name, locations=[])

        anchor_symbols = self.index.by_name(name)
        definitions = {(symbol.path, symbol.line) for symbol in anchor_symbols}
        pattern = re.compile(r"(?<![\w$])" + re.escape(name) + r"(?![\w$])")
        found: List[Reference] = []

        for relative, language in self.index.parsed.items():
            path = base / relative
            try:
                if path.stat().st_size > MAX_FILE_BYTES:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            for number, line in enumerate(text.splitlines(), start=1):
                match = pattern.search(line)
                if match is None or (relative, number) in definitions:
                    continue
                if language == "python" and line.lstrip().startswith("#"):
                    continue
                found.append(Reference(name=name, path=relative, line=number, column=match.start()))
                if len(found) >= limit:
                    found.sort(key=lambda reference: (reference.path, reference.line))
                    return self._with_lsp(ReferenceResult(name=name, locations=found, truncated=True), anchor_symbols)
                return self._with_lsp(ReferenceResult(name=name, locations=found), anchor_symbols)

        found.sort(key=lambda reference: (reference.path, reference.line))
        return self._with_lsp(ReferenceResult(name=name, locations=found), anchor_symbols)

    # -- LSP bridge ------------------------------------------------------
    def _with_lsp(self, result: ReferenceResult, anchors: List[Symbol]) -> ReferenceResult:
        """Attach the language server's reference list, when one is attached."""
        if not anchors or self.lsp is None:
            return result
        anchor = anchors[0]
        resolved = self._ask_lsp("references_sync", anchor.path, anchor.line, anchor.column or 1)
        if not resolved:
            return result
        return ReferenceResult(
            name=result.name,
            locations=result.locations,
            truncated=result.truncated,
            lsp=[location.wire() for location in resolved],
            source="lsp",
        )

    def _ask_lsp(self, method: str, path: str, line: int, character: int):
        """Call one navigation method on the attached LSP navigator, or ``None``."""
        ask = getattr(self.lsp, method, None)
        if ask is None:
            return None
        try:
            return ask(path, line, character) or None
        except Exception as exc:  # noqa: BLE001 - navigation degrades, never fails
            logger.debug("LSP %s failed: %s", method, exc)
            return None

    # -- discovery -------------------------------------------------------
    def search(self, query: str, *, limit: int = 50) -> List[Symbol]:
        """Case-insensitive substring search over qualified names."""
        needle = query.lower()
        matches = [symbol for symbol in self.index.symbols if needle in symbol.qualified.lower()]
        matches.sort(key=lambda symbol: (len(symbol.qualified), symbol.path, symbol.line))
        return matches[: max(1, limit)]

    def outline(self, path: str) -> List[Symbol]:
        """Top-level symbols of *path*, in source order."""
        return sorted(
            (symbol for symbol in self.index.symbols_in(path) if not symbol.scope),
            key=lambda symbol: symbol.line,
        )

    def stats(self) -> dict:
        kinds: Dict[str, int] = {}
        for symbol in self.index.symbols:
            kinds[symbol.kind] = kinds.get(symbol.kind, 0) + 1
        return {
            "files_parsed": len(self.index.parsed),
            "files_skipped": len(self.index.skipped),
            "symbols": len(self.index.symbols),
            "kinds": dict(sorted(kinds.items(), key=lambda item: -item[1])),
        }


def build_navigator(
    root: str | os.PathLike[str],
    *,
    use_cache: bool = True,
    exclude: Sequence[str] = (),
    lsp: Optional[object] = None
) -> Tuple[Navigator, bool]:
    """Build (or load) an index for *root*; returns ``(navigator, from_cache)``."""
    base = Path(root).expanduser()
    if not str(root).strip() or not base.is_dir():
        return (
            Navigator(CodeGraphIndex(root=str(root), skipped={"<root>": "not a directory"}), lsp=lsp),
            False,
        )

    cache = get_cache_path(base)
    cached = load_index(cache) if use_cache else None

    index = IndexBuilder(exclude=exclude).build(base, previous=cached)
    # A stale cache is not a hit: the caller must be able to tell "we re-parsed
    # one file" from "we re-parsed everything".
    from_cache = cached is not None and cached.fingerprint == index.fingerprint

    if use_cache and not from_cache:
        try:
            save_index(index, cache)
        except OSError:
            pass  # a read-only checkout still gets a working, uncached navigator
    return Navigator(index, lsp=lsp), from_cache


__all__ = [
    "CACHE_DIR",
    "CodeGraphIndex",
    "DefinitionResult",
    "INDEXED_LANGUAGES",
    "INDEX_VERSION",
    "IndexBuilder",
    "MAX_FILES",
    "Navigator",
    "Reference",
    "ReferenceResult",
    "Symbol",
    "build_navigator",
    "get_cache_path",
    "load_index",
    "save_index",
]
