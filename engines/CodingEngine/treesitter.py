"""tree-sitter backend for the code graph (full parity with ``xai-codebase-graph``).

Grok Build's ``xai-codebase-graph`` parses with **tree-sitter** (``tree-sitter``
+ ``tree-sitter-rust/typescript/python/go/javascript``).  :mod:`languages` is a
hand-written scanner that approximates it; this module is the real thing, used
whenever the packages are importable.

Why optional rather than required: the engine is meant to run as independent
code with a stdlib-only footprint.  A missing grammar must degrade to the
scanner, never crash an index — so every entry point here answers "can I?" and
the caller decides.

What tree-sitter buys over the scanner:

* **Real nesting.**  A method inside a class inside a function is three levels
  deep; the scanner guesses from braces and indentation.
* **No false positives.**  ``def`` in a docstring, a macro body or a template
  literal is not a node at all.
* **Decorators / attributes / generics** are part of the node, so the signature
  is the declaration rather than the raw line.
"""

from __future__ import annotations

import logging
from typing import Dict, List, Optional, Tuple

from engines.CodingEngine.languages import SymbolHit

logger = logging.getLogger(__name__)

#: Language name → (import module, language factory attribute).
_GRAMMAR_MODULES: Dict[str, str] = {
    "python": "tree_sitter_python",
    "javascript": "tree_sitter_javascript",
    "typescript": "tree_sitter_typescript",
    "go": "tree_sitter_go",
    "rust": "tree_sitter_rust",
}

#: Factory name per language.  ``tree-sitter-typescript`` exposes
#: ``language_typescript`` / ``language_tsx`` instead of the usual
#: ``language`` — every other package follows the plain form.
_FACTORY_NAMES: Dict[str, str] = {
    "typescript": "language_typescript",
    "tsx": "language_tsx",
}

#: node.type → our symbol kind.
_KIND_BY_NODE: Dict[str, str] = {
    # python
    "class_definition": "class",
    "function_definition": "function",
    # javascript / typescript
    "class_declaration": "class",
    "function_declaration": "function",
    "generator_function_declaration": "function",
    "method_definition": "method",
    "interface_declaration": "interface",
    "type_alias_declaration": "type",
    "enum_declaration": "enum",
    "abstract_class_declaration": "class",
    # go — ``type_spec`` is refined below from its ``type`` child
    "function_declaration": "function",
    "method_declaration": "method",
    "type_spec": "type",
    "type_alias": "type",
    # rust
    "function_item": "function",
    "struct_item": "struct",
    "enum_item": "enum",
    "trait_item": "trait",
    "impl_item": "impl",
    "mod_item": "module",
    # c / c++
    "struct_specifier": "struct",
    "class_specifier": "class",
    "enum_specifier": "enum",
    "namespace_definition": "namespace",
}

#: Kinds that enclose their members (scope stack).
_SCOPE_KINDS = frozenset(
    {"class", "interface", "struct", "trait", "impl", "module", "enum", "namespace", "object", "protocol"}
)

#: Field name that holds a declaration's own name, in priority order.
_NAME_FIELDS = ("name", "type", "declarator")

_parsers: Dict[str, object] = {}
_unavailable: Dict[str, str] = {}


def _load_language(language: str):
    """Import a grammar and return its ``Language``, or ``None``."""
    module_name = _GRAMMAR_MODULES.get(language)
    if module_name is None:
        return None
    try:
        import importlib

        grammar = importlib.import_module(module_name)
        from tree_sitter import Language

        factory = getattr(grammar, _FACTORY_NAMES.get(language, "language"), None)
        if factory is None:
            return None
        raw = factory()
        # tree-sitter >= 0.22 wraps; older returns a capsule.
        return raw if isinstance(raw, Language) else Language(raw)
    except Exception as exc:  # noqa: BLE001 - optional dependency
        _unavailable[language] = f"{type(exc).__name__}: {exc}"
        return None


def _parser_for(language: str):
    """Cached ``Parser`` for *language*, or ``None`` when the grammar is absent."""
    if language in _parsers:
        return _parsers[language]
    lang = _load_language(language)
    if lang is None:
        return None
    try:
        from tree_sitter import Parser

        parser = Parser(lang)
    except Exception as exc:  # noqa: BLE001 - optional dependency
        _unavailable[language] = f"{type(exc).__name__}: {exc}"
        return None
    _parsers[language] = parser
    return parser


def available(language: str) -> bool:
    """True when a real parser exists for *language*."""
    return _parser_for(language) is not None


def unavailable_reason(language: str) -> str:
    """Why *language* has no parser — empty when it does."""
    if available(language):
        return ""
    return _unavailable.get(language) or "no tree-sitter grammar installed"


def _name_of(node) -> Optional[str]:
    """The declaration's own identifier, following Go/Rust naming fields."""
    for field_name in _NAME_FIELDS:
        child = node.child_by_field_name(field_name)
        if child is not None and child.text:
            return child.text.decode("utf-8", errors="replace")
    return None


def _is_definition(node) -> bool:
    return node.type in _KIND_BY_NODE


#: Go declares ``type Foo struct`` as one ``type_spec`` node; the kind lives in
#: its ``type`` child, not in the node name.
_GO_TYPE_KINDS: Dict[str, str] = {
    "struct_type": "struct",
    "interface_type": "interface",
    "function_type": "type",
    "map_type": "type",
    "slice_type": "type",
}


def _kind_of(node, scope_kinds: List[str]) -> str:
    if node.type == "type_spec":
        inner = node.child_by_field_name("type")
        return _GO_TYPE_KINDS.get(getattr(inner, "type", ""), "type")
    kind = _KIND_BY_NODE.get(node.type, "")
    # A function inside a class is a method, whatever the grammar calls it.
    if kind == "function" and any(kind_ in {"class", "interface", "struct", "impl"} for kind_ in scope_kinds):
        return "method"
    return kind


def _signature(node, source: bytes) -> str:
    """First line of the declaration, trimmed — what a reviewer scans."""
    text = source[node.start_byte : node.end_byte].decode("utf-8", errors="replace")
    return text.splitlines()[0].strip()[:160] if text else ""


def extract_symbols(text: str, language: str) -> List[SymbolHit]:
    """Parse *text* and return every declaration with its nesting scope.

    Returns ``[]`` when no grammar is installed — callers fall back to
    :func:`engines.CodingEngine.languages.extract_symbols`.
    """
    parser = _parser_for(language)
    if parser is None:
        return []

    source = text.encode("utf-8")
    try:
        tree = parser.parse(source)
    except Exception as exc:  # noqa: BLE001 - a broken file must not fail an index
        logger.debug("tree-sitter parse failed for %s: %s", language, exc)
        return []

    hits: List[SymbolHit] = []
    stack: List[Tuple[str, str]] = []  # (kind, name)

    def scope_name() -> str:
        return stack[-1][1] if stack else ""

    def walk(node) -> None:
        if _is_definition(node):
            name = _name_of(node)
            if name:
                kind = _kind_of(node, [kind_ for kind_, _ in stack])
                hits.append(
                    SymbolHit(
                        name=name,
                        kind=kind,
                        line=node.start_point[0] + 1,
                        column=node.start_point[1],
                        scope=scope_name(),
                        signature=_signature(node, source),
                    )
                )
                enclosed = kind in _SCOPE_KINDS
                if enclosed:
                    stack.append((kind, name))
                for child in node.children:
                    walk(child)
                if enclosed:
                    stack.pop()
                return
        for child in node.children:
            walk(child)

    walk(tree.root_node)
    return hits


__all__ = ["available", "extract_symbols", "unavailable_reason"]
