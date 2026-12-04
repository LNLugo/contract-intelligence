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


@dataclass
class StorageDoc:
    doc_id: str
    path: str
    groups: list[str]          # empty means "nobody": the document must not be searchable


@dataclass
class Plan:
    sync: list[tuple[str, list[str]]] = field(default_factory=list)     # (doc_id, groups) to write
    revoke: list[str] = field(default_factory=list)      # in storage, no valid groups: empty its groups (unreachable, reversible)
    orphans: list[str] = field(default_factory=list)     # in index, not in storage: remove from index
    not_indexed: list[str] = field(default_factory=list) # in storage, no chunks yet: ingestion's job
    indexed_docs: int = 0

    @property
    def removals(self) -> int:
        return len(self.revoke) + len(self.orphans)

    def summary(self) -> dict:
        return {"synced": len(self.sync), "revoked": len(self.revoke), "orphans_removed": len(self.orphans),
                "not_indexed": len(self.not_indexed), "indexed_docs": self.indexed_docs}


def plan(storage: list[StorageDoc], index) -> Plan:
    """index needs: chunk_ids(doc_id) -> list[str]; orphan_doc_ids(known: list[str]) -> list[str]."""
    if not storage:
        raise UnsafeReconcile("Storage listing returned no contracts: refusing to treat the whole index as orphaned")
    p = Plan()
    for d in storage:
        if not SAFE_DOC.match(d.doc_id):
            raise UnsafeReconcile(f"Unexpected document id {d.doc_id!r} for {d.path}")
        has_chunks = bool(index.chunk_ids(d.doc_id))
        if not has_chunks:
            p.not_indexed.append(d.doc_id)
            continue
        p.indexed_docs += 1
        if d.groups:
            p.sync.append((d.doc_id, d.groups))
        else:
            p.revoke.append(d.doc_id)
    p.orphans = sorted(set(index.orphan_doc_ids([d.doc_id for d in storage])))
    p.indexed_docs += len(p.orphans)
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
    synced_chunks = sum(index.set_groups(d, g) for d, g in p.sync)
    return {**p.summary(), "chunks_revoked": revoked_chunks, "chunks_removed": removed_chunks,
            "chunks_synced": synced_chunks}
