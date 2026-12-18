"""Source-to-answer trace (ADR-0035, control C3). Planted faults: each must be caught. No network."""
import copy
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
pytest.importorskip("azure.identity")

from agents import agent, answer as ans, orchestrator, support, trace  # noqa: E402
from agents import taxonomy_snapshot as ts  # noqa: E402
from agents.retrieve import Hit  # noqa: E402

DOC, OTHER = "a" * 16, "b" * 16
CALLER = SimpleNamespace(subject="oid-1", client_app="app-1", roles=("Contracts.Legal",), groups=("grp-legal",))
LIABILITY = "Neither party's aggregate liability under this Agreement shall exceed the fees paid in the twelve months."
QUOTE = "aggregate liability under this Agreement shall exceed the fees paid"


def hits(n=8):
    out = [Hit(f"{DOC}-0000", DOC, "x.pdf", "Liability", 3, 4, LIABILITY, 0.9, None)]
    return out + [Hit(f"{DOC}-{i:04d}", DOC, "x.pdf", "Other", i, i, f"Unrelated clause number {i}.", 0.5, None) for i in range(1, n)]


def finding(clause="C1", quote=QUOTE, statement="Liability is capped."):
    return {"statement": statement, "citations": [{"clause": clause, "quote": quote}]}


def ask(monkeypatch, findings, determination="present", verdicts=None, found=None):
    """The real workflow with a fake index and a fake model. Returns (API result, trace record)."""
    monkeypatch.setattr(ans, "search", lambda *a, **k: found if found is not None else hits())
    monkeypatch.setattr(ans, "generate", lambda *a, **k: (
        {"determination": determination, "answer": "Yes.", "findings": findings, "_model": "gpt-test-1"}, 10))
    if verdicts is not None:
        monkeypatch.setenv("SUPPORT_CHECK", "on")
        it = iter(verdicts)
        monkeypatch.setattr(support, "judge", lambda *a, **k: support.Verdict(next(it), "why", 5))
        monkeypatch.setattr(ts, "classify", lambda q: SimpleNamespace(name="Cap On Liability"))
    result = orchestrator.run(CALLER.groups, "Is there a cap on liability?", DOC)
    detail = result.pop("_trace")
    return result, trace.build(CALLER, "Is there a cap on liability?", DOC, "workflow", result, detail)


def reseal(r):
    """What a careful forger would do: fix the hash after editing."""
    r["record_sha256"] = trace.record_hash(r)
    return r


# ---- the record is complete ----

def test_released_finding_traces_to_the_exact_chunk(monkeypatch):
    result, r = ask(monkeypatch, [finding()])
    assert result["status"] == "ANSWERED" and trace.verify(r) == []
    c = r["findings"][0]["citations"][0]
    e = next(e for e in r["evidence"] if e["clause"] == c["clause"])
    assert c["chunk_id"] == e["chunk_id"] == f"{DOC}-0000"
    assert e["text"][c["start"]:c["end"]] == QUOTE


def test_all_candidates_recorded_but_text_only_for_those_sent(monkeypatch):
    _, r = ask(monkeypatch, [finding()])
    assert len(r["evidence"]) == 8 and sum(e["sent"] for e in r["evidence"]) == 5
    assert all((e["text"] is not None) == e["sent"] for e in r["evidence"])
    assert all(len(e["text_sha256"]) == 64 for e in r["evidence"])


def test_record_holds_who_filter_model_prompt_and_settings(monkeypatch):
    _, r = ask(monkeypatch, [finding()])
    assert r["caller"]["groups"] == ["grp-legal"] and "grp-legal" in r["access_filter"] and DOC in r["access_filter"]
    cfg = r["config"]
    assert cfg["chat_model_reported"] == "gpt-test-1" and len(cfg["prompt_sha256"]) == 64
    assert cfg["taxonomy_version"] and isinstance(cfg["rerank"], bool)


def test_each_outcome_of_a_finding_is_kept(monkeypatch):
    invented = finding(quote="liability is unlimited in every circumstance whatsoever, forever")
    _, r = ask(monkeypatch, [finding(), finding(statement="Second."), invented], verdicts=["SUPPORTED", "NOT_SUPPORTED"])
    assert [f["disposition"] for f in r["findings"]] == ["released", "judge_rejected", "citation_failed"]
    assert r["findings"][1]["verdict_reason"] == "why" and trace.verify(r) == []


def test_judge_outage_is_visible_in_the_trace(monkeypatch):
    _, r = ask(monkeypatch, [finding()], verdicts=["UNVERIFIED"])
    assert r["findings"][0]["disposition"] == "released" and r["findings"][0]["verdict"] == "UNVERIFIED"


def test_reviewer_and_absent_outcomes_release_nothing(monkeypatch):
    for det, disp in (("unclear", "sent_to_reviewer"), ("absent", "explains_absence")):
        _, r = ask(monkeypatch, [finding()], determination=det)
        assert [f["disposition"] for f in r["findings"]] == [disp] and trace.verify(r) == []


def test_no_evidence_is_still_recorded(monkeypatch):
    result, r = ask(monkeypatch, [], found=[])
    assert result["status"] == "ABSTAIN" and r["evidence"] == [] and trace.verify(r) == []


