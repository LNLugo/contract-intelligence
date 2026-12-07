"""Make the index match storage for access and existence (ADR-0030). Laptop, venv active,
signed in with az login. The Function also has a nightly timer for it (06:00 UTC), which does
not fire reliably on Flex Consumption (ADR-0030 update): run this after bulk changes.

    python ingestion/reconcile.py                 # dry run: print the plan, change nothing
    python ingestion/reconcile.py --apply         # apply it (refuses to remove >10% unless --force)
    python ingestion/reconcile.py --backfill-eval --cuad-root "$HOME/Documents/cuad"
        # one time: write the evaluation contracts' groups into storage metadata, using the
        # rule batch_ingest.py indexed them with, so storage is the source of truth for them too
"""
import argparse
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipeline.sync import lake, run      # noqa: E402


def backfill_eval(cuad_root: Path) -> None:
    from batch_ingest import access_for
    from pipeline.process import document_id
    fs = lake()
    rows = list(csv.DictReader((Path(__file__).resolve().parent.parent / "eval" / "eval_set.csv").open(encoding="utf-8")))
    done = 0
    for r in rows:
        doc_id = document_id((cuad_root / r["path"]).read_bytes())
        f = fs.get_file_client(f"eval/{doc_id}.pdf")
        if not f.exists():
            print(f"  not in storage: eval/{doc_id}.pdf ({r['file'][:50]})")
            continue
        unit, groups = access_for(r["type"])
        meta = dict(f.get_file_properties().metadata or {})
        meta.update({"allowed_groups": ",".join(groups), "contract_type": r["type"], "business_unit": unit})
        f.set_metadata(meta)
        done += 1
    print(f"Backfilled access metadata on {done} of {len(rows)} evaluation contracts.")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--backfill-eval", action="store_true")
    ap.add_argument("--cuad-root", type=Path)
    a = ap.parse_args()
    if a.backfill_eval:
        if not a.cuad_root:
            sys.exit("--backfill-eval needs --cuad-root")
        backfill_eval(a.cuad_root)
        return
    print(json.dumps(run(a.apply, a.force), indent=1))


if __name__ == "__main__":
    main()
