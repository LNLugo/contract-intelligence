"""Measure retrieval against CUAD's lawyer labels before any generation (ADR-0012, ADR-0019).

For each evaluation contract and each clause category below, ask the category's CUAD
question scoped to that contract, and mark every one of the top 20 chunks as relevant or not
(relevant = holds the labelled clause text), for:
  * hybrid ranking (BM25 + vector, RRF), no reranker
  * the same candidates reranked by the semantic ranker
Reports Recall@1/5/8/20, MRR and nDCG@5/@8 for both (eval/ranking_metrics.py), by category
and by contract length, and writes the per-query relevance lists to a JSON file plus a
markdown summary. Also records the top reranker score for categories that are present and absent in the
contract: the data needed to calibrate the abstention threshold (ADR-0009).

Usage (repo root, venv active):
    python eval/retrieval_eval.py --cuad-root "$HOME/Documents/cuad"
    python eval/retrieval_eval.py --cuad-root ... --limit 5         # quick check first

Cost: one embedding and two searches per (contract, category); the semantic ranker's free
plan allows 1,000 queries per month, and a full run uses about 500.
"""
import argparse
import csv
import json
import re
import statistics
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "eval"))
from agents.retrieve import query_vector, search  # noqa: E402
from pipeline.process import document_id  # noqa: E402
from ranking_metrics import ndcg_at, recall_at, rr  # noqa: E402

CATEGORIES = [
    "Governing Law", "Termination For Convenience", "Cap On Liability", "Anti-Assignment",
    "Exclusivity", "Non-Compete", "Audit Rights", "Insurance", "Renewal Term", "License Grant",
]


def norm(text: str) -> list[str]:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).split()


def contains(chunk: str, answer: str, window: int = 8) -> bool:
    """True if the chunk holds the labelled clause: the whole answer if short, otherwise any
    8-word run of it (tolerates PDF extraction differences and clauses split across chunks)."""
    a, c = norm(answer), " " + " ".join(norm(chunk)) + " "
    if not a:
        return False
    if len(a) <= window:
        return f" {' '.join(a)} " in c
    return any(f" {' '.join(a[i:i + window])} " in c for i in range(0, len(a) - window + 1))


def load_labels(cuad_root: Path) -> dict:
    """{normalized contract title: {category: {"question": str, "answers": [str]}}}"""
    path = next(cuad_root.rglob("CUAD_v1.json"))
    data = json.loads(path.read_text(encoding="utf-8"))["data"]
    labels = {}
    for doc in data:
        cats = {}
        for para in doc["paragraphs"]:
            for qa in para["qas"]:
                cat = qa["id"].split("__")[-1]
                details = qa["question"].split("Details:")[-1].strip()
                cats[cat] = {"question": details, "answers": [a["text"] for a in qa["answers"]]}
        labels[key(doc["title"])] = cats
    return labels


