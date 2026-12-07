# ADR-0032: Only the current version of a contract is retrieved

- **Status:** Accepted, verified live 2026-12-07
- **Date:** 2026-12-07
- **Phase:** Hardening (freshness)

## Context
The freshness review found that an amended contract becomes a new document (its ID is a hash of the file), and **the old version stays searchable**. That is the most likely source of a wrong answer: a cited clause that has since changed. Nothing in the index linked two files as versions of one contract.

## Options considered
| Option | Gains | Costs |
|---|---|---|
| Delete the old version on upload of the new one | Simple | Loses history; a mistaken upload destroys the good version; no way back without re-ingestion |
| Overwrite the same document ID | Simple | Breaks the content-hash identity that makes reprocessing idempotent (ADR-0004) |
| **Link versions by a contract ID; mark older versions superseded; filter them out inside the query** | Old text is never retrieved, history is kept, reversible; same pattern as `allowed_groups` | Two new index fields; a short overlap while a new version is indexed |

## Decision
- Uploads may carry `contract_id` (the business ID that links versions) and `effective_date` metadata. A document without a valid `contract_id` stands alone and is never superseded.
- **Newest wins:** among indexed versions of a contract, the highest `effective_date` is current; without one, the file's creation time (not last-modified time, which metadata edits change). Ties go to the higher document ID, so the result is deterministic.
- Two index fields: `contract_id` and `superseded` (boolean, filterable). Older versions get `superseded = true`, a one-field merge, no re-embedding.
- **The retrieval filter excludes superseded chunks inside the query**: `allowed_groups/any(...) and not (superseded eq true)`. Chunks indexed before this change have `null`, which the filter treats as current.
- **Storage stays the source of truth (ADR-0030).** The Function settles versions right after it indexes a new one; the reconcile recomputes them for every contract, so a deleted newest version reinstates the previous one.
- **Hide before show:** when versions change, older ones are superseded before any is reinstated.
- A newest version that is not indexed yet does not supersede anything, so there is never a gap with no current version.
- Newly superseded documents count toward the reconcile's 10% blast-radius guard.

## Verified (2026-12-07, `eval/versions_live_test.py`, 6 of 6 checks)
Two small CUAD contracts uploaded through Event Grid and the Function as two versions of one demo contract: version 1 searchable (indexed in 21 s); version 2 searchable and version 1 hidden (`superseded`, 0 hits) right after version 2 was indexed (11 s); version 2's file deleted, reconcile: version 1 reinstated (4 chunks); cleanup left the index as before (51 documents).

## Consequences
- An amended contract replaces the old one in answers as soon as the new version is indexed; until then, the old version keeps answering.
- For a few seconds after a new version is indexed, both versions can be retrieved: the new one is written first, then the old one is hidden. The alternative order would leave a window with no version at all.
- Version history stays in storage and in the index; an audit can still show what an earlier answer was based on.
- `contract_id` comes from upload metadata. In production it comes from the source document system, which also decides what "effective" means (signature date, amendment date).
- Index change: `infra/04b-version-fields.ps1` adds the two fields to the live index. **It must run before the new API or Function code is deployed**, because the filter and the indexer reference the new fields.

## Interview angle
"An amended contract is a new file, so the old version used to stay searchable. Now versions share a contract ID, the newest is current, and older versions are filtered out inside the query, the same way permissions are. Nothing is deleted, so history and audit survive, and if the newest version is removed, the previous one comes back automatically."
