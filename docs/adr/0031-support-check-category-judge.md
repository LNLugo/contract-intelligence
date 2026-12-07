# ADR-0031: Support check: a judge that checks category fit, and sends disagreements to a reviewer

- **Status:** Accepted
- **Date:** 2026-12-07
- **Phase:** Answer quality

## Context
False claims were the largest error: 27 of 300 on the final test (a clause the lawyers marked absent reported as present). The strict citation check (ADR-0029) cannot catch them: every quote is real; the conclusion drawn from it is wrong. Category boundaries in the taxonomy did not help (ADR-0028, rejected).

## How it was decided
All runs are paired: retrieve once, generate once, then score the same answers with and without the judge, so run-to-run noise (about 9%) cannot affect the comparison. Development used the 20 development contracts only; the 30 final contracts were used once, after the design was frozen.

| Run | Set | Judge prompt | False claims fixed | Correct answers broken |
|---|---|---|---|---|
| 1 | development (200) | **claim:** "does the cited text support this claim?" | 2 of 15 | 0 |
| 2 | development (200) | **category:** never sees the claim; "does this text contain a clause of this category, as defined?" | 6 of 13 | 3 |
| 3 | development (200) | category, one example removed that contradicted the approved Non-Compete definition | 10 of 16 | 6 |
| **Final** | **final test (300)** | **category (frozen)** | **15 of 27** | **2** |

Run 1 showed why the obvious design fails: the remaining false claims are **category errors, not misreadings**. An exclusivity grant is filed as Non-Compete, a termination clause as Cap On Liability. The first model writes an accurate, narrow claim, so a judge asked whether the text supports the claim agrees. The category judge never sees the claim and cannot be anchored by it.

## Decision
- After the citation check, every finding of an ANSWERED result is judged, in parallel, by a model call that sees only the **approved taxonomy definition** of the question's category and the **full text of the clauses it cites**. It returns SUPPORTED or NOT_SUPPORTED with one sentence of reason.
- Findings the judge rejects are dropped. **If it rejects every finding, the answer goes to a reviewer (ABSTAIN)**, not to "not found": when the generator and the judge disagree, a person decides. This policy was frozen before the final run.
- The judge is not an agent: one call, no tools, no memory; code reads the verdict and routes.
- Fail-safe: a failed or unreadable judge call is UNVERIFIED and the finding is kept and counted; a broken judge never silently deletes an answer.
- Questions that map to no approved category are not judged, and the answer says so (`unchecked`).
- The audit line records verdict counts (`support=supported:2,not_supported:1`), never text.
- `SUPPORT_CHECK=off` reproduces earlier baselines; the paired evaluation scripts set it themselves.

## Result on the final test (300 questions, never used to develop)
| | Without | With, disagreement to reviewer (adopted) | With, disagreement as "not found" (measured alternative) |
|---|---|---|---|
| False claims | 27 | **12** | 12 |
| Missed | 16 | **16** | 18 |
| Correct | 248 | 246 | 261 |
| Sent to a reviewer | 9 | 26 | 9 |

15 fixed against 2 broken on the same answers: exact McNemar p ≈ 0.002, the first change in this project to clear the noise on the final set. The "not found" policy scored higher on correct answers here, but it was not chosen after seeing the final numbers; it is recorded as the alternative to revisit with Legal.

## Consequences
- About 37% more tokens per answered question (judge tokens 487K of 1.81M on the final run). Latency: one extra call, run in parallel across findings; not yet measured in the API.
- 5.7% more questions go to a reviewer. The review app (roadmap) is where they land.
- **Labels, not only the model:** several remaining false claims look like CUAD labelling errors. Agreements titled "Non-Competition Agreement" (Quaker Chemical, Western Copper) are counted false under Exclusivity; franchise and collaboration restrictions that fit the Non-Compete definition are labelled absent.
- **A boundary for Legal:** most broken answers on development data were Cap On Liability with an exclusion of consequential damages. The approved definition says "maximum amount for recovery or a time limit"; the CUAD lawyers counted damage-type exclusions as a cap. Legal decides; the prompt is not patched to fit the labels.
- The judge uses the same model family as the generator. A different family would make shared blind spots less likely; not available on this subscription.

## Interview angle
"My first judge asked whether the quote supported the claim, and it fixed 2 of 15 false claims, because the claims were accurate, just filed under the wrong category. So I changed the question: the judge never sees the claim, only the category definition and the cited text. On the held-out set that cut false claims from 27 to 12 with no new misses, and when the two models disagree, a person decides."
