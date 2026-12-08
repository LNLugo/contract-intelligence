"""Azure side of the access reconcile (ADR-0030): list contracts in storage and run
plan/apply against the live index. Used by ingestion/reconcile.py and the nightly timer."""
from . import http
from .access import SAFE_DOC, Plan, StorageDoc, apply, contract_id_of, parse_groups, plan, plan_versions, remove_deleted, version_key
from .config import SETTINGS as S
from .index import IndexOps

PREFIXES = ("eval/", "inbox/")          # where contracts live in contracts-raw


def lake():
    from azure.storage.filedatalake import DataLakeServiceClient
    return DataLakeServiceClient(S.dfs_endpoint, credential=http._credential).get_file_system_client(S.raw_fs)


def list_storage(fs=None) -> list[StorageDoc]:
    """Every contract PDF in contracts-raw with its groups. Both ingestion paths name files
    <doc_id>.pdf, so the ID is read from the name; anything else is skipped."""
    fs = fs or lake()
    docs = []
    for p in fs.get_paths(recursive=True):
        if p.is_directory or not p.name.endswith(".pdf") or not p.name.startswith(PREFIXES):
            continue
        doc_id = p.name.rsplit("/", 1)[-1][:-4]
        if not SAFE_DOC.match(doc_id):
            continue
        props = fs.get_file_client(p.name).get_file_properties()
        meta = props.metadata or {}
        created = props.creation_time.isoformat() if getattr(props, "creation_time", None) else ""
        docs.append(StorageDoc(doc_id, p.name, parse_groups(meta), contract_id_of(meta), version_key(meta, created)))
    return docs


def run(do_apply: bool, force: bool = False) -> dict:
    p = plan(list_storage(), IndexOps)
    if not do_apply:
        return {"dry_run": True, **p.summary(), "revoke": p.revoke, "orphans": p.orphans}
    return apply(p, IndexOps, force)


def settle_versions(contract_id: str) -> dict:
    """Right after a version is indexed: make the newest indexed version of this contract the
    only current one (ADR-0032). Touches only that contract's documents."""
    docs = [d for d in list_storage() if d.contract_id == contract_id]
    indexed = [d for d in docs if IndexOps.chunk_ids(d.doc_id)]
    p = Plan()
    plan_versions(indexed, IndexOps, p)
    hidden = sum(IndexOps.set_superseded(d, True) for d in p.supersede)
    shown = sum(IndexOps.set_superseded(d, False) for d in p.reinstate)
    return {"contract_id": contract_id, "versions": len(indexed), "superseded": p.supersede,
            "reinstated": p.reinstate, "chunks_hidden": hidden, "chunks_shown": shown}


def handle_deleted(path: str) -> dict:
    """Delete event from storage (ADR-0033): the live wiring of access.remove_deleted."""
    exists = lake().get_file_client(path).exists()
    return remove_deleted(path, exists, IndexOps, settle_versions)
