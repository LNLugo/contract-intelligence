"""No record, no answer (ADR-0035). Uses the test tokens of test_auth.py; no network."""
import json
import logging
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_auth import client, main, token, wiring  # noqa: E402,F401

SECRET = "CLAUSE TEXT THAT MUST STAY OUT OF THE RESPONSE AND THE LOG"


@pytest.fixture(autouse=True)
def answer(monkeypatch):
    evidence = [{"search": 1, "rank": 1, "sent": True, "clause": "C1", "text": SECRET,
                 "text_sha256": main.trace.text_sha256(SECRET)}]
    monkeypatch.setattr(main.orchestrator, "run", lambda *a, **k: {
        "status": "NOT_FOUND", "clause": {"status": "NOT_FOUND", "determination": "absent", "answer": "None.", "findings": []},
        "vendor": {"status": "NOT_REQUESTED"}, "category": None, "taxonomy_version": "t",
        "_trace": {"evidence": evidence, "findings": []}})


def ask():
    return client.post("/ask", json={"question": "q"}, headers={"Authorization": f"Bearer {token()}"})


def test_record_is_stored_and_its_id_returned(monkeypatch, tmp_path, caplog):
    monkeypatch.setenv("TRACE_SINK", "file"); monkeypatch.setenv("TRACE_DIR", str(tmp_path))
    with caplog.at_level(logging.INFO):
        r = ask()
    stored = [json.loads(p.read_text(encoding="utf-8")) for p in tmp_path.rglob("*.json")]
    assert r.status_code == 200 and [s["trace_id"] for s in stored] == [r.json()["trace_id"]]
    assert main.trace.verify(stored[0]) == [] and stored[0]["caller"]["subject"] == "caller-oid"
    assert stored[0]["evidence"][0]["text"] == SECRET
    assert SECRET not in r.text and "_trace" not in r.json() and SECRET not in caplog.text
    assert r.json()["trace_id"] in caplog.text


def test_store_offline_withholds_the_answer(monkeypatch):
    monkeypatch.setenv("TRACE_SINK", "file")

    def down(record):
        raise main.trace.TraceWriteError("store offline")
    monkeypatch.setattr(main.trace, "write", down)
    r = ask()
    assert r.status_code == 503 and "None." not in r.text and SECRET not in r.text


def test_a_bug_while_building_the_record_also_withholds(monkeypatch):
    monkeypatch.setenv("TRACE_SINK", "file")
    monkeypatch.setattr(main.trace, "build", lambda *a: 1 / 0)
    assert ask().status_code == 503


def test_tracing_off_never_leaks_the_evidence(monkeypatch):
    monkeypatch.setenv("TRACE_SINK", "off")
    r = ask()
    assert r.status_code == 200 and "_trace" not in r.json() and SECRET not in r.text and "trace_id" not in r.json()
