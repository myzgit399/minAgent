"""Maximal Marginal Relevance (MMR) diversity re-ranking — pure, zero-dependency helper.

Native port of grok build's ``xai-grok-memory/src/mmr.rs``. Without MMR, several
retrieved candidates about the same topic crowd the top of the result list.
MMR penalizes redundancy by greedily selecting results that balance relevance
against diversity:

    MMR(d) = lambda * relevance(d) - (1 - lambda) * max_similarity(d, selected)

Similarity is Jaccard over tokenized snippets (no embeddings needed), so this
works on any candidate list that carries a text snippet. Re-ranking is O(n^2),
which is fine for the small (typically < 20) candidate sets a retrieval layer
passes in.

The function is pure: it never mutates its inputs and returns a new list.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Optional, Sequence

__all__ = ["tokenize", "jaccard_similarity", "mmr_rerank"]

# Split on anything that is not a word character. Underscores are kept (matching
# grok's tokenizer), and stop words are intentionally NOT removed: similarity
# needs full token overlap, so dropping common words would distort the score.
_NON_WORD_RE = re.compile(r"\W+", re.UNICODE)


def tokenize(text: str) -> set[str]:
    """Lowercase and split ``text`` into a set of word tokens for Jaccard.

    Lowercasing happens here so "Rust" and "rust" compare equal — casing varies
    across markdown sources. Callers may also pre-lowercase; doing so twice is
    harmless.
    """
    return {tok for tok in _NON_WORD_RE.split(text.lower()) if tok}


def jaccard_similarity(a: set[str], b: set[str]) -> float:
    """Intersection size over union size. Both empty -> 1.0; one empty -> 0.0."""
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    inter = len(a & b)
    union = len(a) + len(b) - inter
    return inter / union if union else 0.0


def mmr_rerank(
    candidates: Iterable[dict[str, Any]],
    *,
    relevance: Optional[Sequence[float]] = None,
    lambda_: float = 0.7,
    enabled: bool = True,
    snippet_key: str = "snippet",
) -> list[dict[str, Any]]:
    """Return ``candidates`` reordered by MMR; inputs are left untouched.

    Args:
        candidates: Dicts, each carrying ``snippet_key`` (text used for Jaccard
            similarity) and, by default, a ``relevance`` or ``score`` number.
        relevance: Optional per-candidate relevance scores aligned with
            ``candidates``. Pass this when the stored score is clamped/saturated
            and the true relevance is held separately (as grok does). When
            omitted, each candidate's ``relevance`` field is used, falling back
            to ``score``, then to ``0.0``.
        lambda_: Trade-off in [0, 1]. 1.0 keeps pure relevance order (no
            diversification); 0.0 maximizes diversity. Values outside the
            range are clamped.
        enabled: When False, return the input order unchanged.
        snippet_key: Dict key holding the text to compare.

    Returns:
        A new list containing the same candidate objects in MMR order.
    """
    items = list(candidates)
    n = len(items)
    lam = min(1.0, max(0.0, float(lambda_)))
    if not enabled or n <= 1 or lam >= 1.0:
        return items

    if relevance is None:
        rel = [float(c.get("relevance", c.get("score", 0.0))) for c in items]
    else:
        rel = [float(x) for x in relevance]
        if len(rel) != n:
            raise ValueError("relevance must be aligned with candidates")

    lowered = [str(c.get(snippet_key, "") or "").lower() for c in items]
    token_cache = [tokenize(text) for text in lowered]

    max_score = max(rel)
    min_score = min(rel)
    span = max(max_score - min_score, 1e-12)

    selected: list[int] = []
    remaining = list(range(n))
    while remaining:
        best_pos = 0
        best_mmr = float("-inf")
        best_rel = float("-inf")
        for pos, candidate_idx in enumerate(remaining):
            candidate_rel = rel[candidate_idx]
            normalized = (candidate_rel - min_score) / span
            max_sim = 0.0
            if selected:
                cand_tokens = token_cache[candidate_idx]
                max_sim = max(
                    jaccard_similarity(cand_tokens, token_cache[chosen])
                    for chosen in selected
                )
            mmr_score = lam * normalized - (1.0 - lam) * max_sim
            if mmr_score > best_mmr or (
                mmr_score == best_mmr and candidate_rel > best_rel
            ):
                best_mmr = mmr_score
                best_pos = pos
                best_rel = candidate_rel
        selected.append(remaining.pop(best_pos))

    return [items[i] for i in selected]
