# ADR-0035: Every answer is recorded, source to answer, before it is released

- **Status:** Proposed (built and unit-tested; waits for the live check below)
- **Date:** 2026-12-17
- **Phase:** Governance 2, control C3
- **Builds on:** ADR-0020 and ADR-0029 (citation check), ADR-0023 (side channels), ADR-0031 (support check)

## Context
The audit line for a question records counts: how many files were cited, how many quotes passed. It does not record which chunks, which model version or which prompt. A past answer could not be explained or checked again.

A second problem made it worse. A chunk ID is the document ID plus its position. Re-chunking a contract puts different text behind the same ID, so a saved chunk ID could later point to the wrong clause without any warning.

## Options considered
| Option | Gains | Costs |
|---|---|---|
| Add chunk IDs to the audit log | Small change | IDs can change meaning; logs last 30 days |
| Observability traces (OpenTelemetry, Langfuse) | Good tooling | Can be sampled or expire; a tool for debugging, not evidence |
| PostgreSQL tables | Easy to query | The API has no network path to the database, and opening one was deferred on purpose (ADR-0011) |
| **One JSON record per question in its own data lake container** | Uses the API's managed identity; can be made immutable; loads into Delta tables later | Needs a separate store with contract-level access |

## Decision
1. **Record first, then release.** If the record cannot be built or stored, the API returns 503 and no answer.
2. **The record is self-contained.** It holds the text of the chunks sent to the model, with a hash, plus the ID, rank, score and hash of every other candidate.
3. **Every proposed finding is kept, with its outcome:** released, judge rejected, citation failed, sent to a reviewer, or cited to explain an absence.
4. **Everything that can change an answer is recorded:** code version, model deployment and reported version, prompt and judge prompt hashes, taxonomy version, reranking, and embedding model.
5. **The vendor values used are copied in,** because the vendor system is read live.
6. **Create-only writes.** A record is never overwritten.
7. **The checker does not trust the record.** `eval/trace_check.py` runs the citation check again on the stored text.
8. **Chunks carry lineage fields** (`text_sha256`, `chunking_version`, `embedding_version`) once `infra/04c` has run.

## Consequences
- Answering now depends on storage. That is intended: an answer that cannot be explained should not be released.
- The records hold contract text and questions. They need the same protection as the contracts, and there is no API to read them. The application log gets only the trace ID and part of the hash.
- **Deleting a contract does not delete its text from old records.** Evidence and deletion pull in opposite directions. Legal decides the retention period (control C12 and the privacy assessment).
- The record hash detects accidental or partial change. It does not stop someone who can rewrite both. That needs the immutability policy (`infra/10 -RetentionDays`).
- The runtime role can also delete. Until a retention policy is active, the API's identity could remove a record.
- `TRACE_SINK=off` is the default for local runs and evaluation. The deployment script sets `blob`.
- Rerunning a record will not give identical wording. It proves what the answer rested on, not that the model would say it again.

## Evidence
34 tests for the trace record, 10 of them planted faults with the record hash recomputed, as a careful forger would do. All are caught.

## Accepted when
- 20 questions through the deployed API produce 20 records, and `trace_check.py --download` reports C3 PASS.
- With the role removed, `/ask` returns 503 and no answer.
- Added latency at p50 and p95 is recorded.
