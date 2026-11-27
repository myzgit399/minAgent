"""Deterministic transcript compaction — explicit agent-side access point.

Opt-in, pure adapter over ``engines/CodingEngine.compaction`` (the 179-line
renderer ported from ``xai-compaction-transcript``).  It turns agent chat
messages into the renderer's ``Turn`` shape and returns a self-contained
markdown transcript of the history before the live ``keep_last`` window.

This module is deliberately NOT wired into the default compression chain
(``ContextCompressor.compress`` / ``micro_compaction`` / ``native_compaction``).
Those paths carry summary markers, provenance keys, DB persistence stamps,
head/tail protection and role-alternation repair that this plain markdown
segment knows nothing about; injecting it there would break them.  The agent's
own deterministic fallback (``ContextCompressor._build_static_fallback_summary``)
already covers the same guarantees.  Callers that want the engine-style
transcript explicitly may use this helper; nothing calls it by default.

Pure: no I/O, no clock, no randomness, no model call; inputs are never mutated.
"""

from __future__ import annotations

from typing import Any, Sequence

from engines.CodingEngine.compaction import (
    DEFAULT_TOTAL_CHARS,
    DEFAULT_TURN_CHARS,
    Turn,
    compact,
    from_history,
    render_files,
    render_segment,
)


def turn_from_message(message: Any) -> Turn:
    """Normalize one agent chat message into a renderer ``Turn``.

    Accepts an existing ``Turn`` verbatim, protocol dicts (``{"role",
    "content", "tool_calls", "files"}``) with OpenAI-shaped tool calls
    (``{"function": {"name", "arguments"}}``), and plain strings.  Never
    mutates *message*.
    """
    if isinstance(message, Turn):
        return message
    if not isinstance(message, dict):
        return Turn(role="user", text=str(message))

    role = str(message.get("role") or "user")
    content = message.get("content")
    if isinstance(content, list):
        content = " ".join(
            str(block.get("text") or "")
            for block in content
            if isinstance(block, dict) and block.get("type") in {None, "text"}
        )

    calls: list[dict[str, str]] = []
    for tc in message.get("tool_calls") or ():
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function")
        if isinstance(fn, dict):
            name = fn.get("name") or tc.get("name") or "tool"
            arguments = fn.get("arguments") or tc.get("arguments") or ""
        else:
            name = tc.get("name") or "tool"
            arguments = tc.get("arguments") or ""
        calls.append({"name": str(name), "arguments": str(arguments)})

    files = message.get("files") or ()
    return Turn(
        role=role,
        text=str(content or ""),
        tool_calls=tuple(calls),
        files=tuple(str(path) for path in files),
    )


def deterministic_transcript(
    messages: Sequence[Any],
    *,
    keep_last: int = 8,
    turn_chars: int = DEFAULT_TURN_CHARS,
    total_chars: int = DEFAULT_TOTAL_CHARS,
) -> tuple[str, int]:
    """Render the pre-``keep_last`` history into a deterministic transcript.

    Returns ``(transcript, omitted_count)``.  ``transcript`` is ``""`` when
    nothing is omitted (``keep_last`` already covers all history).  The
    renderer clips long turns, keeps the most recent turns first when the
    ``total_chars`` budget is exceeded, and records the loss with an
    ``_N earlier turns omitted_`` line.
    """
    turns = [turn_from_message(message) for message in messages]
    transcript, _recent = compact(
        turns, keep_last=keep_last, turn_chars=turn_chars, total_chars=total_chars,
    )
    omitted = max(0, len(turns) - max(0, keep_last))
    return (transcript if omitted else ""), omitted


__all__ = [
    "DEFAULT_TOTAL_CHARS",
    "DEFAULT_TURN_CHARS",
    "Turn",
    "compact",
    "deterministic_transcript",
    "from_history",
    "render_files",
    "render_segment",
    "turn_from_message",
]
