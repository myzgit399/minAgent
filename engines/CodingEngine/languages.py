"""Multi-language symbol extraction for the code graph (PAF §7.1 A).

Grok Build indexes with tree-sitter.  tree-sitter is not a dependency here (it
needs a compiled grammar per language), so this module *hand-writes* the two
things a grammar buys you:

1. **Comment and string masking.**  ``def`` inside a docstring, ``class`` inside
   a template literal and ``fn`` inside a block comment are not definitions.
   :func:`mask_source` blanks them while preserving every character offset, so a
   match still maps to the right line and column.
2. **Brace- (or indent-) aware scope.**  A method belongs to its class, and the
   scope must unwind when the block closes — a single sticky ``scope`` variable
   attributes every later function to the last class it saw.

That is a real parser for the constructs an index needs (declarations and their
nesting) and a text scanner for everything else.  It is not a full AST: no
types, no generics resolution, no macros.  Neither is Grok's regex fallback.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple


@dataclass(frozen=True)
class SymbolHit:
    """One declaration found by the scanner."""

    name: str
    kind: str
    line: int
    column: int
    scope: str = ""
    signature: str = ""


# ---------------------------------------------------------------------------
# masking
# ---------------------------------------------------------------------------

#: Comment syntax per language family.  ``None`` block pair means line-only.
_COMMENTS: Dict[str, Tuple[Tuple[str, ...], Optional[Tuple[str, str]]]] = {
    "python": (("#",), None),
    "ruby": (("#",), None),
    "php": (("//", "#"), ("/*", "*/")),
    "go": (("//",), ("/*", "*/")),
    "rust": (("//",), ("/*", "*/")),
    "c": (("//",), ("/*", "*/")),
    "cpp": (("//",), ("/*", "*/")),
    "javascript": (("//",), ("/*", "*/")),
    "typescript": (("//",), ("/*", "*/")),
    "java": (("//",), ("/*", "*/")),
    "csharp": (("//",), ("/*", "*/")),
    "kotlin": (("//",), ("/*", "*/")),
    "swift": (("//",), ("/*", "*/")),
    "scala": (("//",), ("/*", "*/")),
}

#: Languages whose block structure is indentation, not braces.
_INDENT_SCOPED = frozenset({"ruby"})

#: Quote characters that open a string.  ``"`` also covers ``"""``/``'''``
#: because the scanner closes on the same character.
_QUOTES = ('"', "'", "`")


def mask_source(text: str, language: str) -> str:
    """Blank comments and string bodies, keeping every offset and newline.

    A blanked region becomes spaces (newlines are preserved), so ``len`` and
    line numbers are unchanged and ``re`` matches can be mapped straight back.
    An unterminated string ends at the line break — a stray quote must not eat
    the rest of the file.
    """
    line_comments, block_comment = _COMMENTS.get(language, (("//",), None))
    out = list(text)
    index = 0
    length = len(text)

    def blank(start: int, stop: int) -> None:
        for position in range(start, min(stop, length)):
            if out[position] not in "\r\n":
                out[position] = " "

    while index < length:
        char = text[index]

        if char == "\n":
            index += 1
            continue

        # line comment
        matched = next((marker for marker in line_comments if text.startswith(marker, index)), None)
        if matched is not None:
            stop = text.find("\n", index)
            stop = length if stop == -1 else stop
            blank(index, stop)
            index = stop
            continue

        # block comment
        if block_comment is not None and text.startswith(block_comment[0], index):
            stop = text.find(block_comment[1], index + len(block_comment[0]))
            stop = length if stop == -1 else stop + len(block_comment[1])
            blank(index, stop)
            index = stop
            continue

        # string literal
        if char in _QUOTES:
            quote = char
            cursor = index + 1
            while cursor < length:
                if text[cursor] == "\\":
                    cursor += 2
                    continue
                if text[cursor] == quote:
                    cursor += 1
                    break
                if text[cursor] == "\n":
                    break  # unterminated: stop at the line break
                cursor += 1
            blank(index + 1, cursor - 1)
            index = cursor
            continue

        index += 1

    return "".join(out)


# ---------------------------------------------------------------------------
# declaration patterns
# ---------------------------------------------------------------------------

#: Tokens that can never be a declared name in any supported language.
#: Deliberately short: ``new``, ``match``, ``case`` and ``delete`` are ordinary
#: method names in Rust/Java/Kotlin, and filtering them silently dropped real
#: symbols.  The declaration patterns already require a keyword prefix, so this
#: list only guards the loose method patterns.
_NON_NAMES = frozenset(
    {
        "if", "for", "while", "switch", "catch", "return", "else", "elif",
        "do", "try", "throw", "sizeof",
    }
)

_MODIFIERS = (
    r"(?:public|private|protected|internal|static|final|abstract|override|virtual|"
    r"async|export|default|sealed|open|suspend|inline|operator|partial|const|readonly|mut)"
)


def _pattern(*parts: str) -> "re.Pattern[str]":
    return re.compile(r"^\s*" + "".join(parts))


_SPECS: Dict[str, Tuple[Tuple[str, "re.Pattern[str]"], ...]] = {
    "javascript": (
        ("class", _pattern(r"(?:export\s+)?(?:default\s+)?class\s+([A-Za-z_$][\w$]*)")),
        ("function", _pattern(r"(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)")),
        ("function", _pattern(r"(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:function|\()")),
        ("method", _pattern(
            r"(?:public\s+|private\s+|protected\s+|static\s+|async\s+|readonly\s+|override\s+|"
            r"get\s+|set\s+)*([A-Za-z_$][\w$]*)\s*\([^()]*\)\s*(?::\s*[^{]+)?\{\s*\}?\s*$")),
    ),
    "typescript": (
        ("class", _pattern(r"(?:export\s+)?(?:default\s+)?(?:abstract\s+)?class\s+([A-Za-z_$][\w$]*)")),
        ("interface", _pattern(r"(?:export\s+)?interface\s+([A-Za-z_$][\w$]*)")),
        ("type", _pattern(r"(?:export\s+)?type\s+([A-Za-z_$][\w$]*)\s*=")),
        ("enum", _pattern(r"(?:export\s+)?(?:const\s+)?enum\s+([A-Za-z_$][\w$]*)")),
        ("function", _pattern(r"(?:export\s+)?(?:default\s+)?(?:async\s+)?function\s*\*?\s*([A-Za-z_$][\w$]*)")),
        ("function", _pattern(r"(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(?:async\s*)?(?:function|\()")),
        ("method", _pattern(
            r"(?:public\s+|private\s+|protected\s+|static\s+|async\s+|readonly\s+|override\s+|"
            r"get\s+|set\s+)*([A-Za-z_$][\w$]*)\s*\([^()]*\)\s*(?::\s*[^{]+)?\{\s*\}?\s*$")),
    ),
    "go": (
        ("function", _pattern(r"func\s+([A-Za-z_]\w*)\s*\(")),
        ("method", _pattern(r"func\s*\([^)]*\)\s*([A-Za-z_]\w*)\s*\(")),
        ("struct", _pattern(r"type\s+([A-Za-z_]\w*)\s+struct\b")),
        ("interface", _pattern(r"type\s+([A-Za-z_]\w*)\s+interface\b")),
        ("type", _pattern(r"type\s+([A-Za-z_]\w*)\s+")),
    ),
    "rust": (
        ("function", _pattern(r"(?:pub(?:\([^)]*\))?\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?fn\s+([A-Za-z_]\w*)")),
        ("struct", _pattern(r"(?:pub(?:\([^)]*\))?\s+)?struct\s+([A-Za-z_]\w*)")),
        ("enum", _pattern(r"(?:pub(?:\([^)]*\))?\s+)?enum\s+([A-Za-z_]\w*)")),
        ("trait", _pattern(r"(?:pub(?:\([^)]*\))?\s+)?(?:unsafe\s+)?trait\s+([A-Za-z_]\w*)")),
        ("impl", _pattern(r"impl(?:<[^>]*>)?\s+(?:[\w:<>]+\s+for\s+)?([A-Za-z_]\w*)")),
        ("module", _pattern(r"(?:pub(?:\([^)]*\))?\s+)?mod\s+([A-Za-z_]\w*)")),
    ),
    "java": (
        ("class", _pattern(rf"(?:{_MODIFIERS}\s+)*(?:class|record)\s+([A-Za-z_$][\w$]*)")),
        ("interface", _pattern(rf"(?:{_MODIFIERS}\s+)*interface\s+([A-Za-z_$][\w$]*)")),
        ("enum", _pattern(rf"(?:{_MODIFIERS}\s+)*enum\s+([A-Za-z_$][\w$]*)")),
        ("method", _pattern(rf"(?:{_MODIFIERS}\s+)*[\w<>\[\],.? ]+\s+([A-Za-z_$][\w$]*)\s*\([^;]*$")),
    ),
    "csharp": (
        ("class", _pattern(rf"(?:{_MODIFIERS}\s+)*class\s+([A-Za-z_]\w*)")),
        ("interface", _pattern(rf"(?:{_MODIFIERS}\s+)*interface\s+([A-Za-z_]\w*)")),
        ("struct", _pattern(rf"(?:{_MODIFIERS}\s+)*struct\s+([A-Za-z_]\w*)")),
        ("enum", _pattern(rf"(?:{_MODIFIERS}\s+)*enum\s+([A-Za-z_]\w*)")),
        ("method", _pattern(rf"(?:{_MODIFIERS}\s+)*[\w<>\[\],.? ]+\s+([A-Za-z_]\w*)\s*\([^;]*$")),
    ),
    "kotlin": (
        ("class", _pattern(rf"(?:{_MODIFIERS}\s+)*(?:data\s+|sealed\s+|open\s+)?class\s+([A-Za-z_]\w*)")),
        ("interface", _pattern(rf"(?:{_MODIFIERS}\s+)*interface\s+([A-Za-z_]\w*)")),
        ("function", _pattern(rf"(?:{_MODIFIERS}\s+)*fun\s+(?:<[^>]*>\s*)?(?:[\w.]+\.)?([A-Za-z_]\w*)\s*\(")),
        ("type", _pattern(rf"(?:{_MODIFIERS}\s+)*(?:typealias|object)\s+([A-Za-z_]\w*)")),
    ),
    "swift": (
        ("class", _pattern(rf"(?:{_MODIFIERS}\s+)*class\s+([A-Za-z_]\w*)")),
        ("struct", _pattern(rf"(?:{_MODIFIERS}\s+)*struct\s+([A-Za-z_]\w*)")),
        ("enum", _pattern(rf"(?:{_MODIFIERS}\s+)*enum\s+([A-Za-z_]\w*)")),
        ("protocol", _pattern(rf"(?:{_MODIFIERS}\s+)*protocol\s+([A-Za-z_]\w*)")),
        ("function", _pattern(rf"(?:{_MODIFIERS}\s+)*func\s+([A-Za-z_]\w*)")),
    ),
    "scala": (
        ("class", _pattern(rf"(?:{_MODIFIERS}\s+)*(?:case\s+)?class\s+([A-Za-z_]\w*)")),
        ("trait", _pattern(rf"(?:{_MODIFIERS}\s+)*trait\s+([A-Za-z_]\w*)")),
        ("object", _pattern(rf"(?:{_MODIFIERS}\s+)*(?:case\s+)?object\s+([A-Za-z_]\w*)")),
        ("function", _pattern(rf"(?:{_MODIFIERS}\s+)*def\s+([A-Za-z_]\w*)")),
    ),
    "ruby": (
        ("class", _pattern(r"class\s+([A-Za-z_]\w*)")),
        ("module", _pattern(r"module\s+([A-Za-z_]\w*)")),
        ("function", _pattern(r"def\s+(?:self\.)?([A-Za-z_]\w*[?!=]?)")),
    ),
    "php": (
        ("class", _pattern(rf"(?:{_MODIFIERS}\s+)*class\s+([A-Za-z_]\w*)")),
        ("interface", _pattern(rf"(?:{_MODIFIERS}\s+)*interface\s+([A-Za-z_]\w*)")),
        ("trait", _pattern(rf"(?:{_MODIFIERS}\s+)*trait\s+([A-Za-z_]\w*)")),
        ("function", _pattern(rf"(?:{_MODIFIERS}\s+)*function\s+&?([A-Za-z_]\w*)")),
    ),
    "c": (
        ("struct", _pattern(r"struct\s+([A-Za-z_]\w*)\s*\{?")),
        ("enum", _pattern(r"enum\s+([A-Za-z_]\w*)\s*\{?")),
        ("function", _pattern(r"^(?:[A-Za-z_][\w\s*]*\s+)+([A-Za-z_]\w*)\s*\([^;]*$")),
    ),
    "cpp": (
        ("class", _pattern(rf"(?:{_MODIFIERS}\s+)*class\s+([A-Za-z_]\w*)")),
        ("struct", _pattern(rf"(?:{_MODIFIERS}\s+)*struct\s+([A-Za-z_]\w*)")),
        ("namespace", _pattern(r"namespace\s+([A-Za-z_]\w*)")),
        ("enum", _pattern(rf"(?:{_MODIFIERS}\s+)*enum\s+(?:class\s+)?([A-Za-z_]\w*)")),
    ),
}

#: Kinds that open a nested scope.
_SCOPE_KINDS = frozenset(
    {"class", "interface", "struct", "trait", "impl", "module", "enum", "namespace", "object", "protocol", "type"}
)


def _scope_kind(kind: str) -> str:
    return kind


def extract_symbols(text: str, language: str) -> List[SymbolHit]:
    """Declarations in *text*, with brace- or indent-scoped nesting."""
    specs = _SPECS.get(language)
    if not specs:
        return []
    masked = mask_source(text, language)
    lines = masked.splitlines()
    indent_scoped = language in _INDENT_SCOPED

    hits: List[SymbolHit] = []
    # (depth at which the scope was opened, name)
    stack: List[Tuple[int, str]] = []
    depth = 0
    indent_stack: List[Tuple[int, str]] = []

    for number, line in enumerate(lines, start=1):
        stripped = line.strip()
        indent = len(line) - len(line.lstrip())

        if indent_scoped:
            while indent_stack and indent <= indent_stack[-1][0] and stripped:
                indent_stack.pop()
            scope = indent_stack[-1][1] if indent_stack else ""
        else:
            while stack and depth < stack[-1][0]:
                stack.pop()
            scope = stack[-1][1] if stack else ""

        for kind, pattern in specs:
            match = pattern.match(line)
            if not match:
                continue
            name = match.group(1)
            if not name or name in _NON_NAMES:
                continue
            hits.append(
                SymbolHit(
                    name=name,
                    kind=_scope_kind(kind),
                    line=number,
                    column=match.start(1),
                    scope=scope,
                    signature=stripped[:160],
                )
            )
            if kind in _SCOPE_KINDS:
                if indent_scoped:
                    indent_stack.append((indent, name))
                else:
                    stack.append((depth + 1, name))
            break

        if not indent_scoped:
            opens = line.count("{")
            closes = line.count("}")
            depth += opens - closes
            while stack and depth < stack[-1][0]:
                stack.pop()

    return hits


__all__ = ["SymbolHit", "extract_symbols", "mask_source"]
