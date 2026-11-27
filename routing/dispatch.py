"""Coordination + fallback: the per-turn seam minAgent owns.

``agent/conversation_loop.py`` calls :func:`route_turn` once per turn.  It

1. asks :mod:`routing.task_router` what kind of task this is (minAgent's
   understanding),
2. warms the Code Engine when — and only when — the task is software
   engineering (coordination),
3. reports whether the turn must **fall back** to minAgent's own tools
   (`patch` / `write_file` / `terminal`), which is the case for everything that
   is not engineering work *and* for engineering work whose engine could not be
   reached.

Fail-soft by construction: no exception from this module may reach the turn.
"""

from __future__ import annotations

import logging
import os
from typing import Any

from routing.task_router import TaskCategory, TaskRoute, classify

logger = logging.getLogger(__name__)


def instruction_text(user_message: Any) -> str:
    """Plain text of a turn's user message (``str`` or multimodal content blocks)."""
    if isinstance(user_message, str):
        return user_message
    if isinstance(user_message, list):
        parts: list[str] = []
        for block in user_message:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") in {None, "text"}:
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
        return " ".join(parts)
    if isinstance(user_message, dict):
        text = user_message.get("content") or user_message.get("text")
        return text if isinstance(text, str) else ""
    return ""


#: Heads of Hermes' own control frames, mirroring ``agent.prompt_builder.CONTROL_FRAME_OPENERS``
#: plus the gateway's internal-notice banner.  Kept as a local tuple so ``routing`` stays
#: importable without the prompt stack.
_FRAME_HEADS = (
    "IMPORTANT:",
    "INTERNAL NOTIFICATION",
    "CONTEXT COMPACTION",
    "CONTEXT SUMMARY]",
    "PRIOR CONTEXT",
    "ASYNC DELEGATION",
    "Planning state preserved",
    "Runtime note:",
    "System note:",
    "System:",
    "SYSTEM]",
)

_STEER_OPEN = "OUT-OF-BAND USER MESSAGE"
_STEER_CLOSE = "[/OUT-OF-BAND USER MESSAGE]"


def is_control_frame_turn(text: str) -> bool:
    """True when the whole turn is machine-generated (a background-process batch, an
    internal notice).

    Classifying such a turn routes its *payload* — a shell command line, a traceback —
    as if the human had asked for it: the exit notice for a probe that mentions
    ``修复`` / ``test`` scored ``software_engineering`` with seven invented targets, and
    every later turn inherited a note telling the model to open the engine.  The payload
    is evidence, not an instruction.
    """
    stripped = (text or "").lstrip()
    if not stripped.startswith("["):
        return False
    if _STEER_OPEN in stripped:
        # A steer marker carries the user's own words; only its frame is machine text.
        return False
    head = stripped[1:].split("\n", 1)[0]
    return head.startswith(_FRAME_HEADS)


def user_authored_text(text: str) -> str:
    """The part of *text* a human wrote — a steer's payload, or the text unchanged."""
    if not text:
        return ""
    index = text.find(_STEER_OPEN)
    if index == -1:
        return text.strip()
    body = text[index + len(_STEER_OPEN):]
    body = body.split("\n", 1)[1] if "\n" in body else ""
    close = body.find(_STEER_CLOSE)
    return (body[:close] if close != -1 else body).strip()



def _fallback(category: TaskCategory, reason: str, detail: str = "") -> dict:
    """The turn proceeds on minAgent's own path."""
    return {
        "category": category.value,
        "uses_code_engine": False,
        "fallback": True,
        "reason": reason,
        "detail": detail,
    }


#: Per-turn routing note.  The system-prompt brief is generic ("software engineering
#: goes through `code_engine`"); this turn's *classification* is concrete, and saying it
#: once in the turn is what makes the model act on it.  It rides the user-message
#: injection channel (``agent._code_engine_route_note`` → ``turn_context``), so the
#: prompt cache prefix stays byte-stable and the user's transcript stays clean.
_ROUTE_NOTE_HEAD = "Engine route for this turn: SOFTWARE ENGINEERING"


