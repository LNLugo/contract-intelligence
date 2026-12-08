"""Keep the index's access and existence in step with storage (ADR-0030).

Storage is the source of truth: a PDF in contracts-raw with `allowed_groups` metadata is
searchable by those groups; a PDF without them, or no PDF at all, is not searchable by
anyone. `plan()` compares the two and `apply()` makes the index match, without
re-extracting or re-embedding anything: access changes are a `merge` of one field.

Pure planning logic, so it can be tested without Azure; the Azure calls are in
IndexOps and StorageDoc, built by reconcile.py and the Function.
"""
import re
from dataclasses import dataclass, field

SAFE_GROUP = re.compile(r"^[A-Za-z0-9_-]{1,64}$")      # same rule the retriever enforces
SAFE_DOC = re.compile(r"^[0-9a-f]{16}$")
SAFE_CONTRACT = re.compile(r"^[A-Za-z0-9._-]{1,64}$")   # business contract ID linking versions (ADR-0032)
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
MAX_REMOVAL_SHARE = 0.10                                # blast-radius guard, see ADR-0030
MIN_REMOVALS_ALLOWED = 2


class UnsafeReconcile(RuntimeError):
    """Raised instead of applying a plan that would remove too much at once."""


def parse_groups(metadata: dict) -> list[str]:
    """Groups from upload metadata, sorted and de-duplicated. Invalid names fail closed:
    a document whose metadata cannot be trusted gets no groups, so it is not searchable."""
    raw = (metadata or {}).get("allowed_groups", "")
    groups = sorted({g.strip() for g in raw.split(",") if g.strip()})
    if any(not SAFE_GROUP.match(g) for g in groups):
        return []
    return groups


def contract_id_of(metadata: dict) -> str:
    """The business contract ID that links versions, or "" (the document stands alone).
    An invalid ID is treated as absent rather than guessed."""
    cid = (metadata or {}).get("contract_id", "").strip()
    return cid if SAFE_CONTRACT.match(cid) else ""


def version_key(metadata: dict, created_iso: str) -> str:
    """Which version is newest: the effective_date metadata if valid, else when the file was
    created (not last modified: metadata edits change that). Sortable ISO text."""
    eff = (metadata or {}).get("effective_date", "").strip()
    return f"{eff}T00:00:00" if DATE.match(eff) else (created_iso or "")[:19]


@dataclass
class StorageDoc:
    doc_id: str
    path: str
    groups: list[str]          # empty means "nobody": the document must not be searchable
    contract_id: str = ""      # versions of one contract share this (ADR-0032)
    version: str = ""          # sortable; the highest indexed version of a contract is current


@dataclass
class Plan:
    sync: list[tuple[str, list[str]]] = field(default_factory=list)     # (doc_id, groups) to write
    revoke: list[str] = field(default_factory=list)      # in storage, no valid groups: empty its groups (unreachable, reversible)
    orphans: list[str] = field(default_factory=list)     # in index, not in storage: remove from index
    not_indexed: list[str] = field(default_factory=list) # in storage, no chunks yet: ingestion's job
    supersede: list[str] = field(default_factory=list)   # older versions to hide (ADR-0032)
    reinstate: list[str] = field(default_factory=list)   # versions that are current again
    indexed_docs: int = 0

    @property
    def removals(self) -> int:
        return len(self.revoke) + len(self.orphans) + len(self.supersede)

    def summary(self) -> dict:
        return {"synced": len(self.sync), "revoked": len(self.revoke), "orphans_removed": len(self.orphans),
                "superseded": len(self.supersede), "reinstated": len(self.reinstate),
                "not_indexed": len(self.not_indexed), "indexed_docs": self.indexed_docs}


def plan_versions(indexed: list[StorageDoc], index, p: "Plan") -> None:
    """Among indexed documents sharing a contract ID, the highest version is current and the rest
    are superseded. Only changes are planned. index needs: is_superseded(doc_id) -> bool."""
    newest = {}
    for d in indexed:
        if d.contract_id and (d.contract_id not in newest or (d.version, d.doc_id) > (newest[d.contract_id].version, newest[d.contract_id].doc_id)):
            newest[d.contract_id] = d
    for d in indexed:
        want = bool(d.contract_id) and newest[d.contract_id].doc_id != d.doc_id
        if index.is_superseded(d.doc_id) != want:
            (p.supersede if want else p.reinstate).append(d.doc_id)


