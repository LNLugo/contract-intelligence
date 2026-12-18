"""Lineage fields on each chunk (ADR-0035)."""
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
pytest.importorskip("azure.identity")
from pipeline import index  # noqa: E402

META = {"file_name": "x.pdf", "contract_type": "t", "vendor_id": "V1", "business_unit": "b", "allowed_groups": ["grp-legal"]}


def ingest(monkeypatch, on, content="Governing law is Delaware."):
    posted = []
    monkeypatch.setattr(index, "S", replace(index.S, lineage_fields=on))
    monkeypatch.setattr(index, "existing_ids", lambda d: [])
    monkeypatch.setattr(index, "_post", posted.extend)
    index.replace_document("a" * 16, [SimpleNamespace(index=0, section_heading="", content=content, page_start=1, page_end=1)],
                           [[0.0]], META)
    return posted[0]


def test_fields_are_left_out_until_the_index_has_them(monkeypatch):
    assert "text_sha256" not in ingest(monkeypatch, on=False)


def test_same_id_different_text_gives_a_different_hash(monkeypatch):
    a, b = ingest(monkeypatch, True), ingest(monkeypatch, True, "Governing law is New York.")
    assert a["id"] == b["id"] and a["text_sha256"] != b["text_sha256"]
    assert a["chunking_version"] == "paragraph-v1-800-120" and a["embedding_version"] == "text-embedding-3-large-1024"


def test_hash_matches_the_one_in_the_trace(monkeypatch):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from agents.trace import text_sha256
    assert ingest(monkeypatch, True)["text_sha256"] == text_sha256("Governing law is Delaware.")
