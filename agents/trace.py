"""Source-to-answer trace (ADR-0035, control C3): one self-contained record per /ask request.

The audit log says that a question was asked. This record says exactly what the answer rested on:
who asked, the filter applied, every chunk retrieved, the text the model was shown, every finding
proposed, what happened to each one, and the model, prompts, taxonomy and settings in force.

Design rules:
- Written BEFORE the answer is released. If the write fails, the API withholds the answer.
- Self-contained: holds the text of the chunks sent to the model. A chunk ID is document + position,
  so re-chunking can put different text behind the same ID; the stored text and hash cannot drift.
- It contains contract text and the question, so it needs contract-level access control. Nothing
  from it goes to the application log except its ID and hash.
- record_sha256 finds accidental or partial change. It is not a signature: someone who can rewrite
  the record can rewrite the hash. Protection against that is the container's immutability policy.
"""
import hashlib
import json
import os
import time
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = "1.0"
STORAGE_SCOPE = "https://storage.azure.com/.default"
DISPOSITIONS = {"released", "sent_to_reviewer", "citation_failed", "judge_rejected", "explains_absence"}


class TraceWriteError(RuntimeError):
    """The record could not be stored. The answer must not be released."""


def text_sha256(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def record_hash(record: dict) -> str:
    body = {k: v for k, v in record.items() if k != "record_sha256"}
    return text_sha256(json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":")))


def evidence_item(hit, rank: int, clause: str | None, search: int = 1) -> dict:
    """One retrieved chunk. clause is the label the model saw (C1, C2, ...); None means the chunk was
    a candidate that was not sent. Text is kept only for chunks that were sent."""
    sent = clause is not None
    return {"search": search, "rank": rank, "sent": sent, "clause": clause or "", "chunk_id": hit.id,
            "doc_id": hit.doc_id, "file_name": hit.file_name, "section_heading": hit.section_heading,
            "page_start": hit.page_start, "page_end": hit.page_end, "score": hit.score,
            "reranker_score": hit.reranker_score, "text_sha256": text_sha256(hit.content),
            "text": hit.content if sent else None}


def finding_items(status: str, proposed: list, shown: list, citation_failed: list) -> list[dict]:
    """Every finding the model proposed, with what happened to it."""
    shown_ids = {id(f) for f in shown}
    out = []
    for f in [*proposed, *citation_failed]:
        if any(f is x for x in citation_failed):
            d = "citation_failed"
        elif status == "ANSWERED":
            d = "released" if id(f) in shown_ids else "judge_rejected"
        elif getattr(f, "verdict", "") == "NOT_SUPPORTED":
            d = "judge_rejected"
        elif status == "ABSTAIN":
            d = "sent_to_reviewer"
        else:
            d = "explains_absence"          # NOT_FOUND: evidence cited to explain why
        out.append({"finding_id": f"F{len(out) + 1}", "disposition": d, "statement": f.statement,
                    "verdict": getattr(f, "verdict", "") or "NOT_JUDGED",
                    "verdict_reason": getattr(f, "verdict_reason", ""),
                    "citations": [asdict(c) for c in f.citations]})
    return out


def _config(detail: dict) -> dict:
    """Everything that can change an answer without the code changing."""
    from pipeline.config import SETTINGS as S
    from . import answer, support
    from .agent import SYSTEM as AGENT_PROMPT
    from .prompts import PROMPTS
    from .taxonomy_snapshot import snapshot
    tax = snapshot()
    agent = detail.get("mode") == "agent"
    name = "agent" if agent else detail.get("prompt", answer.DEFAULT_PROMPT)
    return {
        "app_version": os.environ.get("APP_VERSION", "unknown"),
        "chat_deployment": answer.CHAT_MODEL, "chat_model_reported": detail.get("model_reported", ""),
        "judge_deployment": os.environ.get("JUDGE_DEPLOYMENT", answer.CHAT_MODEL),
        "prompt": name, "prompt_sha256": text_sha256(AGENT_PROMPT if agent else PROMPTS[name]),
        "judge_prompt": "category", "judge_prompt_sha256": text_sha256(support.CATEGORY_PROMPT),
        "support_check": os.environ.get("SUPPORT_CHECK", "on"),
        "rerank": answer.RERANK, "min_reranker_score": answer.MIN_RERANKER_SCORE if answer.RERANK else None,
        "candidates_k": 20, "sent_n": answer.TOP_N,
        "taxonomy_version": tax["version"], "taxonomy_sha256_16": tax.get("content_sha256_16", ""),
        "index": S.index, "embed_model": S.embed_model, "embed_dims": S.embed_dims,
    }


def build(caller, question: str, doc_filter: str | None, mode: str, result: dict, detail: dict) -> dict:
    """caller: api.auth.Caller. result: what the API returns. detail: collected while answering."""
    from .retrieve import access_filter
    clause = result.get("clause", {})
    record = {
        "schema_version": SCHEMA_VERSION, "trace_id": str(uuid.uuid4()),
        "created_at": datetime.now(timezone.utc).isoformat(), "mode": mode,
        "caller": {"subject": caller.subject, "client_app": caller.client_app,
                   "roles": list(caller.roles), "groups": list(caller.groups)},
        "request": {"question": question, "doc_filter": doc_filter},
        "access_filter": access_filter(list(caller.groups), doc_filter),
        "config": _config({**detail, "mode": mode}),
        "evidence": detail.get("evidence", []),
        "findings": detail.get("findings", []),
        "outcome": {"status": result.get("status"), "clause_status": clause.get("status"),
                    "determination": clause.get("determination"), "answer": clause.get("answer"),
                    "reason": clause.get("reason"), "citation_checks": clause.get("citation_checks") or {},
                    "support": clause.get("support") or {}, "category": (result.get("category") or {}).get("code")},
        "vendor": result.get("vendor"),        # the values used: the vendor system is read live and can change
        "tool_calls": result.get("trace", []),
    }
    record["record_sha256"] = record_hash(record)
    return record