def plan(storage: list[StorageDoc], index) -> Plan:
    """index needs: chunk_ids(doc_id) -> list[str]; orphan_doc_ids(known: list[str]) -> list[str];
    is_superseded(doc_id) -> bool."""
    if not storage:
        raise UnsafeReconcile("Storage listing returned no contracts: refusing to treat the whole index as orphaned")
    p = Plan()
    indexed = []
    for d in storage:
        if not SAFE_DOC.match(d.doc_id):
            raise UnsafeReconcile(f"Unexpected document id {d.doc_id!r} for {d.path}")
        has_chunks = bool(index.chunk_ids(d.doc_id))
        if not has_chunks:
            p.not_indexed.append(d.doc_id)
            continue
        p.indexed_docs += 1
        indexed.append(d)
        if d.groups:
            p.sync.append((d.doc_id, d.groups))
        else:
            p.revoke.append(d.doc_id)
    p.orphans = sorted(set(index.orphan_doc_ids([d.doc_id for d in storage])))
    p.indexed_docs += len(p.orphans)
    plan_versions(indexed, index, p)
    return p


def check_blast_radius(p: Plan, force: bool = False) -> None:
    limit = max(MIN_REMOVALS_ALLOWED, int(p.indexed_docs * MAX_REMOVAL_SHARE))
    if p.removals > limit and not force:
        raise UnsafeReconcile(f"Plan removes {p.removals} of {p.indexed_docs} indexed documents (limit {limit}). "
                              "Check storage metadata; rerun with --force only if this is intended.")


def apply(p: Plan, index, force: bool = False) -> dict:
    """index needs: set_groups(doc_id, groups) -> int; delete_document(doc_id) -> int.
    Revocations run first: removing access is the urgent half. A revoked document keeps its
    chunks with an empty group list, which no access filter can match, so restoring access
    later is a one-field merge, not a re-ingestion. Orphans (no file in storage) are deleted."""
    check_blast_radius(p, force)
    revoked_chunks = sum(index.set_groups(d, []) for d in p.revoke)
    removed_chunks = sum(index.delete_document(d) for d in p.orphans)
    superseded_chunks = sum(index.set_superseded(d, True) for d in p.supersede)     # hide old before showing new
    reinstated_chunks = sum(index.set_superseded(d, False) for d in p.reinstate)
    synced_chunks = sum(index.set_groups(d, g) for d, g in p.sync)
    return {**p.summary(), "chunks_revoked": revoked_chunks, "chunks_removed": removed_chunks,
            "chunks_superseded": superseded_chunks, "chunks_reinstated": reinstated_chunks,
            "chunks_synced": synced_chunks}


def doc_id_from_path(path: str) -> str:
    """inbox/<doc_id>.pdf -> doc_id, or "" for any other name (never guessed)."""
    name = path.rsplit("/", 1)[-1]
    doc_id = name[:-4] if name.endswith(".pdf") else ""
    return doc_id if SAFE_DOC.match(doc_id) else ""


def remove_deleted(path: str, still_in_storage: bool, index, settle) -> dict:
    """A contract file was deleted from storage: remove its chunks now and make the previous
    version of the same contract current again (ADR-0033). The nightly reconcile does the same
    for anything this misses, so this path only has to be correct, not complete.

    still_in_storage: checked when the event is handled, not when it was raised. Events can
    arrive out of order; if the file was uploaded again since, its create event owns it and
    nothing is removed here.
    index needs: contract_id_for(doc_id) -> str; delete_document(doc_id) -> int.
    settle(contract_id) -> dict re-plans that one contract's versions."""
    doc_id = doc_id_from_path(path)
    if not doc_id:
        return {"skipped": "not a contract file name", "path": path}
    if still_in_storage:
        return {"skipped": "file exists again; its create event handles it", "doc_id": doc_id}
    contract_id = index.contract_id_for(doc_id)      # read before the chunks are gone
    out = {"doc_id": doc_id, "chunks_removed": index.delete_document(doc_id)}
    if contract_id:
        out["versions"] = settle(contract_id)
    return out