def key(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", re.sub(r"\.pdf$", "", name, flags=re.I).lower())


def relevance(hits, answers) -> list[int]:
    return [1 if any(contains(h.content, a) for a in answers) else 0 for h in hits]


def first_rank(rel: list[int]) -> int | None:
    return next((i for i, r in enumerate(rel, 1) if r), None)


KS = (1, 5, 8, 20)
NDCG_KS = (5, 8)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cuad-root", required=True, type=Path)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()

    labels = load_labels(args.cuad_root)
    rows = list(csv.DictReader((REPO / "eval" / "eval_set.csv").open()))
    if args.limit:
        rows = rows[:args.limit]

    tasks, unmatched = [], []
    for r in rows:
        lab = labels.get(key(r["file"]))
        if lab is None:
            unmatched.append(r["file"])
            continue
        doc = document_id((args.cuad_root / r["path"]).read_bytes())
        for cat in CATEGORIES:
            if cat in lab:
                tasks.append((r, doc, cat, lab[cat]))
    print(f"{len(rows)} contracts, {len(tasks)} (contract, category) queries, {len(unmatched)} without labels")

    def run(t):
        r, doc, cat, lab = t
        vec = query_vector(lab["question"])
        hybrid = search(lab["question"], ["grp-legal"], doc_id=doc, k=20, rerank=False, vector=vec)
        reranked = search(lab["question"], ["grp-legal"], doc_id=doc, k=20, rerank=True, vector=vec)
        present = bool(lab["answers"])
        h_rel = relevance(hybrid, lab["answers"]) if present else []
        r_rel = relevance(reranked, lab["answers"]) if present else []
        # relevant chunks known for this query: union over both rankings (same document, top 20)
        n_rel = len({h.id for h, x in zip(hybrid, h_rel) if x} | {h.id for h, x in zip(reranked, r_rel) if x})
        return {
            "file": r["file"], "group": r["group"], "category": cat, "present": present,
            "doc_chunks_seen": len(hybrid),
            "hybrid_rank": first_rank(h_rel) if present else None,
            "rerank_rank": first_rank(r_rel) if present else None,
            "hybrid_rel": h_rel, "rerank_rel": r_rel, "n_relevant": n_rel,
            "rerank_scored": any(h.reranker_score is not None for h in reranked),
            "top_reranker_score": reranked[0].reranker_score if reranked else None,
        }

    t0 = time.time()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(run, tasks))

    unscored = sum(1 for x in results if x["doc_chunks_seen"] and not x["rerank_scored"])
    if unscored:
        print(f"\nWARNING: {unscored} of {len(results)} reranked queries came back without reranker scores. "
              "The semantic ranker's free monthly quota is probably used up, so the 'Reranked' figures below "
              "are just hybrid order and must not be reported.")

    def metrics(rs, field) -> dict:
        """field: 'hybrid_rel' or 'rerank_rel'. Only queries where the clause is present count;
        nDCG also skips queries whose clause text matched no chunk in the top 20 (n_relevant 0)
        and scores them separately as misses in recall and MRR."""
        rs = [x for x in rs if x["present"]]
        if not rs:
            return {}
        m = {"n": len(rs)}
        for k in KS:
            m[f"R@{k}"] = statistics.mean(recall_at(x[field], k) for x in rs)
        m["MRR"] = statistics.mean(rr(x[field]) for x in rs)
        scored = [x for x in rs if x["n_relevant"]]
        for k in NDCG_KS:
            m[f"nDCG@{k}"] = statistics.mean(ndcg_at(x[field], k, x["n_relevant"]) for x in scored) if scored else float("nan")
        return m

    cols = [f"R@{k}" for k in KS] + ["MRR"] + [f"nDCG@{k}" for k in NDCG_KS]

    def row(label, m) -> str:
        return f"| {label} | {m['n']} | " + " | ".join(
            f"{m[c]:.2f}" if c.startswith(("MRR", "nDCG")) else f"{m[c]:.0%}" for c in cols) + " |"

    md = [f"# Retrieval run {time.strftime('%Y-%m-%d %H:%M')}", "",
          f"{len(results)} queries, {sum(1 for x in results if x['present'])} with the clause present. "
          "A chunk is relevant if it holds any 8-word run of the CUAD-labelled clause text. "
          "Recall@k is a hit rate (any relevant chunk in the top k); nDCG is binary, the ideal ranking "
          "putting every relevant chunk found in the top 20 first.", ""]
    if unscored:
        md += [f"**Warning:** {unscored} reranked queries had no reranker scores (quota); the reranked tables are not valid.", ""]
    for field, name in (("hybrid_rel", "Hybrid (BM25 + vector, RRF)"), ("rerank_rel", "Reranked (semantic ranker)")):
        md += [f"## {name}", "", "| category | n | " + " | ".join(cols) + " |", "|---|---|" + "---|" * len(cols)]
        for cat in CATEGORIES + ["ALL"]:
            rs = results if cat == "ALL" else [x for x in results if x["category"] == cat]
            m = metrics(rs, field)
            if m:
                md.append(row(f"**{cat}**" if cat == "ALL" else cat, m))
        md += ["", "By contract length:", "", "| length | n | " + " | ".join(cols) + " |", "|---|---|" + "---|" * len(cols)]
        for g in ("typical", "long", "very_long"):
            m = metrics([x for x in results if x["group"] == g], field)
            if m:
                md.append(row(g, m))
        md.append("")
    print("\n" + "\n".join(md))

    pres = [x["top_reranker_score"] for x in results if x["present"] and x["top_reranker_score"] is not None]
    absn = [x["top_reranker_score"] for x in results if not x["present"] and x["top_reranker_score"] is not None]
    if pres and absn:
        print("\nTop reranker score (abstention calibration, ADR-0009):")
        print(f"  clause present: median {statistics.median(pres):.2f}, p10 {sorted(pres)[len(pres)//10]:.2f}  (n={len(pres)})")
        print(f"  clause absent:  median {statistics.median(absn):.2f}, p90 {sorted(absn)[int(len(absn)*0.9)]:.2f}  (n={len(absn)})")

    out = REPO / "eval" / "results" / f"retrieval-{time.strftime('%Y%m%d-%H%M%S')}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.with_suffix(".md").write_text("\n".join(md) + "\n", encoding="utf-8")
    out.write_text(json.dumps({"categories": CATEGORIES, "seconds": round(time.time() - t0, 1),
                               "unmatched": unmatched, "results": results}, indent=2))
    print(f"\n{len(results)} queries in {time.time() - t0:.0f} s. Results: {out} and {out.with_suffix('.md')}")


if __name__ == "__main__":
    main()
