"""Access and existence reconcile (ADR-0030): storage is the source of truth."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pipeline.access import StorageDoc, UnsafeReconcile, apply, parse_groups, plan  # noqa: E402

A, B, C, D, X = "a" * 16, "b" * 16, "c" * 16, "d" * 16, "e" * 16


class FakeIndex:
    def __init__(self, docs):                 # doc_id -> groups
        self.docs = {k: list(v) for k, v in docs.items()}
        self.writes = []

    def chunk_ids(self, doc_id):
        return [f"{doc_id}-0000"] if doc_id in self.docs else []

    def orphan_doc_ids(self, known):
        return [d for d in self.docs if d not in known]

    def set_groups(self, doc_id, groups):
        self.writes.append(("set", doc_id, tuple(groups)))
        self.docs[doc_id] = list(groups)
        return 1

    def delete_document(self, doc_id):
        self.writes.append(("delete", doc_id))
        self.docs.pop(doc_id, None)
        return 1


def many(n, groups=("grp-legal",)):
    return {f"{i:016x}": list(groups) for i in range(n)}


def test_parse_groups_sorts_dedupes_and_fails_closed_on_bad_names():
    assert parse_groups({"allowed_groups": " grp-legal, grp-procurement ,grp-legal"}) == ["grp-legal", "grp-procurement"]
    assert parse_groups({"allowed_groups": "grp-legal,grp' or 1 eq 1"}) == []
    assert parse_groups({}) == []


def test_removed_group_is_revoked_in_the_index():
    idx = FakeIndex({**many(20), A: ["grp-legal", "grp-procurement"]})
    storage = [StorageDoc(d, f"eval/{d}.pdf", ["grp-legal"]) for d in idx.docs]
    apply(plan(storage, idx), idx)
    assert idx.docs[A] == ["grp-legal"]


def test_document_without_groups_becomes_unreachable_but_keeps_its_chunks():
    idx = FakeIndex({**many(20), A: ["grp-legal"]})
    storage = [StorageDoc(d, "", ["grp-legal"]) for d in idx.docs if d != A] + [StorageDoc(A, "", [])]
    out = apply(plan(storage, idx), idx)
    assert idx.docs[A] == [] and out["revoked"] == 1
    assert ("delete", A) not in idx.writes


def test_document_missing_from_storage_is_deleted():
    idx = FakeIndex({**many(20), X: ["grp-legal"]})
    storage = [StorageDoc(d, "", ["grp-legal"]) for d in idx.docs if d != X]
    out = apply(plan(storage, idx), idx)
    assert X not in idx.docs and out["orphans_removed"] == 1


def test_revocations_run_before_grants():
    idx = FakeIndex({**many(20), A: ["grp-legal"], B: ["grp-legal"]})
    storage = [StorageDoc(d, "", ["grp-legal"]) for d in idx.docs if d != A] + [StorageDoc(A, "", [])]
    apply(plan(storage, idx), idx)
    assert idx.writes[0] == ("set", A, ())


def test_not_yet_indexed_is_reported_not_touched():
    idx = FakeIndex(many(5))
    storage = [StorageDoc(d, "", ["grp-legal"]) for d in idx.docs] + [StorageDoc(C, "", ["grp-legal"])]
    p = plan(storage, idx)
    assert p.not_indexed == [C] and all(d != C for d, _ in p.sync)


def test_blast_radius_guard_refuses_mass_revocation():
    # the real risk: the 50 evaluation contracts had no groups in storage before the backfill
    idx = FakeIndex(many(50))
    storage = [StorageDoc(d, "", []) for d in idx.docs]
    with pytest.raises(UnsafeReconcile):
        apply(plan(storage, idx), idx)
    assert idx.writes == []


def test_force_overrides_the_guard():
    idx = FakeIndex(many(50))
    storage = [StorageDoc(d, "", []) for d in idx.docs]
    apply(plan(storage, idx), idx, force=True)
    assert all(g == [] for g in idx.docs.values())


def test_empty_storage_listing_is_refused():
    with pytest.raises(UnsafeReconcile):
        plan([], FakeIndex(many(5)))


def test_dry_run_plan_changes_nothing():
    idx = FakeIndex({**many(20), A: ["grp-legal"]})
    plan([StorageDoc(d, "", []) for d in idx.docs], idx)
    assert idx.writes == []
