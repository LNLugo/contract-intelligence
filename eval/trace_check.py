"""Control C3 test (ADR-0035): does every released finding trace to its exact source?

    python eval/trace_check.py --dir traces                     # check local records
    python eval/trace_check.py --download --out traces          # copy records from the trace store, then check
    python eval/trace_check.py --dir traces --live              # also compare cited chunks with the index today
    python eval/trace_check.py --dir traces --impact-doc <doc_id>   # which findings rested on this contract?

Pass: 100% of records hold. Exit code 1 on any failure, 2 when there is nothing to check
(an empty folder proves nothing, so it is not a pass).
--live differences are not failures: an index changes by design. They show why the text is stored.
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "ingestion"))
from agents.trace import impact, text_sha256, verify  # noqa: E402


def load(folder: Path) -> list[tuple[Path, dict | None]]:
    out = []
    for p in sorted(folder.rglob("*.json")):
        try:
            out.append((p, json.loads(p.read_text(encoding="utf-8"))))
        except ValueError:
            out.append((p, None))
    return out


def download(folder: Path, container: str) -> int:
    from azure.storage.filedatalake import DataLakeServiceClient
    from pipeline import http
    from pipeline.config import SETTINGS as S
    fs = DataLakeServiceClient(S.dfs_endpoint, credential=http._credential).get_file_system_client(container)
    n = 0
    for p in fs.get_paths():
        if p.is_directory:
            continue
        target = folder / p.name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(fs.get_file_client(p.name).download_file().readall())
        n += 1
    return n


def live_state(records: list[dict]) -> Counter:
    from pipeline import http
    from pipeline.config import SETTINGS as S
    cited = {(c["chunk_id"], c["text_sha256"]) for r in records for f in r["findings"] if f["disposition"] == "released"
             for c in f["citations"] if c["valid"]}
    url = f"{S.search_endpoint}/indexes/{S.index}/docs/search?api-version={S.search_api}"
    counts = Counter()
    for chunk_id, sha in sorted(cited):
        rows = http.request("POST", url, http.SEARCH_SCOPE, retry_404=False, json={
            "search": "*", "filter": f"id eq '{chunk_id}'", "select": "content", "top": 1}).json().get("value", [])
        state = "gone" if not rows else "same" if text_sha256(rows[0]["content"]) == sha else "changed"
        counts[state] += 1
        if state != "same":
            print(f"  index {state}: {chunk_id}")
    return counts


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="traces")
    ap.add_argument("--download", action="store_true")
    ap.add_argument("--out", default="traces")
    ap.add_argument("--container", default="trace-records")
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--impact-doc")
    a = ap.parse_args()
    folder = Path(a.out if a.download else a.dir)
    if a.download:
        print(f"Downloaded {download(folder, a.container)} record(s) to {folder}")
    loaded = load(folder)
    if not loaded:
        print(f"No records in {folder}: nothing was tested")
        return 2
    good, failed, findings = [], 0, Counter()
    for path, r in loaded:
        problems = ["not readable as JSON"] if not isinstance(r, dict) else verify(r)
        if problems:
            failed += 1
            print(f"FAIL {path.name}")
            for p in problems:
                print(f"     {p}")
        else:
            good.append(r)
            findings.update(f["disposition"] for f in r["findings"])
    print(f"\nRecords: {len(loaded)}  hold: {len(good)}  fail: {failed}")
    print("Findings in records that hold: " + (", ".join(f"{k} {v}" for k, v in sorted(findings.items())) or "none"))
    if a.live:
        print("Cited chunks against the index today: " + (", ".join(f"{k} {v}" for k, v in live_state(good).items()) or "none"))
    if a.impact_doc:
        hits = impact(good, doc_id=a.impact_doc)
        print(f"\nReleased findings that rest on {a.impact_doc}: {len(hits)}")
        for h in hits:
            print(f"  {h['created_at'][:19]}  {h['trace_id']}  {h['finding_id']}  {h['chunk_id']}  {h['statement'][:80]}")
    if not findings["released"]:
        print("No released findings in these records: C3 is not yet demonstrated")
        return 1 if failed else 2
    print("C3 " + ("FAIL" if failed else "PASS"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
