"""Tests for the opt-in deterministic transcript compaction adapter.

Covers the contract from enMinAgent §4 against the real agent-side access
point: determinism, decision/file anchoring, oldest-first drop with an
``omitted`` marker, non-mutation, and the finding that the agent compressor's
own deterministic fallback already provides equivalent guarantees (so the
plain engine transcript stays opt-in, never wired into the default chain).
"""

from __future__ import annotations

from unittest.mock import patch

from agent.deterministic_compaction import (
    Turn,
    deterministic_transcript,
    render_files,
    render_segment,
    turn_from_message,
)


def _chat(n: int) -> list[dict]:
    return [
        {"role": "user" if i % 2 == 0 else "assistant", "content": f"message {i}"}
        for i in range(n)
    ]


# --- determinism -----------------------------------------------------------


def test_transcript_is_deterministic_across_repeated_calls():
    history = _chat(12)
    first, omitted = deterministic_transcript(history, keep_last=4)

    assert deterministic_transcript(history, keep_last=4) == (first, omitted)
    assert omitted == 8


def test_transcript_is_stable_under_model_independent_inputs():
    """No model/clock/random input: identical history renders identically."""
    history = [
        {"role": "user", "content": "fix the bug"},
        {"role": "assistant", "content": "decision: use approach B"},
    ]
    assert deterministic_transcript(history, keep_last=0)[0] == deterministic_transcript(
        [dict(m) for m in history], keep_last=0
    )[0]


def test_helper_does_not_mutate_input_messages():
    history = _chat(6)
    before = [dict(m) for m in history]
    deterministic_transcript(history, keep_last=3)
    assert history == before


# --- decision / file anchoring ---------------------------------------------


def test_decisions_tool_calls_and_files_are_anchored_in_transcript():
    history = [
        {
            "role": "assistant",
            "content": "decision: switch to approach B",
            "tool_calls": [{"function": {"name": "patch", "arguments": '{"path":"src/a.py"}'}}],
            "files": ["src/a.py", "src/a.py"],
        },
    ]
    transcript, _ = deterministic_transcript(history, keep_last=0)

    assert "decision: switch to approach B" in transcript
    assert "`patch`" in transcript
    assert transcript.count("`src/a.py`") == 1, "files deduped, anchored once"


def test_openai_shaped_tool_call_is_normalized_without_mutating():
    msg = {"role": "assistant", "tool_calls": [{"function": {"name": "patch", "arguments": "args"}}]}
    turn = turn_from_message(msg)

    assert turn.tool_calls == ({"name": "patch", "arguments": "args"},)
    assert msg["tool_calls"][0]["function"]["name"] == "patch"  # untouched


def test_render_files_dedupes_in_order():
    assert render_files([Turn("a", files=["b.py", "a.py"]), Turn("b", files=["b.py"])]).splitlines() == [
        "- `b.py`",
        "- `a.py`",
    ]


# --- over-budget: drop oldest first, mark omitted ---------------------------


def test_over_budget_drops_oldest_turns_and_marks_omitted():
    transcript = render_segment(
        [Turn(role="user", text=f"msg {i}") for i in range(40)], total_chars=200
    )

    assert "msg 39" in transcript, "newest turn kept"
    assert "msg 0" not in transcript, "oldest turn dropped first"
    assert "earlier turn" in transcript and "omitted" in transcript


def test_omitted_count_and_budget_marker_are_exact():
    history = _chat(20)
    # keep_last=0 → every turn is compacted; this count is independent of the
    # per-turn char budget (which decides how many of those are kept).
    transcript, omitted = deterministic_transcript(history, keep_last=0, total_chars=10_000)
    assert omitted == 20
    assert "omitted" not in transcript, "all 20 fit the 10k budget → no drop marker"

    # Shrink the budget: the renderer drops oldest turns and records exactly
    # how many it dropped (different number from `omitted` above).
    tight, _ = deterministic_transcript(history, keep_last=0, total_chars=100)
    kept_blocks = tight.count("**user**") + tight.count("**assistant**")
    dropped = 20 - kept_blocks
    assert dropped > 0
    assert f"{dropped} earlier turns omitted" in tight


def test_nothing_omitted_when_history_fits_keep_last():
    transcript, omitted = deterministic_transcript(_chat(3), keep_last=8)
    assert omitted == 0
    assert transcript == ""


# --- equivalence with the agent's own deterministic fallback ---------------


def test_agent_fallback_is_equivalently_deterministic_and_anchored(monkeypatch):
    """The default compressor already has a deterministic, anchored, no-LLM
    fallback; the engine transcript is therefore opt-in, not a needed
    replacement.  Guards that equivalence so a future drift is caught."""
    from agent.context_compressor import ContextCompressor
    import sys

    # `_is_synthetic_compression_user_turn` deep-imports conversation_loop →
    # process_bootstrap → hermes_bootstrap (whose import-time network policy
    # reads the platform-default Hermes home). Stub it so this test stays pure.
    sentinel = type(sys)("agent.conversation_loop")
    for name in (
        "_CODEX_ACK_CONTINUATION_NUDGE", "_CODEX_INCOMPLETE_NUDGE", "_DEGENERATE_FINAL_NUDGE",
        "_DROPPED_TOOLCALL_NUDGE_CONTENT", "_EMPTY_TOOL_RESPONSE_NUDGE",
        "_LENGTH_CONTINUATION_DROPPED_TOOLS_PREFIX", "_LEGACY_LENGTH_CONTINUATION_NETWORK_STUB",
        "_LENGTH_CONTINUATION_NETWORK_STUB", "_LENGTH_CONTINUATION_OUTPUT_LIMIT",
    ):
        setattr(sentinel, name, f"__stub_{name}__")
    monkeypatch.setitem(sys.modules, "agent.conversation_loop", sentinel)

    with patch("agent.context_compressor.get_model_context_length", return_value=100_000):
        compressor = ContextCompressor(model="test/model", quiet_mode=True)

    turns = [
        {"role": "user", "content": "fix the bug in a.py"},
        {
            "role": "assistant",
            "content": "decision: use approach B",
            "tool_calls": [{"function": {"name": "patch", "arguments": '{"path":"a.py"}'}}],
        },
    ]
    first = compressor._build_static_fallback_summary(turns, reason="down")
    second = compressor._build_static_fallback_summary(turns, reason="down")

    assert first == second, "agent fallback is deterministic"
    assert "decision: use approach B" in first, "decisions preserved"
    assert "a.py" in first, "files preserved"
