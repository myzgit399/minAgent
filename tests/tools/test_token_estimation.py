"""Token estimation for deferred-tool schemas (structure-aware, no third-party tokenizer).

 ``estimate_tokens_from_schemas`` upgrades the old chars/4 rule with a BPE-
 calibrated estimator: schema keywords count as one token, ASCII words merge
 at ~12 chars/token, digits at ~2, punctuation runs at ~4, CJK is ~1
 token/codepoint and other non-ASCII ~2 UTF-8 bytes/token. Output remains an
 ``int`` and the function signature is unchanged.
"""
from __future__ import annotations

import math

import pytest

from tools.tool_search import _estimate_text_tokens, estimate_tokens_from_schemas


# Reference token counts from o200k_base (tiktoken 0.12.0), the BPE used by
# o-series/GPT-4o and a close proxy for xAI/Qwen2.5. They are pinned here as
# plain integers -- the estimator itself must stay dependency-free.
_LONG_DESC = (
    "Search the web for the latest news about artificial intelligence and "
    "return a concise summary"
)
_KNOWN_TEXTS = [
    (_LONG_DESC, 15),  # chars/4 = 24: 9 tokens over
    ('{"description":"Search the web for the latest news about artificial '
     'intelligence and return a concise summary."}', 20),  # chars/4 = 28
    ('{"query":"你好世界","types":["cs.AI","cs.LG"]}', 17),  # chars/4 = 11: under-counts
    ("Search the web for the latest news", 7),  # chars/4 = 9
    ("a" * 48, 6),  # chars/4 = 12: long repetition merges aggressively
]


def _td(name: str, description: str) -> dict:
    return {
        "type": "function",
        "function": {"name": name, "description": description,
                     "parameters": {"type": "object", "properties": {}, "required": []}},
    }


class TestEstimateTextTokens:

    @pytest.mark.parametrize("text,real", _KNOWN_TEXTS)
    def test_closer_to_real_than_chars_over_four(self, text, real):
        estimate = _estimate_text_tokens(text)
        chars_over_four = math.ceil(len(text) / 4)
        assert abs(estimate - real) < abs(chars_over_four - real), (
            f"{text[:40]!r}: estimate={estimate} chars/4={chars_over_four} real={real}")

    def test_monotonic_in_description_length(self):
        estimates = [
            _estimate_text_tokens(_LONG_DESC[:cut]) for cut in range(10, len(_LONG_DESC) + 1, 10)
        ]
        assert estimates == sorted(estimates)
        assert estimates[-1] > estimates[0]

    @pytest.mark.parametrize("empty", ["", None])
    def test_empty_input(self, empty):
        assert _estimate_text_tokens(empty or "") == 0
        assert estimate_tokens_from_schemas([]) == 0

    @pytest.mark.parametrize("bad", [
        {"type": "function", "function": {"name": "x", "schema": object()}},  # unserializable
        {"type": "function", "function": {"name": "x", "schema": {1, 2}}},    # set
        "not-a-dict",  # wrong type altogether
        None,
    ])
    def test_malformed_input_does_not_raise(self, bad):
        estimate = estimate_tokens_from_schemas([bad])
        assert isinstance(estimate, int) and estimate >= 0


class TestEstimateTokensFromSchemas:

    def test_scales_with_tool_count(self):
        one = estimate_tokens_from_schemas([_td("one", _LONG_DESC)])
        three = estimate_tokens_from_schemas([_td(f"tool_{i}", _LONG_DESC) for i in range(3)])
        assert three > one

    def test_cjk_schema_is_counted_densely(self):
        ascii_schema = _td("search", "Read a file from disk")
        cjk_schema = _td("search", "读取文件内容，支持绝对路径和行号偏移。")
        assert estimate_tokens_from_schemas([cjk_schema]) > estimate_tokens_from_schemas([ascii_schema])

    def test_deferrable_threshold_semantics_unchanged(self):
        from tools.tool_search import ToolSearchConfig, should_activate
        cfg = ToolSearchConfig.from_raw({"enabled": "on"})
        assert should_activate(cfg, 0, 200_000) is False
        assert should_activate(cfg, 1, 200_000) is True