def test_agent_mode_traces_every_search(monkeypatch):
    monkeypatch.setattr(agent, "search", lambda *a, **k: hits())
    turns = [[("search_contract", {"query": "cap"})], [("search_contract", {"query": "liability"})],
             [("submit_answer", {"determination": "present", "answer": "Yes.", "findings": [finding("C6")]})]]

    def chat(messages):
        t = turns.pop(0)
        return {"role": "assistant", "content": None, "tool_calls": [
            {"id": str(i), "type": "function", "function": {"name": n, "arguments": json.dumps(a)}} for i, (n, a) in enumerate(t)]}, 1
    result = agent.run(CALLER.groups, "q", DOC, chat=chat)
    r = trace.build(CALLER, "q", DOC, "agent", result, result.pop("_trace"))
    assert {e["search"] for e in r["evidence"]} == {1, 2} and len(r["evidence"]) == 16
    assert r["findings"][0]["citations"][0]["chunk_id"] == f"{DOC}-0000" and trace.verify(r) == []
    assert r["config"]["prompt"] == "agent"


# ---- planted faults: the checker must catch each one, even with the record hash recomputed ----

def test_any_edit_without_resealing_is_caught(monkeypatch):
    _, r = ask(monkeypatch, [finding()])
    r["outcome"]["answer"] = "No."
    assert "record hash does not match its content" in trace.verify(r)


def _fake_clause(r): r["findings"][0]["citations"][0]["clause"] = "C9"
def _unsent_chunk(r): r["evidence"][0].update(sent=False, clause="", text=None)
def _other_chunk(r): r["findings"][0]["citations"][0]["chunk_id"] = f"{OTHER}-0000"
def _changed_text(r): r["evidence"][0]["text"] = LIABILITY.replace("exceed", "equal")
def _changed_text_and_hash(r):
    t = LIABILITY.replace("exceed", "equal")
    r["evidence"][0].update(text=t, text_sha256=trace.text_sha256(t))
    r["findings"][0]["citations"][0]["text_sha256"] = trace.text_sha256(t)
def _changed_quote(r): r["findings"][0]["citations"][0]["quote"] = QUOTE.replace("shall", "shall not")
def _moved_offsets(r): r["findings"][0]["citations"][0].update(start=0, end=10)
def _no_citations(r): r["findings"][0]["citations"] = []
def _no_findings(r): r["findings"] = []
def _no_groups(r): r["caller"]["groups"] = []


@pytest.mark.parametrize("fault", [_fake_clause, _unsent_chunk, _other_chunk, _changed_text, _changed_text_and_hash,
                                   _changed_quote, _moved_offsets, _no_citations, _no_findings, _no_groups])
def test_planted_fault_is_caught(monkeypatch, fault):
    _, r = ask(monkeypatch, [finding()])
    bad = copy.deepcopy(r)
    fault(bad)
    assert trace.verify(reseal(bad)), f"{fault.__name__} was not caught"


def test_same_chunk_id_with_new_text_does_not_rewrite_history(monkeypatch):
    # Re-chunking puts different text behind the same ID. The old record still proves the old answer.
    _, old = ask(monkeypatch, [finding()])
    rechunked = Hit(f"{DOC}-0000", DOC, "x.pdf", "Other", 1, 1, "Entirely different text after re-chunking.", 0.9, None)
    assert trace.verify(old) == []
    assert trace.text_sha256(rechunked.content) != old["findings"][0]["citations"][0]["text_sha256"]


def test_impact_finds_every_released_finding_on_a_document(monkeypatch):
    _, a = ask(monkeypatch, [finding()])
    _, b = ask(monkeypatch, [finding()], determination="unclear")       # not released
    found = trace.impact([a, b], doc_id=DOC)
    assert [f["trace_id"] for f in found] == [a["trace_id"]]
    assert trace.impact([a, b], text_hash=trace.text_sha256(LIABILITY)) == found
    assert trace.impact([a, b], doc_id=OTHER) == []


# ---- storing ----

def test_file_store_round_trip_and_never_overwrites(monkeypatch, tmp_path):
    _, r = ask(monkeypatch, [finding()])
    monkeypatch.setenv("TRACE_SINK", "file"); monkeypatch.setenv("TRACE_DIR", str(tmp_path))
    path = trace.write(r)
    assert trace.verify(json.loads(Path(path).read_text(encoding="utf-8"))) == []
    with pytest.raises(trace.TraceWriteError):
        trace.write(r)


def _blob(monkeypatch, statuses):
    import httpx
    from pipeline import http
    calls = []

    def put(url, **kw):
        calls.append({"url": url, **kw})
        s = statuses.pop(0)
        if s is None:
            raise httpx.ConnectTimeout("x")
        return SimpleNamespace(status_code=s)
    monkeypatch.setattr(httpx, "put", put); monkeypatch.setattr(http, "token", lambda scope: "t")
    monkeypatch.setattr(trace.time, "sleep", lambda s: None); monkeypatch.setenv("TRACE_SINK", "blob")
    return calls


@pytest.mark.parametrize("statuses,tries", [([201], 1), ([503, 201], 2), ([None, 409], 2)])
def test_blob_store_create_only_with_retry(monkeypatch, statuses, tries):
    _, r = ask(monkeypatch, [finding()])
    calls = _blob(monkeypatch, statuses)
    assert trace.write(r).endswith(f"{r['trace_id']}.json") and len(calls) == tries
    assert calls[0]["headers"]["If-None-Match"] == "*"


@pytest.mark.parametrize("statuses", [[403], [409], [503, 503, 503], [None, None, None]])
def test_blob_store_failure_raises(monkeypatch, statuses):
    _, r = ask(monkeypatch, [finding()])
    _blob(monkeypatch, statuses)
    with pytest.raises(trace.TraceWriteError):
        trace.write(r)


def test_unknown_sink_is_an_error_not_a_silent_skip(monkeypatch):
    monkeypatch.setenv("TRACE_SINK", "blobb")
    assert trace.enabled()
    with pytest.raises(trace.TraceWriteError):
        trace.write({})
