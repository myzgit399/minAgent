"""Tests for /setlines: the shared display line window (0 = unlimited)."""

import re

from hermes_cli.cli_commands_mixin import CLICommandsMixin


def _content(rows):
    plain = [re.sub(r"\x1b\[[0-9;]*m", "", str(r)).strip() for r in rows]
    return [p for p in plain if p in ("a", "b", "c", "d")]


def test_default_line_window_is_ten():
    import agent.display as d

    assert d.get_line_window() == 10


def test_set_line_window_zero_is_unlimited_and_negatives_clamp():
    import agent.display as d

    d.set_line_window(0)
    assert d.get_line_window() == 0
    d.set_line_window(-3)
    assert d.get_line_window() == 0
    d.set_line_window(7)
    assert d.get_line_window() == 7
    d.set_line_window(10)  # restore


def test_reasoning_recap_honours_line_window():
    import agent.display as d
    from hermes_cli.cli_modern_layout import thought_rows

    d.set_line_window(2)
    rows = thought_rows(None, "a\nb\nc\nd", full=False)
    assert _content(rows) == ["a", "b"]
    d.set_line_window(0)
    rows = thought_rows(None, "a\nb\nc\nd", full=False)
    assert _content(rows) == ["a", "b", "c", "d"]
    d.set_line_window(10)


def test_inline_diff_honours_line_window():
    import agent.display as d
    import re

    diff = (
        "--- a/x.py\n+++ b/x.py\n"
        + "".join(f"@@ -{i},1 +{i},1 @@\n-old{i}\n+new{i}\n" for i in range(1, 6))
    )
    d.set_line_window(2)
    limited = d._summarize_rendered_diff_sections(diff)
    d.set_line_window(0)
    full = d._summarize_rendered_diff_sections(diff)
    assert len(full) > len(limited)
    assert any("omitted" in re.sub(r"\x1b\[[0-9;]*m", "", s) for s in limited)
    d.set_line_window(10)


def test_setlines_command_registered_cli_only():
    from hermes_cli.commands import resolve_command

    cmd = resolve_command("setlines")
    assert cmd is not None
    assert cmd.name == "setlines"
    assert cmd.cli_only is True


def test_setlines_handler_sets_and_persists(monkeypatch):
    from hermes_cli import cli_commands_mixin as m
    import agent.display as d

    saved = {}
    monkeypatch.setattr(m, "_save", lambda k, v: saved.__setitem__(k, v))
    monkeypatch.setattr(m, "_cp", lambda *a, **k: None)
    monkeypatch.setattr(m, "_accent_line", lambda s: s)
    monkeypatch.setattr(m, "_dim_line", lambda s: s)
    monkeypatch.setattr(m, "_command_arg", lambda cmd: cmd.split(None, 1)[1] if " " in cmd else "")

    inst = CLICommandsMixin.__new__(CLICommandsMixin)
    inst.line_window = 10
    inst._handle_setlines_command("/setlines 5")
    assert inst.line_window == 5
    assert d.get_line_window() == 5
    assert saved.get("display.line_window") == 5

    inst._handle_setlines_command("/setlines 0")
    assert inst.line_window == 0
    assert d.get_line_window() == 0
    d.set_line_window(10)
