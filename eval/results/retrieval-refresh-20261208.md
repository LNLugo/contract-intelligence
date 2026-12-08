# Retrieval refresh with nDCG (2026-12-08)

Same 500 queries as the [Nov 9 baseline](baseline-slice1-retrieval.md): 50 contracts, 10 CUAD categories, 279 with the clause present. New this run: relevance marked at every position of the top 20, so Recall@8 and nDCG@5/@8 are reported alongside Recall@1/5/20 and MRR (`eval/retrieval_eval.py`, metrics in `eval/ranking_metrics.py`). Full tables: [retrieval-20261208-151646.md](retrieval-20261208-151646.md); per-query data in the matching JSON.

## Headline (all 279 present-clause queries)

| | R@1 | R@5 | R@8 | R@20 | MRR | nDCG@5 | nDCG@8 |
|---|---|---|---|---|---|---|---|
| Hybrid, Nov 9 | 66% | 92% | n/a | 98% | 0.77 | n/a | n/a |
| Hybrid, Dec 8 | 64% | 92% | 97% | 98% | 0.76 | 0.73 | 0.76 |
| Reranked, Nov 9 | 75% | 95% | n/a | n/a | 0.84 | n/a | n/a |
| Reranked, Dec 8 | 75% | 95% | 96% | 99% | 0.84 | 0.80 | 0.82 |

## By contract length, reranked (what the model sees)

| length | n | R@1 | R@5 | R@8 | R@20 | MRR | nDCG@5 | nDCG@8 |
|---|---|---|---|---|---|---|---|---|
| typical | 150 | 82% | 99% | 99% | 100% | 0.89 | 0.87 | 0.89 |
| long | 98 | 72% | 91% | 95% | 99% | 0.82 | 0.73 | 0.76 |
| very long | 31 | 52% | 84% | 84% | 90% | 0.63 | 0.62 | 0.66 |

## Findings

1. **The baseline reproduced.** Every overall figure is within 2 points of Nov 9, after a month of index changes (version filter, delete path, new fields). Those changes did not cost retrieval quality. The small hybrid differences (R@1 66% to 64%, very long R@5 84% to 81%) are the size of run-to-run variation, not a change worth acting on.
2. **Very long contracts have a recall problem, not a ranking problem.** Reranked R@5 and R@8 are both 84%, and R@20 is 90%: for 1 in 10 very long contracts the clause is not in the top 20 at all. Passing more chunks to the model (8 instead of 5) would add nothing there. The fix has to be in chunking or the query, which is what the clause-aware chunking experiment tests.
3. **nDCG sits below recall (0.80 against 95%).** The first chunk holding the clause is usually found, but the other chunks of the same clause rank lower. This matters for clauses that span chunks: Cap On Liability nDCG@5 0.70, Exclusivity 0.46. A model shown only part of a liability clause can miss a carve-out.
4. **The reranker mostly buys rank 1.** Rank-1 recall goes from 64% to 75%; top-5 only from 92% to 95%. Hybrid at 8 (97%) already beats reranked at 5 (95%).
5. **The reranker is still not uniformly better, reproduced from Nov 9.** Cap On Liability: R@5 89% hybrid against 86% reranked, R@8 97% against 89%. Non-Compete: R@1 40% against 27%. Cap On Liability is also the category with the open Legal boundary question, so it gets attention twice.
6. **Reranker scores still cannot decide absence.** Present median 2.30 (p10 1.96), absent median 1.96 (p90 2.35), the same as Nov 9. Absence stays a judgement made by the model reading the evidence (ADR-0009).

## Caveats

- One run. The noise floor for answers is 9%; for retrieval two runs a month apart agree within 2 points, which is the best estimate available.
- nDCG's ideal counts only the relevant chunks found in the top 20 of either ranking. For very long contracts with more than 20 chunks, a relevant chunk never retrieved is invisible to nDCG (it does show in R@20).
- Relevance is any 8-word run of the lawyer-labelled text, so a chunk holding only a few overflow words of a clause counts as fully relevant. This flatters nDCG slightly.
- For typical contracts (about 10 chunks) the top 5 is half the document, which inflates their recall; the long and very long rows are the meaningful test.
