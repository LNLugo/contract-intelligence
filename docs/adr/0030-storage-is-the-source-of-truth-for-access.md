# ADR-0030: Storage is the source of truth for access and existence; the index is reconciled to it

- **Status:** Accepted, verified live 2026-12-04
- **Date:** 2026-12-04
- **Phase:** Hardening (freshness)

## Context
The README's freshness section found two gaps in how changes reach answers:
1. **Permission changes.** `allowed_groups` was read from upload metadata only at ingestion. A group removed later kept access until the file was re-ingested. That is a security gap, not only a freshness gap.
2. **Deletions.** The pipeline listened only for `BlobCreated`; a deleted contract stayed searchable.

Reading the code to fix them showed a third problem: the 50 evaluation contracts, indexed by `batch_ingest.py`, had **no access groups in storage** at all. Their groups were computed in code at index time. Storage could not become the source of truth until that was fixed, and a naive "fail closed on missing groups" sync would have removed every evaluation contract from search.

Event-driven sync is not enough on its own: Event Grid has no event for a metadata change, and an event can be missed. Something has to compare the two stores.

## Options considered
| Option | Gains | Costs |
|---|---|---|
| Re-ingest on every permission change | Reuses the pipeline | Re-extracts and re-embeds a whole contract to change one field; slow and costly |
| Event-driven only (BlobDeleted, a change event) | Immediate | No event exists for metadata changes; a missed event leaves drift forever |
| **Immediate write path plus a nightly reconcile, storage authoritative** | Immediate when changed through the tool; converges for anything else within a day | Up to 24 h for changes made outside the tool |

## Decision
- **Storage is authoritative.** A PDF in `contracts-raw` with valid `allowed_groups` is searchable by those groups. A PDF without valid groups is searchable by nobody. A document in the index with no PDF in storage is deleted.
- **Access changes are a one-field merge** on every chunk of the document (`allowed_groups`), with no re-extraction or re-embedding.
- **Revocation empties the groups rather than deleting chunks.** An empty collection matches no access filter, so the document is unreachable, and restoring access later is another one-field merge. Revocations are applied before grants.
- **Immediate path:** `ingestion/set_access.py` writes storage first, then the index. If the index write fails, the nightly run converges it.
- **Nightly reconcile:** a timer in the ingestion Function at 06:00 UTC (`reconcile_access`) runs the same plan and apply; `ingestion/reconcile.py` runs it on demand, dry run by default.
- **Blast-radius guard:** a plan that would revoke or delete more than 10% of indexed documents (minimum 2) is refused, nothing is changed, and the refusal is logged as an error: the signal to alert on. `--force` overrides it on the command line only, never in the timer. An empty storage listing is always refused.
- **Invalid group names fail closed:** the same pattern the retriever enforces; a document whose metadata cannot be trusted gets no groups.
- **One-time backfill** writes the evaluation contracts' groups into storage, using the rule they were indexed with (`batch_ingest.access_for`), before the first apply.

## Verified (2026-12-04)
First dry run planned 50 revocations (the evaluation contracts had no groups in storage); after the backfill: 51 synced, 0 revoked, 0 orphans. Apply: 1,241 chunks synced. Live test: procurement removed from one contract went from 5 hits to 0 at once, legal kept 5; restored.

## Update (2026-12-07): the nightly timer does not fire
The `reconcile_access` timer deployed and synced, but no scheduled run appeared in Application Insights on two consecutive nights; the host did not start at all until a manual call woke it, and that manual run succeeded (51 synced, 1,241 chunks, 3.5 s). Timer triggers on Flex Consumption depend on a running host, and Microsoft's Q&A shows the same symptom for others. Decision: stop debugging the timer. The reconcile logic, permissions and guard are proven; only the scheduler is unreliable.
- Until fixed, the reconcile runs manually after bulk changes; `set_access.py` remains the immediate path and does not depend on the timer.
- Fix, when taken up: a Container Apps cron job runs the reconcile, and a missed-run alert fires if no `reconcile done` line appears in 26 hours. The alert comes first, so a silent failure cannot recur unnoticed.

## Consequences
- A removed group loses access in seconds through `set_access.py`, or within a day for any other change to storage.
- Deleted contracts leave the index within a day. Immediate deletion needs the blob path stored on each chunk (a schema change); the reconcile is the backstop either way.
- Every run writes every document's groups, about 1,240 chunk merges at this size. At larger scale, add a retrievable hash of the groups to skip documents that already match.
- Not covered here: **amended contracts** (a changed file is a new document and the old version stays searchable). That needs a contract ID linking versions and a "current" filter in the query: the next freshness ADR.
- Production would sync from the source document system's permissions rather than storage metadata; the plan/apply logic is the same with a different source.

## Interview angle
"Storage is the source of truth for who can see a contract, and the index is reconciled to it: immediately when access changes through the tool, and nightly for anything else. Revoking access empties the group list instead of deleting chunks, so it's instant and reversible. And the job refuses to revoke more than 10% at once, because the first dry run would have locked every evaluation contract out of search."
