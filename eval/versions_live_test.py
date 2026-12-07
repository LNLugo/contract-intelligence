"""Live test of contract versions (ADR-0032), end to end through the event-driven path, then
cleaned up. Laptop, venv active, az login. Uses two small CUAD contracts outside the evaluation
set as two versions of one demo contract.

    python eval/versions_live_test.py --cuad-root "$HOME/Documents/cuad"

Steps, each checked:
  1. upload version 1 (effective 2025-01-01) and wait until indexed: v1 searchable
  2. upload version 2 (effective 2026-01-01) and wait: v2 searchable, v1 NOT searchable
  3. delete v2's file and reconcile: v1 searchable again (previous version reinstated)
  4. delete v1's file and reconcile: nothing left in the index
Costs two small Document Intelligence extractions.
"""
import argparse
import csv
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "ingestion"))

from agents.retrieve import search                       # noqa: E402
from pipeline.index import existing_ids, is_superseded   # noqa: E402
from pipeline.process import document_id                 # noqa: E402
from pipeline.sync import lake, run                      # noqa: E402

CONTRACT = "DEMO-VERSIONS-TEST"


def visible(doc_id: str) -> int:
    return len(search("agreement", ["grp-legal"], doc_id=doc_id, k=5, rerank=False))


def wait_indexed(doc_id: str, timeout: int = 600) -> float:
    t0 = time.time()
    while time.time() - t0 < timeout:
        if existing_ids(doc_id):
            return time.time() - t0
        time.sleep(10)
    raise SystemExit(f"{doc_id} not indexed after {timeout} s: check the Function and the poison queue")


def check(label: str, ok: bool, detail: str) -> bool:
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: {detail}")
    return ok


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cuad-root", required=True, type=Path)
    a = ap.parse_args()

    used = {r["path"].replace("\\", "/") for r in csv.DictReader((REPO / "eval" / "eval_set.csv").open(encoding="utf-8"))}
    pdfs = sorted((p for p in a.cuad_root.rglob("*.pdf") if str(p.relative_to(a.cuad_root)).replace("\\", "/") not in used),
                  key=lambda p: p.stat().st_size)
    picks = []
    for p in pdfs:
        d = document_id(p.read_bytes())
        if not existing_ids(d):
            picks.append((p, d))
        if len(picks) == 2:
            break
    (p1, d1), (p2, d2) = picks
    fs = lake()
    print(f"Version 1: {p1.name[:60]} ({d1})\nVersion 2: {p2.name[:60]} ({d2})\n")
    results = []

    def upload(p, d, eff):
        meta = {"original_name": p.name.encode("ascii", "ignore").decode()[:250], "contract_type": "Test",
                "business_unit": "legal", "allowed_groups": "grp-legal",
                "contract_id": CONTRACT, "effective_date": eff}
        fs.get_file_client(f"inbox/{d}.pdf").upload_data(p.read_bytes(), overwrite=True, metadata=meta)

    print("1. Upload version 1")
    upload(p1, d1, "2025-01-01")
    print(f"   indexed in {wait_indexed(d1):.0f} s")
    results.append(check("v1 searchable", visible(d1) > 0, f"{visible(d1)} hits"))

    print("2. Upload version 2 (newer effective date)")
    upload(p2, d2, "2026-01-01")
    print(f"   indexed in {wait_indexed(d2):.0f} s")
    for _ in range(12):                              # the Function settles versions right after indexing
        if is_superseded(d1):
            break
        time.sleep(5)
    results.append(check("v2 searchable", visible(d2) > 0, f"{visible(d2)} hits"))
    results.append(check("v1 hidden", visible(d1) == 0 and is_superseded(d1),
                         f"{visible(d1)} hits, superseded={is_superseded(d1)}"))

    print("3. Delete version 2's file, reconcile")
    fs.get_file_client(f"inbox/{d2}.pdf").delete_file()
    print("  ", run(do_apply=True))
    results.append(check("v2 removed", not existing_ids(d2), f"{len(existing_ids(d2))} chunks"))
    results.append(check("v1 reinstated", visible(d1) > 0 and not is_superseded(d1), f"{visible(d1)} hits"))

    print("4. Clean up: delete version 1's file, reconcile")
    fs.get_file_client(f"inbox/{d1}.pdf").delete_file()
    print("  ", run(do_apply=True))
    results.append(check("index clean", not existing_ids(d1), f"{len(existing_ids(d1))} chunks"))

    print(f"\n{sum(results)} of {len(results)} checks passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
