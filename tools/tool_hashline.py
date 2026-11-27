"""Content-hash anchored line editing — native port of grok build's ``grok_build_hashline``.

Why this exists next to ``patch``/``fuzzy_match``: the 9-strategy fuzzy chain in
``tools/fuzzy_match.py`` locates text by *content similarity*; it has no notion of a
stable per-line identity and no bounded recovery when the model's line number drifts.
Hashline gives each line a compact, whitespace-normalized content fingerprint
(``LINE:HASH``, e.g. ``22:rsj``) so an edit can name the line it intends to change,
detect a stale anchor, and recover the line's new position within a bounded radius —
rejecting an ambiguous match instead of guessing.

Ported verbatim from ``xai-grok-tools/src/util/hash.rs`` and
``xai-grok-tools/src/implementations/grok_build_hashline/scheme.rs``:

* FNV-1a 32-bit, offset basis 2166136261, prime 16777619, wrapping arithmetic.
* ``line_hash``: trim + collapse internal ASCII whitespace runs to one space.
* ``encode_hash``: one lowercase letter per byte-lane ``(hash >> 8i) % 26``.
* ``find_shifted``: scan ``[line-radius, line+radius]``, skip the original index,
  require exactly one candidate (ambiguity is an error).

No ``shell=True`` anywhere: edits are pure Python string surgery plus an atomic
file replace. The file's original newline sequence (LF / CRLF / CR) and BOM are
preserved byte-for-byte.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from tools.registry import registry, tool_error

# Mirrors util/hash.rs.
_FNV_OFFSET = 2_166_136_261
_FNV_PRIME = 16_777_619
_U32 = 0xFFFFFFFF
_ASCII_WS = frozenset(b" \t\n\r\x0b\x0c")
DEFAULT_HASH_LEN = 3
DEFAULT_SEARCH_RADIUS = 15
_HASH_ALPHABET = frozenset("abcdefghijklmnopqrstuvwxyz")


def fnv1a_32(data: bytes) -> int:
    """FNV-1a 32-bit of raw bytes (u32 wrapping)."""
    h = _FNV_OFFSET
    for byte in data:
        h ^= byte
        h = (h * _FNV_PRIME) & _U32
    return h


def line_hash(line: str) -> int:
    """Whitespace-normalized line fingerprint: trim + collapse internal runs."""
    h = _FNV_OFFSET
    prev_ws = False
    for byte in line.strip().encode("utf-8"):
        if byte in _ASCII_WS:
            if not prev_ws:
                h ^= ord(" ")
                h = (h * _FNV_PRIME) & _U32
                prev_ws = True
        else:
            h ^= byte
            h = (h * _FNV_PRIME) & _U32
            prev_ws = False
    return h


def encode_hash(value: int, length: int = DEFAULT_HASH_LEN) -> str:
    """Encode a u32 as ``length`` lowercase letters, one per byte lane."""
    if not 1 <= length <= 4:
        raise ValueError("encode_hash: length must be 1..4")
    return "".join(chr(((value >> (i * 8)) % 26) + ord("a")) for i in range(length))


def anchor_for(line: str, line_no: int, length: int = DEFAULT_HASH_LEN) -> str:
    """Render the ``LINE:HASH`` anchor for a single line (1-based ``line_no``)."""
    return f"{line_no}:{encode_hash(line_hash(line), length)}"


@dataclass(frozen=True)
class ParsedAnchor:
    """A parsed ``LINE:HASH`` (or ``LINE:HASH:CTX``) anchor."""

    line: int
    local: str
    context: Optional[str] = None

    @classmethod
    def parse(cls, text: str) -> Optional["ParsedAnchor"]:
        parts = str(text).strip().split(":")
        if len(parts) not in (2, 3) or not parts[0] or not parts[1]:
            return None
        try:
            line = int(parts[0])
        except ValueError:
            return None
        if line <= 0:
            return None
        local = parts[1]
        ctx = parts[2] if len(parts) == 3 else None
        if any(c not in _HASH_ALPHABET for c in local):
            return None
        if ctx is not None and (not ctx or any(c not in _HASH_ALPHABET for c in ctx)):
            return None
        return cls(line=line, local=local, context=ctx)

    def render(self) -> str:
        suffix = self.local if self.context is None else f"{self.local}:{self.context}"
        return f"{self.line}:{suffix}"


@dataclass(frozen=True)
class Resolution:
    """Where an anchor resolved to, and how."""

    index: int  # 0-based
    exact: bool  # True when the declared line matched directly, False when shifted


@dataclass(frozen=True)
class ShiftResult:
    """Bounded anchor recovery outcome."""

    status: str  # "found" | "ambiguous" | "not_found"
    new_line: Optional[int] = None
    candidates: tuple[int, ...] = ()


def find_shifted(
    anchor: ParsedAnchor,
    lines: list[str],
    search_radius: int = DEFAULT_SEARCH_RADIUS,
    hash_len: int = DEFAULT_HASH_LEN,
) -> ShiftResult:
    """Find the unique line near ``anchor.line`` whose hash matches.

    Skips the declared line (the caller already found it stale). Ambiguous
    matches are reported, never guessed at — same contract as grok's
    ``find_shifted_generic``.
    """
    orig_idx = anchor.line - 1
    start = max(0, orig_idx - search_radius)
    end = min(len(lines), orig_idx + search_radius + 1)
    candidates: list[int] = []
    for idx in range(start, end):
        if idx == orig_idx:
            continue
        if encode_hash(line_hash(lines[idx]), hash_len) != anchor.local:
            continue
        candidates.append(idx + 1)
    if not candidates:
        return ShiftResult("not_found")
    if len(candidates) > 1:
        return ShiftResult("ambiguous", candidates=tuple(candidates))
    return ShiftResult("found", new_line=candidates[0])


def resolve_anchor(
    anchor: ParsedAnchor,
    lines: list[str],
    search_radius: int = DEFAULT_SEARCH_RADIUS,
    hash_len: int = DEFAULT_HASH_LEN,
) -> Resolution:
    """Resolve an anchor to a 0-based line index, using drift recovery if needed.

    Raises ``ValueError`` with a descriptive message on stale / out-of-range /
    ambiguous anchors so the tool can return a precise error to the model.
    """
    idx = anchor.line - 1
    if idx < len(lines) and encode_hash(line_hash(lines[idx]), hash_len) == anchor.local:
        return Resolution(idx, True)
    shifted = find_shifted(anchor, lines, search_radius=search_radius, hash_len=hash_len)
    if shifted.status == "found":
        return Resolution(shifted.new_line - 1, False)  # type: ignore[operator]
    if shifted.status == "ambiguous":
        raise ValueError(
            f"anchor {anchor.render()} is ambiguous: lines {list(shifted.candidates)} "
            f"all match hash {anchor.local!r}; provide a more specific anchor or retry"
        )
    if idx >= len(lines):
        raise ValueError(
            f"anchor {anchor.render()} is out of range (file has {len(lines)} lines) "
            f"and no matching line was found within ±{search_radius}"
        )
    raise ValueError(
        f"anchor {anchor.render()} is stale: line {anchor.line} now reads "
        f"{lines[idx]!r} (hash {encode_hash(line_hash(lines[idx]), hash_len)!r}); "
        f"no unique match within ±{search_radius}"
    )


def split_file_lines(content: str) -> tuple[list[str], str, bool]:
    """Split content into logical lines; return ``(lines, newline, has_bom)``.

    A trailing newline yields a trailing empty line (mirrors grok's
    ``split_lines`` 1-based convention) so re-joining is lossless.
    """
    bom = content.startswith("\ufeff")
    body = content[1:] if bom else content
    newline = "\r\n" if "\r\n" in body else ("\r" if "\r" in body else "\n")
    normalized = body.replace("\r\n", "\n").replace("\r", "\n")
    lines = normalized.split("\n")
    return lines, newline, bom


def join_file_lines(lines: list[str], newline: str, bom: bool) -> str:
    """Inverse of :func:`split_file_lines`."""
    return ("\ufeff" if bom else "") + newline.join(lines)


def _read_text(path: Path) -> str:
    return path.read_bytes().decode("utf-8")


def _atomic_write(path: Path, text: str) -> None:
    """Write via same-directory temp file + ``os.replace`` (no partial writes)."""
    tmp = path.with_name(f".{path.name}.hashline-{os.getpid()}.tmp")
    try:
        tmp.write_bytes(text.encode("utf-8"))
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def hashline_anchors(path: str, radius: Optional[int] = None, hash_len: int = DEFAULT_HASH_LEN) -> str:
    """Read-only: render ``LINE:HASH → content`` for every line of a file."""
    try:
        target = Path(path).expanduser()
        content = _read_text(target)
    except Exception as exc:
        return tool_error(f"hashline_anchors: cannot read {path!r}: {exc}")
    lines, _nl, _bom = split_file_lines(content)
    out = [f"{anchor_for(line, i + 1, hash_len)} → {line}" for i, line in enumerate(lines)]
    if radius is not None:
        out.append(f"# search radius: {radius}")
    return json.dumps({"path": str(target), "line_count": len(lines), "anchors": out}, ensure_ascii=False)


def hashline_edit(
    path: str,
    edits: list[dict[str, Any]],
    dry_run: bool = False,
    search_radius: int = DEFAULT_SEARCH_RADIUS,
    hash_len: int = DEFAULT_HASH_LEN,
) -> str:
    """Apply content-hash anchored line edits to a file.

    Each *edits* entry is a dict:

    * ``anchor`` (required): ``"LINE:HASH"`` from ``hashline_anchors``.
    * ``new`` (required): replacement text. May contain ``\\n`` for several lines.
    * ``old`` (optional): exact expected content of the replaced line(s); a
      defensive check that fails loudly if the file changed since it was read.
    * ``count`` (optional, default 1): number of lines to replace starting at
      the anchor's resolved line.

    Edits must not overlap. They are applied bottom-up so earlier line numbers
    stay valid. Returns JSON with the resolved lines and fresh anchors for the
    edited region. ``dry_run=True`` computes everything without writing.
    """
    if not path:
        return tool_error("hashline_edit needs a path.")
    if not isinstance(edits, list) or not edits:
        return tool_error("hashline_edit needs a non-empty 'edits' list.")
    if not 1 <= hash_len <= 4:
        return tool_error("hash_len must be 1..4.")
    if search_radius < 0:
        return tool_error("search_radius must be >= 0.")

    target = Path(path).expanduser()
    try:
        content = _read_text(target)
    except Exception as exc:
        return tool_error(f"hashline_edit: cannot read {path!r}: {exc}")
    lines, newline, bom = split_file_lines(content)

    resolved_ops: list[dict[str, Any]] = []
    for i, edit in enumerate(edits):
        if not isinstance(edit, dict):
            return tool_error(f"edits[{i}] must be a dict.")
        anchor = ParsedAnchor.parse(str(edit.get("anchor", "")))
        if anchor is None:
            return tool_error(
                f"edits[{i}]: malformed anchor {edit.get('anchor')!r}; expected 'LINE:HASH' "
                f"(e.g. '22:rsj') from hashline_anchors"
            )
        if "new" not in edit:
            return tool_error(f"edits[{i}]: missing 'new' replacement text.")
        try:
            resolution = resolve_anchor(anchor, lines, search_radius=search_radius, hash_len=hash_len)
        except ValueError as exc:
            return tool_error(f"edits[{i}]: {exc}")
        count = edit.get("count", 1)
        try:
            count = int(count)
        except (TypeError, ValueError):
            return tool_error(f"edits[{i}]: count must be an integer.")
        if count < 1:
            return tool_error(f"edits[{i}]: count must be >= 1.")
        end = resolution.index + count
        if end > len(lines):
            return tool_error(
                f"edits[{i}]: anchor resolves to line {resolution.index + 1} but count={count} "
                f"exceeds the file ({len(lines)} lines)"
            )
        old = edit.get("old")
        if old is not None:
            expected = str(old).replace("\r\n", "\n").replace("\r", "\n").split("\n")
            actual = lines[resolution.index:end]
            if expected != actual:
                return tool_error(
                    f"edits[{i}]: 'old' does not match resolved lines {resolution.index + 1}-{end}; "
                    f"the file changed since it was read — re-read and retry"
                )
        new_text = str(edit["new"]).replace("\r\n", "\n").replace("\r", "\n")
        replacement = new_text.split("\n")
        resolved_ops.append({
            "index": resolution.index,
            "end": end,
            "replacement": replacement,
            "exact": resolution.exact,
            "anchor": anchor.render(),
        })

    # Overlap check after resolution (a shifted anchor may move into a neighbour).
    ordered = sorted(resolved_ops, key=lambda op: op["index"])
    for prev, cur in zip(ordered, ordered[1:]):
        if cur["index"] < prev["end"]:
            return tool_error(
                f"edits overlap: {prev['anchor']} covers lines {prev['index'] + 1}-{prev['end']} "
                f"and {cur['anchor']} starts at {cur['index'] + 1}"
            )

    result_lines = list(lines)
    applied: list[dict[str, Any]] = []
    for op in reversed(ordered):  # bottom-up keeps earlier indices valid
        result_lines[op["index"]:op["end"]] = op["replacement"]
        new_anchor = anchor_for(op["replacement"][0], op["index"] + 1, hash_len) if op["replacement"] else ""
        applied.append({
            "anchor": op["anchor"],
            "line": op["index"] + 1,
            "shifted": not op["exact"],
            "new_anchor": new_anchor,
        })
    applied.reverse()  # report in the caller's order

    result_text = join_file_lines(result_lines, newline, bom)
    if not dry_run:
        try:
            _atomic_write(target, result_text)
        except Exception as exc:
            return tool_error(f"hashline_edit: cannot write {path!r}: {exc}")

    return json.dumps({
        "success": True,
        "path": str(target),
        "dry_run": bool(dry_run),
        "newline": repr(newline),
        "edits_applied": applied,
    }, ensure_ascii=False)


HASHLINE_EDIT_SCHEMA = {
    "name": "hashline_edit",
    "description": (
        "Edit a file by content-hash anchor instead of a raw line number. First call "
        "hashline_edit with mode='anchors' (or hashline_anchors) to get 'LINE:HASH' anchors "
        "that survive line-number drift; then pass edits=[{anchor, new, old?, count?}]. "
        "Stale, ambiguous or out-of-range anchors are rejected, never guessed. Preserves the "
        "file's newline style and BOM. Use for precise line edits where patch/fuzzy matching "
        "would be ambiguous."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "File to edit."},
            "mode": {
                "type": "string", "enum": ["edit", "anchors"], "default": "edit",
                "description": "'anchors' lists LINE:HASH anchors read-only; 'edit' applies edits.",
            },
            "edits": {
                "type": "array",
                "description": "Edits to apply (mode='edit').",
                "items": {
                    "type": "object",
                    "properties": {
                        "anchor": {"type": "string", "description": "'LINE:HASH' anchor."},
                        "new": {"type": "string", "description": "Replacement text (may contain newlines)."},
                        "old": {"type": "string", "description": "Optional exact expected content, defensive check."},
                        "count": {"type": "integer", "description": "Lines to replace from the anchor (default 1)."},
                    },
                    "required": ["anchor", "new"],
                },
            },
            "dry_run": {"type": "boolean", "default": False, "description": "Compute without writing."},
            "search_radius": {"type": "integer", "default": DEFAULT_SEARCH_RADIUS, "description": "± lines for drift recovery."},
        },
        "required": ["path"],
    },
}


def _handle_hashline_edit(args: dict[str, Any], **kwargs: Any) -> str:
    mode = str(args.get("mode", "edit")).strip().lower()
    if mode == "anchors":
        return hashline_anchors(str(args.get("path", "")), hash_len=int(args.get("hash_len", DEFAULT_HASH_LEN)))
    return hashline_edit(
        path=str(args.get("path", "")),
        edits=args.get("edits") or [],
        dry_run=bool(args.get("dry_run", False)),
        search_radius=int(args.get("search_radius", DEFAULT_SEARCH_RADIUS)),
        hash_len=int(args.get("hash_len", DEFAULT_HASH_LEN)),
    )


registry.register(
    name="hashline_edit", toolset="file", schema=HASHLINE_EDIT_SCHEMA,
    handler=_handle_hashline_edit, emoji="⚓",
)

__all__ = [
    "fnv1a_32", "line_hash", "encode_hash", "anchor_for", "ParsedAnchor", "Resolution",
    "ShiftResult", "find_shifted", "resolve_anchor", "split_file_lines", "join_file_lines",
    "hashline_anchors", "hashline_edit", "DEFAULT_HASH_LEN", "DEFAULT_SEARCH_RADIUS",
]
