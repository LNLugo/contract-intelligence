"""Azure Function: queue-triggered ingestion (ADR-0017, ADR-0018).

Event Grid writes BlobCreated and BlobDeleted events for inbox/*.pdf to the `ingest` queue.
A created file is loaded with its access metadata and run through the same pipeline the
batch script uses; a deleted file's chunks are removed and its contract's versions settled
(ADR-0033). No pipeline logic here.
"""
import json
import logging

import azure.functions as func

from pipeline import http
from pipeline.access import UnsafeReconcile, contract_id_of, parse_groups
from pipeline.config import SETTINGS as S
from pipeline.events import CREATED, DELETED, decode_event, path_in
from pipeline.process import as_dict, process

app = func.FunctionApp()


class MissingAccessMetadata(ValueError):
    """Raised when an upload has no allowed_groups: fail closed, park in poison (ADR-0013)."""


def read_upload(blob_url: str) -> tuple[bytes, str, dict]:
    from azure.storage.filedatalake import DataLakeServiceClient
    lake = DataLakeServiceClient(S.dfs_endpoint, credential=http._credential)
    path = path_in(blob_url, S.raw_fs)
    f = lake.get_file_client(S.raw_fs, path)
    metadata = f.get_file_properties().metadata or {}
    groups = parse_groups(metadata)          # same rule as the reconcile (ADR-0030)
    if not groups:
        raise MissingAccessMetadata(f"{path} has no allowed_groups metadata; refusing to index")
    meta = {
        "contract_type": metadata.get("contract_type", "Unknown"),
        "business_unit": metadata.get("business_unit", "unassigned"),
        "allowed_groups": groups,
    }
    if metadata.get("vendor_id"):
        meta["vendor_id"] = metadata["vendor_id"]
    if contract_id_of(metadata):
        meta["contract_id"] = contract_id_of(metadata)
    file_name = metadata.get("original_name") or path.rsplit("/", 1)[-1]
    return f.download_file().readall(), file_name, meta


@app.queue_trigger(arg_name="msg", queue_name="ingest", connection="IngestQueue")
def ingest(msg: func.QueueMessage) -> None:
    body = msg.get_body()
    logging.info("message received: %d bytes, starts with %r", len(body), body[:16])
    event = decode_event(body)
    url = event["data"]["url"]
    kind = event.get("eventType", CREATED)
    if kind == DELETED:
        from pipeline.sync import handle_deleted
        logging.info("delete start: %s (event %s)", url, event.get("id"))
        logging.info("delete done: %s", json.dumps(handle_deleted(path_in(url, S.raw_fs))))
        return
    if kind != CREATED:
        logging.warning("ignored event type %s for %s", kind, url)
        return
    logging.info("ingest start: %s (dequeue count %s, event %s)", url, msg.dequeue_count, event.get("id"))
    pdf, file_name, meta = read_upload(url)
    result = process(pdf, file_name, meta, store_raw=False)
    logging.info("ingest done: %s", json.dumps(as_dict(result)))
    if meta.get("contract_id"):                     # a new version: hide the older ones now (ADR-0032)
        from pipeline.sync import settle_versions
        logging.info("versions settled: %s", json.dumps(settle_versions(meta["contract_id"])))


@app.timer_trigger(arg_name="timer", schedule="0 0 6 * * *", run_on_startup=False)
def reconcile_access(timer: func.TimerRequest) -> None:
    """Nightly, 06:00 UTC: make the index match storage for access and existence (ADR-0030).
    A plan that would remove more than 10% of documents is refused and logged as an error,
    which is the signal to alert on; nothing is changed in that case."""
    from pipeline.sync import run
    try:
        logging.info("reconcile done: %s", json.dumps(run(do_apply=True)))
    except UnsafeReconcile as e:
        logging.error("reconcile refused: %s", e)
