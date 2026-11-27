"""Task Router: routing is by task nature, not by file type (PAF §10)."""

from __future__ import annotations

import pytest

from routing.task_router import (
    SCOPE_AMPLIFIERS,
    VERIFICATION_MARKERS,
    TaskCategory,
    classify,
    route,
)


def category(instruction: str, **kwargs) -> str:
    return classify(instruction, **kwargs).category.value


# ---------------------------------------------------------------------------
# the three bands
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "instruction",
    [
        "what is the weather in tokyo",
        "explain how the handler works",
        "summarise this article for me",
        "write a doc file explaining the architecture",
        "what does this error mean",
        "今天天气怎么样",
    ],
)
def test_general_band_covers_non_engineering_work(instruction):
    assert category(instruction) == TaskCategory.GENERAL.value


@pytest.mark.parametrize(
    "instruction",
    [
        "add a version field to the HTTP handler",
        "fix the typo in config.yaml",
        "修复这个报错",
        "this line is wrong, correct it",
        "update the README",
    ],
)
def test_simple_coding_band_covers_local_edits(instruction):
    assert category(instruction) == TaskCategory.SIMPLE_CODING.value


@pytest.mark.parametrize(
    "instruction",
    [
        "refactor the planner",
        "rename handle_request to handle",
        "migrate the settings module off the old config",
        "fix the failing unit test in src/api.py",
        "extract the validation logic into its own package",
        "请实现一个新的接口并补充单元测试",
        "重构整个模块",
    ],
)
def test_engineering_band_covers_wide_changes(instruction):
    assert category(instruction) == TaskCategory.SOFTWARE_ENGINEERING.value


def test_only_engineering_uses_the_code_engine():
    assert classify("refactor the planner").uses_code_engine is True
    assert classify("add a version field to the handler").uses_code_engine is False
    assert classify("what is a monad").uses_code_engine is False


# ---------------------------------------------------------------------------
# the axes that separate the coding bands
# ---------------------------------------------------------------------------


def test_scope_amplifier_promotes_a_local_edit_to_engineering():
    local = classify("add the field to the handler")
    wide = classify("add the field to the handler and rename it across the api")

    assert local.category is TaskCategory.SIMPLE_CODING
    assert wide.category is TaskCategory.SOFTWARE_ENGINEERING
    assert wide.scope_signals


def test_verification_marker_promotes_to_engineering():
    result = classify("fix the parser and run the tests")

    assert result.category is TaskCategory.SOFTWARE_ENGINEERING
    assert "test" in " ".join(result.verification_signals)


def test_two_targets_promote_to_engineering_but_one_does_not():
    one = classify("fix src/api.py")
    two = classify("fix src/api.py and src/db.py")

    assert one.category is TaskCategory.SIMPLE_CODING
    assert two.category is TaskCategory.SOFTWARE_ENGINEERING
    assert len(two.targets) == 2


def test_identifier_targets_count_as_targets():
    result = classify("update handle_request and serialise_user")

    assert result.category is TaskCategory.SOFTWARE_ENGINEERING
    assert any(t.startswith("symbol:") for t in result.targets)


def test_relevant_files_hint_can_raise_the_band():
    without_hint = classify("fix the handler")
    with_hint = classify("fix the handler", relevant_files=4)

    assert without_hint.category is TaskCategory.SIMPLE_CODING
    assert with_hint.category is TaskCategory.SOFTWARE_ENGINEERING


def test_relevant_files_hint_never_lowers_the_band():
    """A caller with no search results must not demote an obvious refactor."""
    assert classify("refactor the planner", relevant_files=0).category is TaskCategory.SOFTWARE_ENGINEERING


def test_negation_keeps_the_general_band():
    assert classify("just explain, don't change anything").category is TaskCategory.GENERAL


# ---------------------------------------------------------------------------
# the decision is explainable
# ---------------------------------------------------------------------------


