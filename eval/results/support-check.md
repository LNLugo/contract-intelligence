# Support check: same answers with and without the judge (ADR-0031)

- **Date:** 2026-12-07 · **Script:** `eval/support_ab.py` · **Deployment:** `gpt-5.4-mini-eval` (generator and judge)
- **Design:** paired. One retrieval and one answer per question; the judge is applied to those same answers, scored three ways: today's system, judge rejection as "not found", judge rejection as a reviewer decision.
- **Discipline:** three development runs on the 20 development contracts; the design was frozen (category judge, disagreement to a reviewer) before one run on the 30-contract final set.

## Final test (300 questions, 30 contracts never used to develop)
Raw: `support-ab-category-rest30-20261207-104917.json`

| | Without | Judge → reviewer (adopted) | Judge → "not found" |
|---|---|---|---|
| Correct | 248 | 246 | 261 |
| Missed | 16 | 16 | 18 |
| False claims | 27 | **12** | 12 |
| Abstain / reviewer | 9 | 26 | 9 |

Judge verdicts on 414 findings: 317 supported, 97 not supported. Fixed 15 false claims, broke 2 correct answers (exact McNemar p ≈ 0.002). Judge tokens 487,450 of 1,806,139 in total.

## Development runs (200 questions each)
| Run | Judge prompt | Base false claims | Fixed | Broken | Raw |
|---|---|---|---|---|---|
| 1 | claim support | 15 | 2 | 0 | `support-ab-all20-20261207-102133.json` |
| 2 | category | 13 | 6 | 3 | `support-ab-category-all20-20261207-103128.json` |
| 3 | category, contradiction removed | 16 | 10 | 6 | `support-ab-category-all20-20261207-103959.json` |

## What the errors showed
- **Run 1:** the false claims the judge kept were accurate statements filed under the wrong category: exclusivity as Non-Compete, termination for breach as Cap On Liability, a fixed term as Renewal Term, warrants as License Grant. A claim-support judge agrees with them.
- **Run 2:** one near-miss example in the prompt ("a territory limit is not a non-compete") contradicted the approved definition, which includes geographic restrictions. Removed in run 3; the prompt now states that the definition wins.
- **Run 3:** 4 of the 6 broken answers were Cap On Liability with a consequential-damages exclusion: a boundary question for Legal, not a prompt fix.
- **Final:** several kept false claims look like label errors: Quaker Chemical and Western Copper are titled "Non-Competition Agreement" and counted false under Exclusivity; other restrictions fit the Non-Compete definition but are labelled absent.

## Not shown here
- Latency in the API (the judge runs in parallel across findings; one extra call).
- A judge from a different model family.