def _route_note(route: TaskRoute) -> str:
    """The imperative block appended to a software-engineering turn."""
    evidence = route.reason or route.category.value
    targets = ", ".join(route.targets[:5])
    note = (
        f"{_ROUTE_NOTE_HEAD} ({evidence}).\n"
        "Do the work through `code_engine` — pass `objective` (what to change and why) and "
        "`project_path` — instead of editing files one at a time. Use `code_engine_query` "
        "(search / goto_definition / find_references / outline) to locate code before reading "
        "whole files, and report the plan, diff and test result it returns.\n"
    )
    if targets:
        note += f"Named targets: {targets}.\n"
    note += (
        "If `code_engine` is unavailable or returns an error, do not retry it in a loop: "
        "finish the task with `patch` / `write_file` / `terminal` and say in the final answer "
        "that the engine was unavailable."
    )
    return note


#: Latched posture note, for every turn *after* a session has done engineering work.
#:
#: The router is a stateless lexical function, so a short follow-up ("依然没有出现" — twelve
#: characters, no edit verb, no code noun) cannot carry the words that opened the band.  It
#: does not have to: the *session* is the context.  Restating the posture beats re-classifying
#: a fragment, and it is what makes a bug report understandable as a continuation of the change
#: under test rather than as a new topic.
CODING_SESSION_NOTE = (
    "This session is a coding session (an earlier turn was software engineering).\n"
    "Short follow-ups inherit that context — a bare \"依然没有出现\" / \"still broken\" / \"还是不行\" "
    "is a bug report against the change you just made, not a new topic: investigate it as such "
    "before asking what they mean.\n"
    "Route code changes through `code_engine`; a genuinely single-file, single-symbol fix may "
    "still be edited directly. Do not re-read files you already read this session — use "
    "`code_engine_query` (search / outline / find_references) to locate symbols."
)

#: Turns that are Hermes' own machinery, where a posture note would be noise.
_MACHINE_REASONS = frozenset({"control-frame", "empty-instruction"})


def session_note(route: dict, *, latched: bool, engine_available: bool = True) -> str:
    """The note for this turn: the route verdict when engineering, else the session posture.

    ``engine_available`` is the session's real tool surface.  A note naming a tool the
    session does not load is worse than no note: the model reads "run it through
    `code_engine`", finds no such tool, and reports the routing as broken while editing
    files by hand — which is exactly what a CLI session (whose bundle omitted the tool) did.
    A machine-generated turn gets neither note.
    """
    route = route or {}
    note = str(route.get("note") or "")
    if not engine_available:
        return ""
    if note:
        return note
    if not latched or str(route.get("reason") or "") in _MACHINE_REASONS:
        return ""
    return CODING_SESSION_NOTE



def route_turn(user_message: Any, cwd: str | os.PathLike[str] | None = None) -> dict:
    """Classify one turn and coordinate the Code Engine.

    Returns ``{"category", "uses_code_engine", "fallback", "reason", ...}``.
    ``fallback=True`` means: complete this with minAgent's own tools, and if the
    reason is an engine fault, say so in the final answer instead of stalling.
    """
    try:
        text = instruction_text(user_message)
        if not text.strip():
            return _fallback(TaskCategory.GENERAL, "empty-instruction")
        # A background-process batch or an internal notice is machine-generated: its
        # payload (a command line, a traceback) must not be read as the user's request.
        if is_control_frame_turn(text):
            return _fallback(TaskCategory.GENERAL, "control-frame")
        text = user_authored_text(text)
        if not text:
            return _fallback(TaskCategory.GENERAL, "empty-instruction")

        route: TaskRoute = classify(text, cwd=cwd)
        if not route.uses_code_engine:
            return _fallback(route.category, f"not-engineering:{route.category.value}")

        from engines.autostart import maybe_start

        status = maybe_start()
        reason = str(status.get("reason") or "")
        if status.get("started") or reason in {"started", "starting"}:
            return {
                "category": route.category.value,
                "uses_code_engine": True,
                "fallback": False,
                "reason": reason or "started",
                "endpoints": status.get("endpoints") or {},
                "route": route.wire(),
                "note": _route_note(route),
            }
        # The engine could not be reached: engineering work still has to finish.
        return {
            **_fallback(
                route.category,
                f"engine-unavailable:{reason}",
                detail=str(status.get("error") or ""),
            ),
            "route": route.wire(),
            "note": _route_note(route),
        }
    except Exception as exc:  # noqa: BLE001 - routing must never break a turn
        logger.debug("task routing failed; falling back", exc_info=True)
        return _fallback(TaskCategory.GENERAL, "error", detail=f"{type(exc).__name__}: {exc}")


#: Backwards-compatible name for the turn-loop call site.
maybe_warm = route_turn

__all__ = ["instruction_text", "maybe_warm", "route_turn"]
