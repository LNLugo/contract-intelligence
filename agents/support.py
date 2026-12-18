"""Support check (ADR-0031): does the cited text actually establish the claim?

The citation check (ADR-0029) proves a quote is real. It cannot tell whether the quote supports
the conclusion drawn from it, and that is where the remaining false claims come from: a real
termination clause cited as "termination for convenience", a real license cited as "exclusive".

For each finding that passed the citation check, a second model call reads only:
  - the clause category and its definition from the approved taxonomy,
  - the finding's statement,
  - the full text of the clauses it cites.
It answers SUPPORTED or NOT_SUPPORTED with a one-sentence reason. The judge never sees the
question's other retrieved clauses or the first model's answer, so it cannot be argued into
agreement by them.

Fail-safe: if the judge call fails or returns something unreadable, the verdict is
UNVERIFIED and the finding is kept but counted; a broken judge must not silently delete answers.
"""
import json
import os
from dataclasses import dataclass

JUDGE_PROMPT = """You check one claim about a contract against the exact contract text it cites.

You are given a clause category with its definition, a claim, and the cited contract text.
Decide whether the cited text, on its own, establishes BOTH:
  1. the claim as stated, and
  2. that the contract contains a clause of this category, as the definition describes it.

Answer NOT_SUPPORTED when the cited text:
  - is about a related but different matter (for example termination for breach cited as
    termination for convenience, a non-exclusive grant cited as exclusivity),
  - only mentions the topic, a heading or a defined term without the operative obligation,
  - says the opposite, or applies only under conditions the claim leaves out,
  - needs an assumption or outside knowledge to reach the claim.
Answer SUPPORTED only if a careful lawyer reading just the cited text would agree with both points.

Return JSON only: {"verdict": "SUPPORTED" or "NOT_SUPPORTED", "reason": "<one sentence>"}"""

# v2.1 (2026-12-07): territory example removed, it contradicted the approved Non-Compete definition.
# v2 (2026-12-07): the first run showed the remaining false claims are category errors, not
# misreadings: an exclusivity clause filed as Non-Compete, a termination clause as Cap On
# Liability. The claim was accurate, so a claim-support judge agreed. This prompt never shows the
# claim: it asks only whether the cited text contains a clause of the category as defined.
CATEGORY_PROMPT = """You decide whether contract text contains a clause of one specific category.

You are given a clause category, its definition, and contract text. You are NOT told what anyone
concluded about the text. Read the definition strictly.

Answer SUPPORTED only if the text itself contains an operative provision that fits the definition.
Answer NOT_SUPPORTED when the text:
  - is a different kind of clause that shares words or a topic with the category (for example a
    confidentiality duty is not a non-compete; a termination right or an indemnity is not a cap on
    liability; a fixed term with no extension is not a renewal term; a payment for shares or
    warrants is not a license grant),
  - only mentions the topic, a heading or a defined term without the operative obligation,
  - needs an assumption or outside knowledge to fit the definition.

The definition is the authority: if it includes something, count it, even if an example above
seems to say otherwise.

Return JSON only: {"verdict": "SUPPORTED" or "NOT_SUPPORTED", "reason": "<one sentence>"}"""

PROMPTS = {"claim": JUDGE_PROMPT, "category": CATEGORY_PROMPT}


@dataclass
class Verdict:
    verdict: str        # SUPPORTED | NOT_SUPPORTED | UNVERIFIED
    reason: str
    tokens: int = 0


def definition_for(category: str | None) -> str:
    """The approved taxonomy definition for a category name, or "" if there is none."""
    if not category:
        return ""
    from .taxonomy_snapshot import snapshot
    for c in snapshot()["categories"]:
        if c["name"].lower() == category.lower():
            extra = ""
            if c.get("includes"):
                extra += " Includes: " + "; ".join(c["includes"]) + "."
            if c.get("excludes"):
                extra += " Excludes: " + "; ".join(c["excludes"]) + "."
            return c["definition"] + extra
    return ""


def build_user_message(category: str | None, statement: str, cited_texts: list[str], prompt: str = "claim") -> str:
    cat = category or "unspecified"
    definition = definition_for(category) or "(no definition available)"
    texts = "\n\n".join(f"[Cited text {i}]\n{t}" for i, t in enumerate(cited_texts, 1))
    claim = "" if prompt == "category" else f"Claim: {statement}\n\n"     # v2 never sees the claim
    return f"Category: {cat}\nDefinition: {definition}\n\n{claim}{texts}"