# ---- storing -------------------------------------------------------------------------------------

def path_for(record: dict) -> str:
    y, m, d = record["created_at"][:10].split("-")
    return f"{y}/{m}/{d}/{record['trace_id']}.json"


def _write_file(record: dict, root: str) -> str:
    p = Path(root) / path_for(record)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "x", encoding="utf-8") as f:            # "x": never overwrite a record
        json.dump(record, f, ensure_ascii=False)
    return str(p)


def _write_blob(record: dict, attempts: int = 3) -> str:
    """Create-only write with the API's managed identity. Plain REST: no new package in the image."""
    import httpx
    from pipeline import http
    from pipeline.config import SETTINGS as S
    container = os.environ.get("TRACE_CONTAINER", "trace-records")
    url = f"https://{S.storage}.blob.core.windows.net/{container}/{path_for(record)}"
    body = json.dumps(record, ensure_ascii=False).encode("utf-8")
    last = ""
    for n in range(1, attempts + 1):
        try:
            r = httpx.put(url, content=body, timeout=10.0, headers={
                "Authorization": f"Bearer {http.token(STORAGE_SCOPE)}", "x-ms-version": "2023-11-03",
                "x-ms-blob-type": "BlockBlob", "Content-Type": "application/json", "If-None-Match": "*"})
        except httpx.HTTPError as exc:
            last = type(exc).__name__
        else:
            if r.status_code == 201:
                return url
            # The ID is random, so "already exists" on a retry means our earlier attempt did land
            if r.status_code in (409, 412) and n > 1:
                return url
            last = f"HTTP {r.status_code}"
            if r.status_code not in (408, 429, 500, 502, 503, 504):
                break
        if n < attempts:
            time.sleep(0.5 * n)
    raise TraceWriteError(f"trace store refused the record ({last})")


def enabled() -> bool:
    return os.environ.get("TRACE_SINK", "off") != "off"


def write(record: dict) -> str:
    """TRACE_SINK: blob (deployed API), file (local, TRACE_DIR), off (evaluation and tests)."""
    sink = os.environ.get("TRACE_SINK", "off")
    if sink == "off":
        return ""
    try:
        if sink == "blob":
            return _write_blob(record)
        if sink == "file":
            return _write_file(record, os.environ.get("TRACE_DIR", "traces"))
    except TraceWriteError:
        raise
    except Exception as exc:                # any failure to store is the same to the caller: withhold
        raise TraceWriteError(f"{type(exc).__name__}") from exc
    raise TraceWriteError(f"unknown TRACE_SINK {sink!r}")


# ---- checking (control C3) -----------------------------------------------------------------------

def verify(record: dict) -> list[str]:
    """Problems that stop this record from proving where its answer came from. Empty means it holds.
    Re-runs the citation check on the stored text instead of trusting the stored 'valid' flag."""
    from .citations import check_quote
    bad = []
    for k in ("schema_version", "trace_id", "created_at", "caller", "request", "config", "evidence",
              "findings", "outcome", "record_sha256"):
        if k not in record:
            return [f"missing field: {k}"]
    if record["record_sha256"] != record_hash(record):
        bad.append("record hash does not match its content")
    sent = {}
    for e in record["evidence"]:
        if e["sent"]:
            if text_sha256(e["text"]) != e["text_sha256"]:
                bad.append(f"{e['clause']}: stored text does not match its hash")
            if e["clause"] in sent:
                bad.append(f"{e['clause']}: label used twice")
            sent[e["clause"]] = e
    if not record["caller"].get("groups"):
        bad.append("no caller groups recorded")
    released = [f for f in record["findings"] if f["disposition"] == "released"]
    if record["outcome"]["clause_status"] == "ANSWERED" and not released:
        bad.append("answered, but no released finding is recorded")
    for f in record["findings"]:
        if f["disposition"] not in DISPOSITIONS:
            bad.append(f"{f['finding_id']}: unknown disposition {f['disposition']!r}")
    for f in released:
        good = 0
        for c in f["citations"]:
            if not c["valid"]:
                continue
            e = sent.get(c["clause"])
            if e is None:
                bad.append(f"{f['finding_id']}: cites {c['clause']}, which was never sent to the model")
                continue
            if c["chunk_id"] != e["chunk_id"] or c["text_sha256"] != e["text_sha256"]:
                bad.append(f"{f['finding_id']}: {c['clause']} points to a different chunk than the evidence")
                continue
            r = check_quote(c["quote"], e["text"])
            if not r.valid:
                bad.append(f"{f['finding_id']}: quote is not in {c['clause']} ({r.reason})")
            elif (r.start, r.end) != (c["start"], c["end"]):
                bad.append(f"{f['finding_id']}: offsets do not point to the quote in {c['clause']}")
            else:
                good += 1
        if not good:
            bad.append(f"{f['finding_id']}: released without a citation that checks out")
    return bad


def impact(records: list[dict], *, doc_id: str | None = None, text_hash: str | None = None) -> list[dict]:
    """Forward lineage: which released findings rested on this document, or on this exact text?"""
    out = []
    for r in records:
        for f in r["findings"]:
            if f["disposition"] != "released":
                continue
            for c in f["citations"]:
                if c["valid"] and ((doc_id and c["doc_id"] == doc_id) or (text_hash and c["text_sha256"] == text_hash)):
                    out.append({"trace_id": r["trace_id"], "created_at": r["created_at"], "finding_id": f["finding_id"],
                                "statement": f["statement"], "chunk_id": c["chunk_id"], "subject": r["caller"]["subject"]})
                    break
    return out
