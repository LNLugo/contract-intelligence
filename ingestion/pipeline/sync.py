"""Azure side of the access reconcile (ADR-0030): list contracts in storage and run
plan/apply against the live index. Used by ingestion/reconcile.py and the nightly timer."""
from . import http
from .access import SAFE_DOC, StorageDoc, apply, parse_groups, plan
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
        meta = fs.get_file_client(p.name).get_file_properties().metadata or {}
        docs.append(StorageDoc(doc_id, p.name, parse_groups(meta)))
    return docs


def run(do_apply: bool, force: bool = False) -> dict:
    p = plan(list_storage(), IndexOps)
    if not do_apply:
        return {"dry_run": True, **p.summary(), "revoke": p.revoke, "orphans": p.orphans}
    return apply(p, IndexOps, force)
