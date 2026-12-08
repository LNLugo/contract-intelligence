"""Access and existence reconcile (ADR-0030): storage is the source of truth."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pipeline.access import StorageDoc, UnsafeReconcile, apply, contract_id_of, doc_id_from_path, parse_groups, plan, remove_deleted, version_key  # noqa: E402

A, B, C, D, X = "a" * 16, "b" * 16, "c" * 16, "d" * 16, "e" * 16


class FakeIndex:
    def __init__(self, docs, superseded=()):  # doc_id -> groups
        self.docs = {k: list(v) for k, v in docs.items()}
        self.sup = set(superseded)
        self.writes = []

    def is_superseded(self, doc_id):
        return doc_id in self.sup

    def set_superseded(self, doc_id, flag):
        self.writes.append(("sup", doc_id, flag))
        (self.sup.add if flag else self.sup.discard)(doc_id)
        return 1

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



# ---- versions (ADR-0032) ----

def v(doc, cid, ver, groups=("grp-legal",)):
    return StorageDoc(doc, "", list(groups), cid, ver)


def test_newest_version_is_current_older_is_superseded():
    idx = FakeIndex({**many(20), A: ["grp-legal"], B: ["grp-legal"]})
    storage = [v(d, "", "") for d in many(20)] + [v(A, "MSA-1", "2025-01-01T00:00:00"), v(B, "MSA-1", "2026-01-01T00:00:00")]
    out = apply(plan(storage, idx), idx)
    assert idx.sup == {A} and out["superseded"] == 1


def test_old_version_hidden_before_anything_is_shown():
    idx = FakeIndex({**many(20), A: ["grp-legal"], B: ["grp-legal"]}, superseded={B})
    storage = [v(d, "", "") for d in many(20)] + [v(A, "MSA-1", "2025-01-01T00:00:00"), v(B, "MSA-1", "2026-01-01T00:00:00")]
    apply(plan(storage, idx), idx)
    sup_writes = [w for w in idx.writes if w[0] == "sup"]
    assert sup_writes[0] == ("sup", A, True) and sup_writes[1] == ("sup", B, False)


def test_deleting_the_newest_reinstates_the_previous_version():
    idx = FakeIndex({**many(20), A: ["grp-legal"], B: ["grp-legal"]}, superseded={A})
    storage = [v(d, "", "") for d in many(20)] + [v(A, "MSA-1", "2025-01-01T00:00:00")]   # B's file is gone
    out = apply(plan(storage, idx), idx)
    assert B not in idx.docs and A not in idx.sup and out["reinstated"] == 1


def test_documents_without_a_contract_id_are_never_superseded():
    idx = FakeIndex({**many(20), A: ["grp-legal"], B: ["grp-legal"]})
    storage = [v(d, "", "") for d in many(20)] + [v(A, "", "2025-01-01T00:00:00"), v(B, "", "2026-01-01T00:00:00")]
    p = plan(storage, idx)
    assert p.supersede == [] and p.reinstate == []


def test_newest_version_not_yet_indexed_leaves_the_old_one_current():
    idx = FakeIndex({**many(20), A: ["grp-legal"]})
    storage = [v(d, "", "") for d in many(20)] + [v(A, "MSA-1", "2025-01-01T00:00:00"), v(C, "MSA-1", "2026-01-01T00:00:00")]
    p = plan(storage, idx)
    assert p.supersede == [] and C in p.not_indexed


def test_superseding_counts_toward_the_blast_radius_guard():
    docs = many(20)
    idx = FakeIndex(docs)
    ids = list(docs)
    storage = [v(d, "ONE", f"2026-01-{i + 1:02d}T00:00:00") for i, d in enumerate(ids)]   # 19 of 20 would be hidden
    with pytest.raises(UnsafeReconcile):
        apply(plan(storage, idx), idx)


def test_effective_date_wins_over_creation_time_and_bad_values_are_ignored():
    assert version_key({"effective_date": "2024-06-30"}, "2026-12-01T10:00:00+00:00") == "2024-06-30T00:00:00"
    assert version_key({"effective_date": "June 2024"}, "2026-12-01T10:00:00+00:00") == "2026-12-01T10:00:00"
    assert contract_id_of({"contract_id": "ACME-MSA_2"}) == "ACME-MSA_2"
    assert contract_id_of({"contract_id": "x' or 1 eq 1"}) == ""


# ---- delete event (ADR-0033)

class DeleteIndex(FakeIndex):
    def __init__(self, docs, contracts):
        super().__init__(docs)
        self.contracts = contracts            # doc_id -> contract_id

    def contract_id_for(self, doc_id):
        return self.contracts.get(doc_id, "") if doc_id in self.docs else ""

    def delete_document(self, doc_id):
        self.writes.append(("delete", doc_id))
        return 1 if self.docs.pop(doc_id, None) is not None else 0


def test_doc_id_from_path_accepts_only_contract_file_names():
    assert doc_id_from_path(f"inbox/{A}.pdf") == A
    assert doc_id_from_path("inbox/readme.pdf") == ""
    assert doc_id_from_path(f"inbox/{A}.txt") == ""


def test_deleted_file_removes_chunks_and_settles_its_contract():
    idx = DeleteIndex({A: ["grp-legal"], B: ["grp-legal"]}, {A: "MSA-1", B: "MSA-1"})
    settled = []
    out = remove_deleted(f"inbox/{A}.pdf", False, idx, lambda c: settled.append(c) or {"contract_id": c})
    assert A not in idx.docs and B in idx.docs
    assert settled == ["MSA-1"] and out["chunks_removed"] == 1


def test_contract_id_is_read_before_the_chunks_are_deleted():
    idx = DeleteIndex({A: ["grp-legal"]}, {A: "MSA-1"})
    settled = []
    remove_deleted(f"inbox/{A}.pdf", False, idx, settled.append)
    assert settled == ["MSA-1"]          # would be empty if read after delete_document


def test_standalone_document_is_removed_without_settling():
    idx = DeleteIndex({A: ["grp-legal"]}, {})
    settled = []
    remove_deleted(f"inbox/{A}.pdf", False, idx, settled.append)
    assert A not in idx.docs and settled == []


def test_reuploaded_file_is_left_alone():
    idx = DeleteIndex({A: ["grp-legal"]}, {A: "MSA-1"})
    out = remove_deleted(f"inbox/{A}.pdf", True, idx, lambda c: pytest.fail("must not settle"))
    assert A in idx.docs and "skipped" in out and idx.writes == []


def test_unexpected_name_changes_nothing():
    idx = DeleteIndex({A: ["grp-legal"]}, {})
    out = remove_deleted("inbox/../../x.pdf", False, idx, lambda c: pytest.fail("must not settle"))
    assert "skipped" in out and idx.writes == []


def test_delete_event_for_an_unindexed_file_is_harmless():
    idx = DeleteIndex({}, {})
    out = remove_deleted(f"inbox/{A}.pdf", False, idx, lambda c: pytest.fail("must not settle"))
    assert out["chunks_removed"] == 0
