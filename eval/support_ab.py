"""Support check on the SAME answers, with and without it (ADR-0031). Development set only.

For each (contract, category) question: retrieve once, generate once, run the citation check,
then ask the judge about every finding that passed. Outcomes are scored three ways on the same
answers, so run-to-run noise cannot affect the comparison:
    base       today's system
    judge_nf   judge rejects every finding -> NOT_FOUND
    judge_ab   judge rejects every finding -> ABSTAIN (a reviewer decides)

Usage (repo root, venv active, evaluation deployment):
    $env:CHAT_DEPLOYMENT = "gpt-5.4-mini-eval"
    python eval/support_ab.py --cuad-root "$HOME/Documents/cuad" --contracts all20
    python eval/support_ab.py --cuad-root "$HOME/Documents/cuad" --contracts all20 --judge-prompt category

Writes eval/results/support-ab-<set>-<time>.json with every false claim of the base system and
every finding the judge rejected: statement, quotes, judge reason, and the lawyers' labelled
text. CUAD is public data. Read those cases before trusting the numbers.
Never run on rest30 until the design is frozen: that set is the final yardstick.
"""
import argparse
import csv
import json
import os
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "eval"))
sys.path.insert(0, str(REPO / "ingestion"))

ARMS = ("base", "judge_nf", "judge_ab")


def outcome(present: bool, status: str) -> str:
    if status in ("ABSTAIN", "ERROR"):
        return status
    if present:
        return "correct" if status == "ANSWERED" else "MISSED"
    return "correct" if status == "NOT_FOUND" else "FALSE_CLAIM"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cuad-root", required=True, type=Path)
    ap.add_argument("--contracts", choices=["first10", "next10", "all20", "rest30"], default="all20")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--judge-prompt", choices=["claim", "category"], default="claim")
    args = ap.parse_args()
    os.environ["RERANK"] = "false"
    os.environ["SUPPORT_CHECK"] = "off"         # this script applies the judge itself, on the same answers

    from agents.answer import TOP_N, generate, route, validate
    from agents.retrieve import search
    from agents.support import apply_support, judge, route_after_support
    from agent_eval import pick
    from pipeline.process import document_id
    from retrieval_eval import CATEGORIES, key, load_labels

    labels = load_labels(args.cuad_root)
    rows = list(csv.DictReader((REPO / "eval" / "eval_set.csv").open(encoding="utf-8", newline="")))
    tasks = []
    for r in pick(rows, args.contracts):
        lab = labels.get(key(r["file"]))
        if lab:
            doc = document_id((args.cuad_root / r["path"]).read_bytes())
            tasks += [(r, doc, c, lab[c]) for c in CATEGORIES if c in lab]
    if args.limit:
        tasks = tasks[:args.limit]
    print(f"{len(tasks)} questions ({args.contracts}), deployment {os.environ.get('CHAT_DEPLOYMENT', 'gpt-5.4-mini')}, judge prompt {args.judge_prompt}\n")

    def one(t):
        r, doc, cat, lab = t
        present = bool(lab["answers"])
        base = {"file": r["file"], "category": cat, "present": present, "labels": lab["answers"][:3]}
        try:
            hits = search(lab["question"], ["grp-legal"], doc_id=doc, k=20, rerank=False)[:TOP_N]
            if not hits:
                return {**base, **{a: "ABSTAIN" for a in ARMS}, "findings": [], "tokens": 0}
            raw, tokens = generate(lab["question"], hits)
            det = str(raw.get("determination", "unclear")).lower()
            findings, dropped, _ = validate(raw, hits)
            status, _ = route(det, findings, dropped)
            verdicts = []
            if status == "ANSWERED":          # the judge only matters when the system would answer
                for f in findings:
                    texts = [hits[int(c.clause.lstrip("C")) - 1].content for c in f.citations
                             if c.valid and c.clause.lstrip("C").isdigit()]
                    verdicts.append(judge(cat, f.statement, texts, args.judge_prompt))
            kept, rejected = apply_support(findings, verdicts) if verdicts else (findings, 0)
            nf, _ = route_after_support(status, kept, rejected, "NOT_FOUND")
            ab, _ = route_after_support(status, kept, rejected, "ABSTAIN")
            detail = [{"statement": f.statement, "quotes": [c.quote for c in f.citations if c.valid],
                       "verdict": v.verdict, "reason": v.reason} for f, v in zip(findings, verdicts)]
            return {**base, "base": outcome(present, status), "judge_nf": outcome(present, nf),
                    "judge_ab": outcome(present, ab), "findings": detail,
                    "tokens": tokens + sum(v.tokens for v in verdicts), "judge_tokens": sum(v.tokens for v in verdicts)}
        except Exception as e:
            return {**base, **{a: "ERROR" for a in ARMS}, "error": str(e)[:200], "findings": [], "tokens": 0}

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        res = list(pool.map(one, tasks))

    print("Outcomes on the same answers:")
    print(f"  {'':12s} " + "  ".join(f"{a:>9s}" for a in ARMS))
    for o in ("correct", "MISSED", "FALSE_CLAIM", "ABSTAIN", "ERROR"):
        print(f"  {o:12s} " + "  ".join(f"{sum(x[a] == o for x in res):9d}" for a in ARMS))
    v = Counter(f["verdict"] for x in res for f in x["findings"])
    print(f"\nJudge verdicts on {sum(v.values())} findings: {dict(v)}")
    fixed = [x for x in res if x["base"] == "FALSE_CLAIM" and x["judge_nf"] == "correct"]
    broke = [x for x in res if x["base"] == "correct" and x["judge_nf"] != "correct"]
    print(f"False claims fixed by the judge: {len(fixed)} of {sum(x['base'] == 'FALSE_CLAIM' for x in res)}")
    print(f"Correct answers the judge broke:  {len(broke)}  (each one is a found clause now reported as missing)")
    for x in broke[:10]:
        f = next((f for f in x["findings"] if f["verdict"] == "NOT_SUPPORTED"), {})
        print(f"  BROKE  {x['category']:28s} {x['file'][:40]}  judge: {f.get('reason', '')[:110]}")
    remaining = [x for x in res if x["judge_nf"] == "FALSE_CLAIM"]
    print(f"False claims the judge let through: {len(remaining)}")
    for x in remaining[:10]:
        f = x["findings"][0] if x["findings"] else {}
        print(f"  KEPT   {x['category']:28s} {x['file'][:40]}  claim: {f.get('statement', '')[:100]}")

    out = REPO / "eval" / "results" / f"support-ab-{args.judge_prompt}-{args.contracts}-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.write_text(json.dumps({"contracts": args.contracts, "deployment": os.environ.get("CHAT_DEPLOYMENT", "gpt-5.4-mini"),
                               "judge": os.environ.get("JUDGE_DEPLOYMENT", "same as chat"), "judge_prompt": args.judge_prompt,
                               "seconds": round(time.time() - t0), "results": res}, indent=1), encoding="utf-8")
    print(f"\nSaved {out.relative_to(REPO)}  ({round(time.time() - t0)} s, "
          f"judge tokens {sum(x.get('judge_tokens', 0) for x in res)}, total {sum(x['tokens'] for x in res)})")


if __name__ == "__main__":
    main()
