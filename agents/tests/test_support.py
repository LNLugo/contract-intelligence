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