def test_route_records_its_evidence():
    result = classify("rename handle_request to handle and run the tests")

    assert result.category is TaskCategory.SOFTWARE_ENGINEERING
    assert "rename" in result.scope_signals
    assert result.targets
    assert result.reason
    assert "verb:" in result.reason


def test_route_wire_shape():
    payload = classify("refactor the planner").wire()

    assert payload["category"] == TaskCategory.SOFTWARE_ENGINEERING.value
    assert payload["uses_code_engine"] is True
    assert "intent" in payload
    assert payload["intent"]["is_coding"] is True


def test_route_alias_matches_classify():
    assert route("refactor the planner").category is classify("refactor the planner").category


def test_vocabularies_are_non_empty_and_lowercase():
    for needle in (*SCOPE_AMPLIFIERS, *VERIFICATION_MARKERS):
        assert needle == needle.lower()


def test_empty_instruction_is_general():
    assert classify("").category is TaskCategory.GENERAL
    assert classify("   ").category is TaskCategory.GENERAL


def test_product_language_feature_request_routes_to_engine():
    """A feature described in product language names no source file and no `refactor`,
    so the router used to score it `simple_coding` and the Code Engine was never warmed.
    A feature is definitionally multi-layer: channel + UI + transport + tests."""
    instruction = (
        r"修改 grok\minAgent，新增功能/网站域名或者ip地址，当用户输入/以及后续的域名或者IP地址"
        "包括端口后，直接获取对应网站的内容，并在会话中以浏览器pad的形式回显。"
    )
    result = classify(instruction)

    assert result.category is TaskCategory.SOFTWARE_ENGINEERING
    assert result.uses_code_engine is True
    assert "功能" in result.scope_signals


def test_feature_noun_alone_does_not_rescue_a_question():
    """The amplifier only applies after an edit verb opens the coding band."""
    assert classify("这个功能是做什么的？").category is TaskCategory.GENERAL


def test_defect_report_with_a_code_noun_is_engineering():
    """A bug report names no imperative: the user ran it, saw it fail, and wants it fixed.
    Locating the path is the work, so the band is engineering even for a three-line diff."""
    result = classify("检查代码，输入 /www.baidu.com 并没有在会话中显示出网页的内容")

    assert result.category is TaskCategory.SOFTWARE_ENGINEERING
    assert result.defect_signals
    assert "defect:" in result.reason


def test_defect_phrase_without_a_code_noun_stays_general():
    assert classify("今天没有显示太阳").category is TaskCategory.GENERAL


def test_defect_shaped_prose_about_a_non_code_subject_stays_general():
    """`不同` … `显示` matches the regex; the code-noun gate is what keeps it out."""
    assert classify("不同的浏览器显示效果不一样").category is TaskCategory.GENERAL


def test_english_defect_report_is_engineering():
    result = classify("the handler does not work, it never loads")
    assert result.category is TaskCategory.SOFTWARE_ENGINEERING


def test_multi_clause_change_request_is_engineering():
    """A request that spells out three separate parts is describing a multi-surface change,
    not one edit — even when no single word says `refactor`."""
    result = classify(
        "修改代码，让页面高度是现在的2倍，同时新增一个在新tab中打开，对于带 -p 参数打开的页面，"
        "若点击其中连接，新打开的"
    )

    assert result.category is TaskCategory.SOFTWARE_ENGINEERING
    assert "clauses" in result.reason
    assert "参数" in result.scope_signals


def test_new_parameter_is_engineering():
    """A new flag reaches the parser, the IPC surface, the i18n strings and the tests."""
    result = classify("新增命令参数 -n 表示在新 tab 打开")
    assert result.category is TaskCategory.SOFTWARE_ENGINEERING


def test_single_clause_edit_stays_simple_coding():
    """The clause rule must not sweep a tight one-liner into the engine."""
    assert classify("add a version field to the HTTP handler").category is TaskCategory.SIMPLE_CODING


def test_bare_url_is_not_a_task():
    assert classify("www.baidu.com").category is TaskCategory.GENERAL
