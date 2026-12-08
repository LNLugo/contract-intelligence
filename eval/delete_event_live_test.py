"""Live test of the delete event (ADR-0033): deleting a contract file removes it from the index
without a reconcile run, and the previous version of the same contract comes back. Cleans up.
Laptop, venv active, az login. Uses two small CUAD contracts outside the evaluation set.

    python eval/delete_event_live_test.py --cuad-root "$HOME/Documents/cuad"

Steps, each checked:
  1. upload version 1 and version 2 of one demo contract, wait until both are indexed and v1 is hidden
  2. delete v2's file, NO reconcile: v2's chunks gone and v1 searchable again, timed
  3. delete v1's file, NO reconcile: nothing left in the index, timed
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
from pipeline.sync import lake                           # noqa: E402

CONTRACT = "DEMO-DELETE-EVENT-TEST"


def visible(doc_id: str) -> int:
    return len(search("agreement", ["grp-legal"], doc_id=doc_id, k=5, rerank=False))


def wait_for(label: str, condition, timeout: int = 600, step: int = 5) -> float:
    t0 = time.time()
    while time.time() - t0 < timeout:
        if condition():
            return time.time() - t0
        time.sleep(step)
    raise SystemExit(f"Timed out after {timeout} s waiting for: {label}. Check the Function logs and the ingest-poison queue")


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

    print("1. Upload two versions and wait until settled")
    upload(p1, d1, "2025-01-01")
    wait_for("v1 indexed", lambda: bool(existing_ids(d1)), step=10)
    upload(p2, d2, "2026-01-01")
    wait_for("v2 indexed", lambda: bool(existing_ids(d2)), step=10)
    wait_for("v1 superseded", lambda: is_superseded(d1), timeout=120)
    results.append(check("starting state", visible(d2) > 0 and visible(d1) == 0,
                         f"v2 {visible(d2)} hits, v1 {visible(d1)} hits"))

    print("2. Delete version 2's file (no reconcile)")
    fs.get_file_client(f"inbox/{d2}.pdf").delete_file()
    secs = wait_for("v2 removed and v1 back", lambda: not existing_ids(d2) and not is_superseded(d1), timeout=300)
    results.append(check("v2 removed by the event", not existing_ids(d2), f"{len(existing_ids(d2))} chunks, {secs:.0f} s"))
    results.append(check("v1 reinstated", visible(d1) > 0, f"{visible(d1)} hits"))

    print("3. Delete version 1's file (no reconcile)")
    fs.get_file_client(f"inbox/{d1}.pdf").delete_file()
    secs = wait_for("v1 removed", lambda: not existing_ids(d1), timeout=300)
    results.append(check("index clean", not existing_ids(d1), f"{len(existing_ids(d1))} chunks, {secs:.0f} s"))

    print(f"\n{sum(results)} of {len(results)} checks passed")
    sys.exit(0 if all(results) else 1)


if __name__ == "__main__":
    main()