def parse_verdict(text: str) -> Verdict:
    try:
        d = json.loads(text or "")
        v = str(d.get("verdict", "")).upper().strip()
        if v in ("SUPPORTED", "NOT_SUPPORTED"):
            return Verdict(v, str(d.get("reason", ""))[:300])
    except (ValueError, AttributeError):
        pass
    return Verdict("UNVERIFIED", "judge output unreadable")


def judge(category: str | None, statement: str, cited_texts: list[str], prompt: str | None = None) -> Verdict:
    from pipeline import http
    from pipeline.config import SETTINGS as S
    from .answer import CHAT_MODEL
    model = os.environ.get("JUDGE_DEPLOYMENT", CHAT_MODEL)
    prompt = prompt or os.environ.get("JUDGE_PROMPT", "claim")
    body = {"model": model, "response_format": {"type": "json_object"}, "max_completion_tokens": 600,
            "messages": [{"role": "system", "content": PROMPTS[prompt]},
                         {"role": "user", "content": build_user_message(category, statement, cited_texts, prompt)}]}
    try:
        resp = http.request("POST", f"{S.aoai_endpoint}/chat/completions", http.COGNITIVE_SCOPE, json=body).json()
        v = parse_verdict(resp["choices"][0]["message"]["content"])
        v.tokens = resp.get("usage", {}).get("total_tokens", 0)
        return v
    except Exception as e:          # fail-safe: never silently delete an answer because the judge broke
        return Verdict("UNVERIFIED", f"judge call failed: {str(e)[:120]}")


def apply_support(findings: list, verdicts: list[Verdict]) -> tuple[list, int]:
    """Keep findings the judge did not reject. Returns (kept, rejected count)."""
    kept = [f for f, v in zip(findings, verdicts) if v.verdict != "NOT_SUPPORTED"]
    return kept, len(findings) - len(kept)


def route_after_support(status: str, kept: list, rejected: int, on_reject: str = "NOT_FOUND") -> tuple[str, str]:
    """An ANSWERED result whose every finding the judge rejected becomes on_reject
    (NOT_FOUND or ABSTAIN); anything else is unchanged."""
    if status == "ANSWERED" and not kept and rejected:
        return on_reject, f"support check rejected all {rejected} finding(s)"
    return status, ""


def gate(question: str, status: str, findings: list, lookup) -> tuple[str, str, list, dict, int]:
    """The live support check (ADR-0031): runs only on an ANSWERED result whose question maps to
    an approved taxonomy category. lookup(clause_id) returns the cited Hit. Findings the judge
    rejects are dropped; if it rejects all of them, the answer goes to a reviewer (ABSTAIN),
    the policy frozen before the final test. SUPPORT_CHECK=off disables it (evaluation baselines).
    Returns (status, reason, findings kept, verdict counts, judge tokens)."""
    from collections import Counter
    from concurrent.futures import ThreadPoolExecutor
    from .taxonomy_snapshot import classify
    if os.environ.get("SUPPORT_CHECK", "on") == "off" or status != "ANSWERED" or not findings:
        return status, "", findings, {}, 0
    cat = classify(question)
    if cat is None:                       # no approved definition to judge against: leave it, but say so
        return status, "", findings, {"unchecked": len(findings)}, 0

    def one(f):
        texts = [h.content for h in (lookup(c.clause) for c in f.citations if c.valid) if h is not None]
        return judge(cat.name, f.statement, texts, "category")

    with ThreadPoolExecutor(max_workers=min(4, len(findings))) as pool:     # in parallel: latency of one call
        verdicts = list(pool.map(one, findings))
    for f, v in zip(findings, verdicts):           # per finding, for the reviewer and the trace (ADR-0035)
        f.verdict, f.verdict_reason = v.verdict, v.reason
    kept, rejected = apply_support(findings, verdicts)
    new_status, reason = route_after_support(status, kept, rejected, "ABSTAIN")
    counts = dict(Counter(v.verdict.lower() for v in verdicts))
    return new_status, reason, (kept if kept else findings), counts, sum(v.tokens for v in verdicts)
