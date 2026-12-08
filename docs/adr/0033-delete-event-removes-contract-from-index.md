# ADR-0033: A delete event removes a contract from the index at once

**Status:** Accepted, verified live 2026-12-08 (4 of 4 checks)
**Date:** 2026-12-08
**Builds on:** ADR-0018 (queue between Event Grid and the Function), ADR-0030 (storage is the source of truth), ADR-0032 (only the current version is retrieved)

## Context

Until now a deleted contract left the index only when the reconcile ran. Event Grid subscribed to `BlobCreated` only, and the nightly reconcile timer does not fire on Flex Consumption (ADR-0030 update). So a deleted contract stayed retrievable by callers who already had access until someone ran `ingestion/reconcile.py --apply` by hand. Permissions already had an immediate path (`set_access.py`); deletion did not.

## Decision

1. A second Event Grid subscription, `delete-inbox`, sends `Microsoft.Storage.BlobDeleted` events for `contracts-raw/inbox/*.pdf` (APIs `DeleteBlob` and `DeleteFile`) to the same `ingest` queue. It uses the same identity-based delivery, retry policy and dead-letter container as `ingest-inbox`.
2. The Function routes on `eventType`. For a delete it calls `pipeline.sync.handle_deleted`, which calls the pure `access.remove_deleted`:
   - **Name check:** the file name must be a 16-character hex document ID, otherwise nothing is touched.
   - **Re-upload check:** storage is checked when the event is handled, not when it was raised. If the file exists again (it was re-uploaded and the events arrived out of order), nothing is removed, because the create event owns it.
   - **Contract ID first:** the contract ID is read from the index before deleting, because the deleted file's metadata is gone with it.
   - **Remove, then settle:** every chunk of the document is deleted, then that one contract's versions are settled. If the deleted file was the newest version, the previous one becomes current.
3. Handling is idempotent: a repeated or late event deletes zero chunks and settles nothing new. A failure retries through the queue and then lands in `ingest-poison`.
4. The reconcile stays as the safety net. It still removes anything the event path misses, such as a directory deleted in one call (one `DirectoryDeleted` event, not one per file), files outside `inbox/`, and events lost after retries.

## Consequences

- Deletion now has the same shape as permissions: an immediate path, plus a reconcile that repairs drift.
- The window between deleting a file and its chunks disappearing is the event delivery plus Function time. The live test measures it.
- Contracts under `eval/` are not covered by the event, by design (they are batch-loaded test data); the reconcile handles them.
- **Still open:** a reliable schedule for the reconcile (Container Apps cron job, alert on a missed run); paging the orphan check for large indexes; what happens to copies outside the index (extracted text, audit records) under a retention policy.

## Verification

Unit tests in `ingestion/tests/test_access.py` and `test_events.py` (40 pass). The live check is `eval/delete_event_live_test.py`: two versions of one demo contract, delete the newer file with no reconcile, then check its chunks are gone and the older version is back, timed, then clean up.

Result, 2026-12-08, 4 of 4 passed:

| Check | Result |
|---|---|
| Starting state | v2 searchable (1 hit), v1 hidden (0 hits) |
| Newer version's file deleted, no reconcile | 0 chunks after 10 s |
| Previous version reinstated | 4 hits |
| Last version's file deleted, no reconcile | 0 chunks after 11 s |

The times are upper bounds to within the test's 5-second polling interval, and include Event Grid delivery, the queue and the Function.
