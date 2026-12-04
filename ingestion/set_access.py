"""Change who can see one contract, and apply it to the index immediately (ADR-0030).

    python ingestion/set_access.py 0123456789abcdef --groups grp-legal
    python ingestion/set_access.py 0123456789abcdef --groups grp-legal,grp-procurement
    python ingestion/set_access.py 0123456789abcdef --revoke-all

Writes storage first (the source of truth), then the index. If the index write fails,
the nightly reconcile converges it to storage.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pipeline.access import SAFE_DOC, parse_groups   # noqa: E402
from pipeline.index import set_groups                   # noqa: E402
from pipeline.sync import PREFIXES, lake               # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("doc_id")
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--groups")
    g.add_argument("--revoke-all", action="store_true")
    a = ap.parse_args()
    if not SAFE_DOC.match(a.doc_id):
        sys.exit(f"Not a document id: {a.doc_id}")
    groups = [] if a.revoke_all else parse_groups({"allowed_groups": a.groups})
    if not a.revoke_all and not groups:
        sys.exit("No valid group names given (letters, digits, - and _ only)")

    fs = lake()
    f = next((fs.get_file_client(p + a.doc_id + ".pdf") for p in PREFIXES
              if fs.get_file_client(p + a.doc_id + ".pdf").exists()), None)
    if f is None:
        sys.exit(f"No contract {a.doc_id}.pdf under {', '.join(PREFIXES)}")
    meta = dict(f.get_file_properties().metadata or {})
    meta["allowed_groups"] = ",".join(groups)
    if not groups:
        meta.pop("allowed_groups")
    f.set_metadata(meta)
    n = set_groups(a.doc_id, groups)       # [] = nobody: chunks stay, no filter can match them
    action = f"groups set to {','.join(groups)}" if groups else "now reachable by nobody (groups emptied)"
    print(f"{f.path_name}: storage updated; index: {n} chunks {action}")


if __name__ == "__main__":
    main()
