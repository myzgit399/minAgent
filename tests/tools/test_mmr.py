"""Tests for tools.tool_mmr (MMR diversity re-ranking)."""

import pytest

from tools.tool_mmr import jaccard_similarity, mmr_rerank, tokenize


def _candidates():
    return [
        {"id": "a", "snippet": "rust async programming patterns", "score": 1.0},
        {"id": "b", "snippet": "rust async programming tutorial", "score": 0.95},
        {"id": "c", "snippet": "python web framework flask", "score": 0.9},
    ]


def _ids(items):
    return [item["id"] for item in items]


def test_disabled_is_noop():
    items = _candidates()
    assert _ids(mmr_rerank(items, enabled=False)) == ["a", "b", "c"]


def test_lambda_one_is_noop():
    assert _ids(mmr_rerank(_candidates(), lambda_=1.0)) == ["a", "b", "c"]


def test_single_result_unchanged():
    assert _ids(mmr_rerank([_candidates()[0]], lambda_=0.7)) == ["a"]


def test_input_not_mutated():
    items = _candidates()
    original = [dict(c) for c in items]
    result = mmr_rerank(items, lambda_=0.5)
    assert items == original
    assert result is not items


def test_diverse_candidate_promoted():
    # "b" is near-duplicate of "a"; MMR should promote distinct "c" to slot 2.
    assert _ids(mmr_rerank(_candidates(), lambda_=0.5)) == ["a", "c", "b"]


def test_identical_snippets_penalized():
    items = [
        {"id": "a", "snippet": "exact same content here", "score": 1.0},
        {"id": "b", "snippet": "exact same content here", "score": 0.99},
        {"id": "c", "snippet": "completely different topic", "score": 0.5},
    ]
    result = _ids(mmr_rerank(items, lambda_=0.5))
    assert result[0] == "a"
    assert result[1] == "c", "different result should beat identical duplicate"


def test_case_insensitive_similarity():
    items = [
        {"id": "a", "snippet": "Rust Async Programming", "score": 1.0},
        {"id": "b", "snippet": "rust async programming", "score": 0.95},
        {"id": "c", "snippet": "Python Web Framework", "score": 0.9},
    ]
    result = _ids(mmr_rerank(items, lambda_=0.5))
    assert result[:2] == ["a", "c"], "case-only difference must count as redundant"


def test_ranks_on_explicit_relevance_not_clamped_score():
    # Both scores clamp to 1.0 but the true relevance favors "high" (2nd input).
    items = [
        {"id": "low", "snippet": "alpha topic one", "score": 1.0},
        {"id": "high", "snippet": "beta subject two", "score": 1.0},
    ]
    result = _ids(mmr_rerank(items, relevance=[1.0, 1.25], lambda_=0.7))
    assert result == ["high", "low"]


def test_misaligned_relevance_raises():
    with pytest.raises(ValueError):
        mmr_rerank(_candidates(), relevance=[1.0])


def test_preserves_count_and_fields():
    items = _candidates()
    result = mmr_rerank(items, lambda_=0.7)
    assert len(result) == len(items)
    assert {c["id"] for c in result} == {"a", "b", "c"}
    assert all(c["score"] > 0 for c in result)


def test_custom_snippet_key_and_zero_lambda():
    items = [
        {"id": "a", "text": "same words same words", "relevance": 1.0},
        {"id": "b", "text": "same words same words", "relevance": 0.9},
        {"id": "c", "text": "totally unrelated here", "relevance": 0.8},
    ]
    result = _ids(mmr_rerank(items, lambda_=0.0, snippet_key="text"))
    # First pick is always the top-relevance seed; diversity decides slot 2.
    assert result[0] == "a"
    assert result[1] == "c", "pure diversity should put the distinct item second"


def test_lambda_clamped():
    # Out-of-range lambda is clamped, not rejected.
    assert len(mmr_rerank(_candidates(), lambda_=5.0)) == 3
    assert len(mmr_rerank(_candidates(), lambda_=-1.0)) == 3


# --- pure helpers ----------------------------------------------------------


def test_tokenize_lowercases_and_splits():
    assert tokenize("Hello, world! rust_code") == {"hello", "world", "rust_code"}
    assert tokenize("RUST") == tokenize("rust")


def test_jaccard_cases():
    assert jaccard_similarity({"rust", "async"}, {"rust", "async"}) == 1.0
    assert jaccard_similarity({"rust", "async"}, {"python", "web"}) == 0.0
    assert jaccard_similarity({"rust", "async", "programming"},
                              {"rust", "web", "programming"}) == pytest.approx(0.5)
    assert jaccard_similarity(set(), set()) == 1.0
    assert jaccard_similarity({"rust"}, set()) == 0.0
