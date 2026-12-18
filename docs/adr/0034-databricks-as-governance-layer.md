# ADR-0034: Databricks holds the governance record; Azure keeps answering and enforcing

- **Status:** Proposed (waits for the workspace checks below)
- **Date:** 2026-12-17
- **Phase:** Governance 1

## Context
The project adds a governance layer: catalog, lineage, data quality, classification and control evidence. Unity Catalog covers these. The question is whether it should also sit on the path of an answer.

## Options considered
| Option | Gains | Costs |
|---|---|---|
| Move retrieval and access control into Databricks | One platform | Tested controls (0 leaks in 260 probes) would have to be proven again |
| **Databricks beside the answer path** | Answers survive a Databricks outage; tested controls stay put | Records are copied, so the two sides must be compared |
| No Databricks | Simplest | No catalog, no lineage view, no quality reporting |

## Decision
Azure answers questions and enforces access. Databricks receives copies: registers, trace records, quality results and control evidence. Unity AI Gateway is tested only on the opt-in agent.

Start on Databricks Free Edition. It cannot mount the data lake, so records are sent to a managed volume. Only public or synthetic data is loaded.

## Checks before this is accepted
1. Create a catalog, schema, Delta table and managed volume, with an owner and a tag.
2. Load one trace record into the volume.
3. Unity Catalog shows lineage between two tables.
4. A second identity sees only permitted rows.
5. Unity AI Gateway and service policies are available in the workspace.
6. Use is non-commercial.

## Revisit when
Check 5 fails (use the 14-day trial for the gateway test), or real documents enter the corpus.
