"""Support check (ADR-0031): parsing, fail-safe behaviour and routing, without a model call."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from agents.support import (Verdict, apply_support, build_user_message, definition_for,  # noqa: E402
                            parse_verdict, route_after_support)


def test_parse_valid_verdicts():
    assert parse_verdict('{"verdict": "SUPPORTED", "reason": "ok"}').verdict == "SUPPORTED"
    assert parse_verdict('{"verdict": "not_supported", "reason": "breach, not convenience"}').verdict == "NOT_SUPPORTED"


def test_unreadable_judge_output_is_unverified_not_rejected():
    for bad in ["", "not json", '{"verdict": "MAYBE"}', "[]"]:
        assert parse_verdict(bad).verdict == "UNVERIFIED"


def test_unverified_findings_are_kept():
    kept, rejected = apply_support(["f1", "f2"], [Verdict("UNVERIFIED", ""), Verdict("NOT_SUPPORTED", "")])
    assert kept == ["f1"] and rejected == 1


def test_all_rejected_answer_becomes_not_found_or_abstain():
    assert route_after_support("ANSWERED", [], 2, "NOT_FOUND")[0] == "NOT_FOUND"
    assert route_after_support("ANSWERED", [], 2, "ABSTAIN")[0] == "ABSTAIN"


def test_partial_rejection_keeps_the_answer():
    assert route_after_support("ANSWERED", ["f1"], 1)[0] == "ANSWERED"


def test_other_statuses_untouched():
    assert route_after_support("NOT_FOUND", [], 0)[0] == "NOT_FOUND"
    assert route_after_support("ABSTAIN", [], 0)[0] == "ABSTAIN"


def test_judge_sees_the_taxonomy_definition_and_only_the_cited_text():
    msg = build_user_message("Governing Law", "Delaware law governs.", ["This Agreement is governed by Delaware law."])
    assert definition_for("Governing Law") in msg and "Delaware law governs." in msg
    assert "[Cited text 1]" in msg and "[Cited text 2]" not in msg


def test_category_prompt_never_shows_the_claim():
    msg = build_user_message("Non-Compete", "Theismann may not grant others rights.", ["Exclusive license text."], "category")
    assert "Theismann may not grant others rights." not in msg and "Claim:" not in msg
    assert definition_for("Non-Compete") in msg and "Exclusive license text." in msg


# ---- the live gate (ADR-0031) ----
from types import SimpleNamespace  # noqa: E402

import agents.support as support  # noqa: E402


def _finding(text="claim", clause="C1"):
    return SimpleNamespace(statement=text, citations=[SimpleNamespace(clause=clause, valid=True)])


def _patch(monkeypatch, verdicts, category="Non-Compete"):
    monkeypatch.setenv("SUPPORT_CHECK", "on")
    it = iter(verdicts)
    monkeypatch.setattr(support, "judge", lambda *a, **k: Verdict(next(it), "r", 10))
    import agents.taxonomy_snapshot as ts
    monkeypatch.setattr(ts, "classify", lambda q: SimpleNamespace(name=category) if category else None)


def _lookup(cid):
    return SimpleNamespace(content="clause text")


def test_gate_sends_all_rejected_answer_to_a_reviewer(monkeypatch):
    _patch(monkeypatch, ["NOT_SUPPORTED", "NOT_SUPPORTED"])
    status, reason, kept, counts, tokens = support.gate("non-compete?", "ANSWERED", [_finding(), _finding()], _lookup)
    assert status == "ABSTAIN" and "rejected all 2" in reason and counts == {"not_supported": 2} and tokens == 20


def test_gate_keeps_answer_when_one_finding_holds(monkeypatch):
    _patch(monkeypatch, ["SUPPORTED", "NOT_SUPPORTED"])
    status, _, kept, counts, _ = support.gate("non-compete?", "ANSWERED", [_finding("a"), _finding("b")], _lookup)
    assert status == "ANSWERED" and [f.statement for f in kept] == ["a"]


def test_gate_skips_questions_without_an_approved_category(monkeypatch):
    _patch(monkeypatch, [], category=None)
    status, _, kept, counts, _ = support.gate("anything?", "ANSWERED", [_finding()], _lookup)
    assert status == "ANSWERED" and counts == {"unchecked": 1}


def test_gate_off_and_non_answers_untouched(monkeypatch):
    _patch(monkeypatch, [])
    monkeypatch.setenv("SUPPORT_CHECK", "off")
    assert support.gate("q", "ANSWERED", [_finding()], _lookup)[0] == "ANSWERED"
    monkeypatch.setenv("SUPPORT_CHECK", "on")
    assert support.gate("q", "NOT_FOUND", [], _lookup)[0] == "NOT_FOUND"
