"""Compacted segment rendering (port of ``xai-compaction-transcript``).

When a conversation outgrows its context window, the old turns are replaced by a
*transcript*: a self-contained markdown fragment that keeps the decisions, the
files touched and the open questions, and drops the transcript noise.  The Rust
crate is 825 lines of exactly this — a pure renderer, no model call.

Why the engine owns it: a coding task spans many turns, and the engine is the
one component that already knows which files changed and which commands ran.  A
compaction written here survives a model swap; a summary written by the model
does not.

Pure functions — no I/O, no clock, no randomness.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable, List, Sequence

#: Per-turn cap inside the transcript; a long tool output is summarised, not
#: pasted, or the "compacted" segment is as large as what it replaced.
DEFAULT_TURN_CHARS = 1200

#: Cap on the whole transcript.  Beyond this the oldest turns are dropped first.
DEFAULT_TOTAL_CHARS = 12_000


@dataclass(frozen=True)
class Turn:
    """One conversation turn, in the shape the renderer needs."""

    role: str
    text: str = ""
    #: ``[{"name", "arguments"}]`` — a tool call is a decision worth keeping.
    tool_calls: Sequence[dict] = field(default_factory=tuple)
    #: Paths this turn wrote; the transcript lists them, it does not repeat them.
    files: Sequence[str] = field(default_factory=tuple)


def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text).split())
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _render_turn(turn: Turn, *, turn_chars: int) -> str:
    lines: List[str] = [f"**{turn.role}**"]
    if turn.text.strip():
        lines.append(_clip(turn.text, turn_chars))
    for call in turn.tool_calls:
        name = str(call.get("name") or "tool")
        arguments = call.get("arguments")
        rendered = _clip(arguments, 200) if arguments else ""
        lines.append(f"- `{name}`{f' {rendered}' if rendered else ''}")
    if turn.files:
        unique = list(dict.fromkeys(str(path) for path in turn.files))
        lines.append("- files: " + ", ".join(f"`{path}`" for path in unique[:20]))
    return "\n".join(lines)


def render_segment(
    turns: Iterable[Turn],
    *,
    header: str = "## Compacted transcript",
    turn_chars: int = DEFAULT_TURN_CHARS,
    total_chars: int = DEFAULT_TOTAL_CHARS,
) -> str:
    """Render *turns* into one self-contained markdown segment.

    Oldest turns are dropped when the transcript would exceed ``total_chars`` —
    dropping the beginning is right because the most recent decisions are the
    ones still in force.  A ``…N earlier turns omitted`` line records the loss,
    so the model never believes it has the whole history.
    """
    ordered = list(turns)
    rendered = [_render_turn(turn, turn_chars=turn_chars) for turn in ordered]

    kept: List[str] = []
    used = 0
    for block in reversed(rendered):
        if used + len(block) > total_chars and kept:
            break
        kept.append(block)
        used += len(block)

    omitted = len(rendered) - len(kept)
    kept.reverse()

    parts: List[str] = [header]
    if omitted:
        parts.append(f"_{omitted} earlier turn{'' if omitted == 1 else 's'} omitted._")
    parts.extend(kept)
    return "\n\n".join(parts).strip() + "\n"


def render_files(turns: Iterable[Turn]) -> str:
    """Just the changed-file list — the part a reviewer scans first."""
    seen: dict[str, None] = {}
    for turn in turns:
        for path in turn.files:
            seen.setdefault(str(path), None)
    if not seen:
        return ""
    return "\n".join(f"- `{path}`" for path in seen)


def compact(
    turns: Sequence[Turn],
    *,
    keep_last: int = 6,
    turn_chars: int = DEFAULT_TURN_CHARS,
    total_chars: int = DEFAULT_TOTAL_CHARS,
) -> tuple[str, List[Turn]]:
    """Split *turns* into ``(transcript, recent)``.

    ``recent`` is returned verbatim (the caller keeps it in the live context);
    everything before it is rendered into ``transcript``.
    """
    keep = max(0, keep_last)
    split = max(0, len(turns) - keep)
    older, recent = list(turns[:split]), list(turns[split:])
    return render_segment(older, turn_chars=turn_chars, total_chars=total_chars), recent


def from_history(
    history: Sequence[object],
    *,
    keep_last: int = 8,
    turn_chars: int = DEFAULT_TURN_CHARS,
    total_chars: int = DEFAULT_TOTAL_CHARS,
) -> tuple[str, int]:
    """Convert ``EngineContext.history`` into ``(transcript, omitted_count)``.

    History arrives as protocol dicts (``{"role", "content"}``) or plain pairs;
    tool-call and file metadata are read when present.  ``keep_last`` turns stay
    in the caller's context, so the transcript only carries what would otherwise
    be dropped.
    """
    turns: List[Turn] = []
    for entry in history:
        if isinstance(entry, Turn):
            turns.append(entry)
            continue
        if not isinstance(entry, dict):
            continue
        content = entry.get("content")
        if isinstance(content, list):
            content = " ".join(
                str(block.get("text") or "")
                for block in content
                if isinstance(block, dict) and block.get("type") in {None, "text"}
            )
        turns.append(
            Turn(
                role=str(entry.get("role") or "user"),
                text=str(content or ""),
                tool_calls=tuple(entry.get("tool_calls") or ()),
                files=tuple(entry.get("files") or ()),
            )
        )

    transcript, _recent = compact(
        turns, keep_last=keep_last, turn_chars=turn_chars, total_chars=total_chars
    )
    omitted = max(0, len(turns) - keep_last)
    return (transcript if omitted else ""), omitted


__all__ = [
    "DEFAULT_TOTAL_CHARS",
    "DEFAULT_TURN_CHARS",
    "Turn",
    "compact",
    "from_history",
    "render_files",
    "render_segment",
]
