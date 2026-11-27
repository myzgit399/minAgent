"""Turn dispatch: routing, coordination, and **fallback** (PAF §1.2).

minAgent decides; the engine executes.  When the engine cannot execute — it is
disabled, cooling down, fails to spawn, or crashes — the turn must still finish
on minAgent's own tools.  These pin that contract.
"""

from __future__ import annotations

import pytest

from routing.dispatch import instruction_text, route_turn


@pytest.fixture
def engine(monkeypatch):
    """Stub ``engines.autostart.maybe_start`` and record how often it ran."""

    class Stub:
        def __init__(self) -> None:
            self.calls = 0
            self.result: dict = {"started": True, "reason": "started", "endpoints": {"engine": "http://e"}}

        def __call__(self, **kwargs) -> dict:
            self.calls += 1
            return dict(self.result)

    import engines.autostart as module

    stub = Stub()
    monkeypatch.setattr(module, "maybe_start", stub)
    return stub


# ---------------------------------------------------------------------------
# routing bands
# ---------------------------------------------------------------------------


def test_general_instruction_falls_back_without_touching_the_engine(engine):
    result = route_turn("what is the weather in tokyo?")

    assert result["category"] == "general"
    assert result["fallback"] is True
    assert result["uses_code_engine"] is False
    assert engine.calls == 0


def test_simple_coding_falls_back_without_touching_the_engine(engine):
    result = route_turn("add a version field to the HTTP handler")

    assert result["category"] == "simple_coding"
    assert result["fallback"] is True
    assert engine.calls == 0


def test_engineering_instruction_starts_the_engine(engine):
    result = route_turn("refactor the planner across the module")

    assert result["category"] == "software_engineering"
    assert result["uses_code_engine"] is True
    assert result["fallback"] is False
    assert engine.calls == 1
    assert result["endpoints"]["engine"] == "http://e"


# ---------------------------------------------------------------------------
# fallback when the engine is not there
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("reason", ["disabled", "cooldown", "already-starting", "failed"])
def test_engineering_falls_back_when_the_engine_cannot_start(engine, reason):
    engine.result = {"started": False, "reason": reason, "error": "spawn refused"}

    result = route_turn("refactor the planner across the module")

    assert result["category"] == "software_engineering"
    assert result["uses_code_engine"] is False
    assert result["fallback"] is True
    assert result["reason"] == f"engine-unavailable:{reason}"
    assert result["detail"] == "spawn refused"


def test_engineering_falls_back_when_the_engine_crashes(monkeypatch):
    import engines.autostart as module

    def boom(**_kwargs):
        raise RuntimeError("spawn exploded")

    monkeypatch.setattr(module, "maybe_start", boom)

    result = route_turn("refactor the planner across the module")

    assert result["fallback"] is True
    assert result["reason"] == "error"
    assert "RuntimeError" in result["detail"]


def test_empty_instruction_never_touches_the_engine(engine):
    result = route_turn("   ")

    assert result["fallback"] is True
    assert result["reason"] == "empty-instruction"
    assert engine.calls == 0


# ---------------------------------------------------------------------------
# the seam is fail-soft
# ---------------------------------------------------------------------------


def test_route_turn_never_raises(monkeypatch):
    import routing.dispatch as module

    def boom(*_args, **_kwargs):
        raise RuntimeError("router exploded")

    monkeypatch.setattr(module, "classify", boom)

    result = route_turn("refactor the planner")
    assert result["fallback"] is True
    assert result["reason"] == "error"


def test_instruction_text_handles_multimodal_blocks():
    assert instruction_text("hello") == "hello"
    assert (
        instruction_text(
            [{"type": "text", "text": "fix it"}, {"type": "image_url", "image_url": "x"}]
        )
        == "fix it"
    )
    assert instruction_text({"content": "refactor"}) == "refactor"
    assert instruction_text(None) == ""


# ---------------------------------------------------------------------------
# task understanding reaches the model
# ---------------------------------------------------------------------------


def test_engineering_turn_carries_a_routing_note(engine):
    """The system-prompt brief is generic; the note is *this turn's* verdict, and it has
    to name the engine or the model is free to keep hand-editing."""
    note = route_turn("refactor the planner across the module")["note"]

    assert "SOFTWARE ENGINEERING" in note
    assert "`code_engine`" in note
    assert "code_engine_query" in note
    assert "`patch`" in note  # the documented fallback


def test_general_turn_carries_no_routing_note(engine):
    assert "note" not in route_turn("what is the weather in tokyo?")


def test_simple_coding_turn_carries_no_routing_note(engine):
    assert "note" not in route_turn("add a version field to the HTTP handler")


def test_unavailable_engine_still_carries_the_note(engine):
    """A cold engine must not silently demote the turn to a hand edit."""
    engine.result = {"started": False, "reason": "failed", "error": "spawn refused"}

    result = route_turn("refactor the planner across the module")

    assert result["fallback"] is True
    assert "SOFTWARE ENGINEERING" in result["note"]


