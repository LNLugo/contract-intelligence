import math
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ranking_metrics import dcg, ndcg_at, recall_at, rr  # noqa: E402


def test_recall_is_a_hit_within_k():
    assert recall_at([0, 0, 1], 3) == 1.0
    assert recall_at([0, 0, 1], 2) == 0.0
    assert recall_at([], 5) == 0.0


def test_reciprocal_rank_uses_the_first_relevant_chunk():
    assert rr([0, 1, 1]) == 0.5
    assert rr([0, 0, 0]) == 0.0


def test_perfect_ranking_scores_one():
    assert ndcg_at([1, 1, 0, 0], 5, 2) == pytest.approx(1.0)


def test_relevant_chunk_at_rank_two_of_one():
    assert ndcg_at([0, 1, 0], 5, 1) == pytest.approx(1 / math.log2(3))


def test_relevant_chunk_ranked_below_k_scores_zero():
    assert ndcg_at([0, 0, 0, 0, 0, 1], 5, 1) == 0.0


def test_second_relevant_chunk_missing_from_top_k_lowers_ndcg_but_not_recall():
    rel = [1, 0, 0, 0, 0, 1]
    assert recall_at(rel, 5) == 1.0
    assert ndcg_at(rel, 5, 2) == pytest.approx(1 / (1 + 1 / math.log2(3)))


def test_ideal_counts_relevant_chunks_beyond_k():
    # 10 relevant chunks: the ideal top 5 is all relevant, so 5 relevant out of 5 scores 1
    assert ndcg_at([1] * 5, 5, 10) == pytest.approx(1.0)
    assert dcg([1] * 10, 5) == dcg([1] * 5, 5)


def test_nothing_relevant_is_undefined():
    with pytest.raises(ValueError):
        ndcg_at([0, 0], 5, 0)
