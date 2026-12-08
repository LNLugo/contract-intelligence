"""Ranking metrics over binary relevance lists (1 = the chunk holds the lawyer-labelled clause).

Used by retrieval_eval.py. Pure functions so they can be tested without Azure.

  recall_at(rel, k)   1 if any relevant chunk is in the top k, else 0 ("hit rate"; a query
                      asks whether the clause was found, not how many of its chunks were)
  rr(rel)             reciprocal rank of the first relevant chunk, 0 if none; MRR is its mean
  ndcg_at(rel, k, n)  binary nDCG: DCG of the ranking over the DCG of a perfect ranking that
                      puts all n relevant chunks first. Rewards ranking every relevant chunk
                      high, which matters when a clause spans more than one chunk.
"""
import math


def recall_at(rel: list[int], k: int) -> float:
    return 1.0 if any(rel[:k]) else 0.0


def rr(rel: list[int]) -> float:
    for i, r in enumerate(rel, 1):
        if r:
            return 1.0 / i
    return 0.0


def dcg(rel: list[int], k: int) -> float:
    return sum(r / math.log2(i + 1) for i, r in enumerate(rel[:k], 1))


def ndcg_at(rel: list[int], k: int, n_relevant: int) -> float:
    """n_relevant: how many relevant chunks exist for this query (at least those in rel).
    0 relevant means the metric is undefined for this query; callers skip it."""
    if n_relevant <= 0:
        raise ValueError("nDCG is undefined when nothing is relevant")
    ideal = dcg([1] * n_relevant, k)
    return dcg(rel, k) / ideal