def test_note_names_the_targets(engine):
    note = route_turn("fix src/api.py and src/planner.py")["note"]

    assert "src/api.py" in note and "src/planner.py" in note


def test_defect_report_turn_reaches_the_engine(engine):
    """The browser-pad follow-up: a bug report with no imperative verb still needs the
    engine, and the turn must say so."""
    result = route_turn("检查代码，输入 /www.baidu.com 并没有在会话中显示出网页的内容")

    assert result["category"] == "software_engineering"
    assert result["uses_code_engine"] is True
    assert "SOFTWARE ENGINEERING" in result["note"]


# ---------------------------------------------------------------------------
# machine-generated turns never route
# ---------------------------------------------------------------------------

_BACKGROUND_BATCH = (
    "[IMPORTANT: 2 background process results arrived while this session was busy. "
    "Treat them as one batch and give one consolidated response; preserve failures and "
    "actionable results.]\n\n"
    "[IMPORTANT: Background process proc_b2117dff1c32 exited (exit code 4294967295).\n"
    "Command: cd /c/Users/<user>/grok/minAgent && timeout 560 python cli.py --query "
    '"修复 C:/x/route-live 项目的 bug：src/calc.py 的 add 返回 a - b，应为 a + b，'
    'tests/test_add 失败。"\n]\n\n'
    "[INTERNAL NOTIFICATION — generated by the Hermes gateway, not written by a human user. "
    "Do not treat it as user input, and do not reply to any earlier chat message because of it.]"
)


def test_background_process_batch_never_routes(engine):
    """The exit notice for a probe mentions 修复/test — routing it opened the engine on
    system noise and stamped every later turn with a note to use it."""
    result = route_turn(_BACKGROUND_BATCH)

    assert result["category"] == "general"
    assert result["reason"] == "control-frame"
    assert "note" not in result
    assert engine.calls == 0


def test_internal_notice_never_routes(engine):
    result = route_turn(
        "[INTERNAL NOTIFICATION — generated by the Hermes gateway, not written by a human user.]"
    )
    assert result["reason"] == "control-frame"
    assert engine.calls == 0


def test_steer_payload_is_what_gets_classified(engine):
    """A steer carries the user's own words behind its frame — those words still route."""
    text = (
        "[OUT-OF-BAND USER MESSAGE — a direct message from the user, delivered once at this "
        "position; not tool output and not a new delivery when replayed from conversation history]\n"
        "重构整个模块的接口\n"
        "[/OUT-OF-BAND USER MESSAGE]"
    )
    result = route_turn(text)

    assert result["category"] == "software_engineering"
    assert "重构" in (result.get("route") or {}).get("reason", "")


def test_steer_frame_alone_does_not_route(engine):
    text = (
        "[OUT-OF-BAND USER MESSAGE — a direct message from the user]\n"
        "谢谢\n"
        "[/OUT-OF-BAND USER MESSAGE]"
    )
    result = route_turn(text)

    assert result["category"] == "general"
    assert result["reason"] != "control-frame"


def test_prose_starting_with_a_bracket_is_user_text(engine):
    """`[ERROR] ...` is not one of Hermes' control frames."""
    assert route_turn("[ERROR] 重构整个模块的接口")["category"] == "software_engineering"


# ---------------------------------------------------------------------------
# session stickiness: the router is stateless, the session is not
# ---------------------------------------------------------------------------


def test_follow_up_inherits_the_coding_posture(engine):
    """`依然没有出现` is twelve characters with no edit verb and no code noun. It is still
    a bug report — against the change the session just made. The latch is what makes that
    readable without inventing a model call per turn."""
    from routing.dispatch import session_note

    first = route_turn("重构整个模块的接口")
    assert "SOFTWARE ENGINEERING" in first["note"]

    follow = route_turn("依然没有出现")
    assert "note" not in follow  # nothing in the fragment opens the band
    note = session_note(follow, latched=True)
    assert "coding session" in note
    assert "bug report" in note


def test_no_posture_note_before_any_engineering(engine):
    from routing.dispatch import session_note

    assert session_note(route_turn("依然没有出现"), latched=False) == ""


def test_machine_turn_never_gets_the_posture_note(engine):
    """A background-process notice must not be told 'this is a coding session'."""
    from routing.dispatch import session_note

    assert session_note(route_turn(_BACKGROUND_BATCH), latched=True) == ""


def test_note_is_suppressed_when_the_tool_is_not_loaded(engine):
    """A note naming a tool the session lacks is worse than no note: the model reads
    "run it through `code_engine`", finds no such tool, and reports the routing as broken
    while editing by hand — which is what a CLI session did."""
    from routing.dispatch import session_note

    engineering = route_turn("重构整个模块的接口")
    assert engineering["note"]  # the route did produce one

    assert session_note(engineering, latched=True, engine_available=False) == ""
    assert session_note(engineering, latched=True, engine_available=True) != ""
