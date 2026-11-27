"""Intent signals: is this instruction asking for a code change at all?"""

from __future__ import annotations

import pytest

from routing.intent import detect_coding_intent, looks_like_code_workspace


@pytest.mark.parametrize(
    "instruction",
    [
        "implement a version field in the HTTP handler",
        "fix the failing unit test in src/api.py",
        "refactor the planner and run the test suite",
        "帮我修复一下这个报错",
        "请实现一个新的接口并补充单元测试",
        "rename handle_request to handle",
    ],
)
def test_coding_instructions_are_detected(instruction):
    intent = detect_coding_intent(instruction)
    assert intent.is_coding is True, intent.reason
    assert intent.score >= 3
    assert any(signal.startswith("verb:") for signal in intent.signals)


@pytest.mark.parametrize(
    "instruction",
    [
        "what's the weather in Tokyo?",
        "summarise this article",
        "你好",
        "",
    ],
)
def test_non_coding_instructions_are_rejected(instruction):
    assert detect_coding_intent(instruction).is_coding is False


def test_mentioning_code_without_an_edit_verb_is_not_coding():
    intent = detect_coding_intent("what is a monad? is it a function?")
    assert intent.is_coding is False
    assert "asks for no change" in intent.reason


def test_negation_subtracts():
    plain = detect_coding_intent("refactor the handler")
    negated = detect_coding_intent("just explain the handler, don't change anything")
    assert plain.is_coding is True
    assert negated.score < plain.score
    assert any(signal.startswith("negation:") for signal in negated.signals)


def test_code_fence_and_source_paths_count():
    fenced = detect_coding_intent("why is this wrong?\n```python\nx = 1\n```")
    assert "code-fence" in fenced.signals

    pathed = detect_coding_intent("this breaks: src/demo/http_api.py")
    assert any(signal.startswith("path:") for signal in pathed.signals)


def test_project_markers_lower_the_bar(tmp_path):
    (tmp_path / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    assert looks_like_code_workspace(tmp_path) is True

    with_project = detect_coding_intent("update the api", cwd=tmp_path)
    without = detect_coding_intent("update the api", cwd=None)
    assert with_project.score > without.score
    assert any(signal.startswith("project:") for signal in with_project.signals)


def test_intent_wire_is_serialisable():
    payload = detect_coding_intent("fix the bug in api.py").wire()
    assert payload["is_coding"] is True
    assert set(payload) == {
        "is_coding",
        "score",
        "confidence",
        "signals",
        "project_path",
        "reason",
    }
