"""Intake -> pages/OCR -> extraction -> grounding -> rules -> routing, plus the review actions.

Used by the API (main.py), the CLI (`ingest`) and the eval, so all three run the same code.
"""
import hashlib
import json
import logging
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from invoiceflow import config, db, extract, ground, rules
from invoiceflow import pages as pages_mod

log = logging.getLogger("invoiceflow")
EXT = {"application/pdf": "pdf", "image/png": "png", "image/jpeg": "jpg"}
_slots = threading.BoundedSemaphore(config.WORKER_CONCURRENCY)  # worker concurrency limit
_decide = threading.Lock()  # duplicate check + key assignment must be atomic


class Conflict(Exception):
    """Action not allowed in the invoice's current state (HTTP 409)."""

    def __init__(self, message: str, detail=None):
        super().__init__(message)
        self.detail = detail


def audit(con, invoice_id, actor, action, field=None, old=None, new=None, note=None):
    con.execute("INSERT INTO audit_log(invoice_id, actor, action, field, old_value, new_value, note) "
                "VALUES (?,?,?,?,?,?,?)", (invoice_id, actor, action, field, old, new, note))


# ---------------------------------------------------------------- intake
def ingest(filename: str, data: bytes, source: str = "upload") -> dict:
    mime = pages_mod.sniff_mime(data)
    if not mime:
        return {"filename": filename, "error": "unsupported file type: PDF, PNG or JPEG only"}
    if len(data) > config.MAX_UPLOAD_BYTES:
        return {"filename": filename, "error": f"file larger than {config.MAX_UPLOAD_BYTES // 2**20} MB"}
    sha = hashlib.sha256(data).hexdigest()
    if dup := _by_sha(sha):
        return {"filename": filename, **dup}
    try:
        n_pages = pages_mod.count_pages(data, mime)
    except Exception as e:  # corrupt PDF or image
        return {"filename": filename, "error": f"file could not be opened: {type(e).__name__}"}
    if n_pages > config.MAX_PAGES:
        return {"filename": filename, "error": f"{n_pages} pages; the limit is {config.MAX_PAGES}"}
    path = config.DATA_DIR / "files" / f"{sha}.{EXT[mime]}"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    try:
        with db.db() as con:
            doc_id = con.execute("INSERT INTO documents(filename, sha256, mime, n_pages, source, path) "
                                 "VALUES (?,?,?,?,?,?)", (filename, sha, mime, n_pages, source, str(path))).lastrowid
            inv_id = con.execute("INSERT INTO invoices(document_id, status) VALUES (?, 'queued')",
                                 (doc_id,)).lastrowid
            audit(con, inv_id, "system", "received", note=f"{filename} ({source}, {n_pages} page(s))")
    except sqlite3.IntegrityError:  # the same bytes arrived concurrently
        return {"filename": filename, **_by_sha(sha)}
    return {"filename": filename, "invoice_id": inv_id, "status": "queued"}


def _by_sha(sha):
    with db.db() as con:
        row = con.execute("SELECT i.id, i.status FROM documents d JOIN invoices i ON i.document_id = d.id "
                          "WHERE d.sha256 = ?", (sha,)).fetchone()
    return row and {"invoice_id": row["id"], "status": row["status"], "duplicate_file": True,
                    "message": "identical file already processed"}


# ---------------------------------------------------------------- processing
def process(invoice_id: int) -> str:
    with _slots:
        try:
            return _process(invoice_id)
        except Exception as e:  # never leave an invoice stuck in 'extracting'
            log.exception("processing invoice %s failed", invoice_id)
            with db.db() as con:
                con.execute("UPDATE invoices SET status='failed', error=? WHERE id=?",
                            (f"{type(e).__name__}: {e}", invoice_id))
                audit(con, invoice_id, "system", "failed", note=f"{type(e).__name__}: {e}")
            return "failed"


def _process(invoice_id: int) -> str:
    t0 = time.perf_counter()
    with db.db() as con:
        doc = con.execute("SELECT d.* FROM invoices i JOIN documents d ON d.id = i.document_id WHERE i.id = ?",
                          (invoice_id,)).fetchone()
        con.execute("UPDATE invoices SET status='extracting', error=NULL WHERE id=?", (invoice_id,))
    path = Path(doc["path"])
    pgs = pages_mod.load_document(path, doc["mime"], config.DATA_DIR / "pages" / str(doc["id"]))
    with db.db() as con:
        con.execute("DELETE FROM pages WHERE document_id=?", (doc["id"],))
        for p in pgs:
            con.execute("INSERT INTO pages(document_id, page_no, image_path, width, height, text, words_json, "
                        "ocr_engine, ocr_mean_conf, rotation) VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (doc["id"], p.page_no, p.image_path, p.width, p.height, p.text, json.dumps(p.words),
                         p.ocr_engine, p.mean_conf if p.source == "ocr" else None, p.rotation))
    res = extract.extract(path, doc["mime"], pgs)
    meta = (res.mode, res.model, res.prompt_version, res.input_tokens, res.output_tokens, res.cost_usd)
    if res.error:
        with db.db() as con:
            con.execute("UPDATE invoices SET status='failed', error=?, extraction_mode=?, model=?, prompt_version=?, "
                        "input_tokens=?, output_tokens=?, cost_usd=?, seconds=? WHERE id=?",
                        (res.error, *meta, round(time.perf_counter() - t0, 3), invoice_id))
            audit(con, invoice_id, "system", "failed", note=res.error)
        return "failed"
    data = res.data or extract.empty_extraction()
    fields = {f: getattr(data, f).model_dump() for f in extract.FIELDS}
    g = ground.ground(fields, pgs)
    for f, x in fields.items():
        x.update(grounded=g[f]["grounded"], ground_why=g[f]["why"], boxes=g[f]["boxes"], edited=False)
    with _decide, db.db() as con:
        for f, x in fields.items():
            con.execute("INSERT OR REPLACE INTO field_values(invoice_id, field, ai_value, final_value, evidence, page, "
                        "boxes_json, ground_note, confidence, grounded, edited) VALUES (?,?,?,?,?,?,?,?,?,?,0)",
                        (invoice_id, f, x["value"], x["value"], x["evidence"], x["page"], json.dumps(x["boxes"]),
                         x["ground_why"], x["confidence"], None if x["grounded"] is None else int(x["grounded"])))
        seq = con.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM invoices").fetchone()[0]
        con.execute("UPDATE invoices SET doc_type=?, extracted_json=?, extraction_problem=?, extraction_mode=?, "
                    "model=?, prompt_version=?, input_tokens=?, output_tokens=?, cost_usd=?, seq=?, "
                    "processed_at=datetime('now') WHERE id=?",
                    (data.document_type, data.model_dump_json(), res.problem, *meta, seq, invoice_id))
        results = _validate(con, invoice_id)
        status = rules.route(results)
        _set_status(con, invoice_id, status, seconds=round(time.perf_counter() - t0, 3))
        blocking = rules.reasons(results)
        audit(con, invoice_id, "system", "routed", new=status,
              note="; ".join(f"{r['rule_id']}: {r['message']}" for r in blocking) or "all rules passed")
    return status


def load_record(con, invoice_id: int) -> dict:
    inv = con.execute("SELECT * FROM invoices WHERE id=?", (invoice_id,)).fetchone()
    data = json.loads(inv["extracted_json"]) if inv["extracted_json"] else {}
    fields = {r["field"]: {"value": r["final_value"], "evidence": r["evidence"], "page": r["page"],
                           "confidence": r["confidence"], "ground_why": r["ground_note"],
                           "grounded": None if r["grounded"] is None else bool(r["grounded"]),
                           "edited": bool(r["edited"])}
              for r in con.execute("SELECT * FROM field_values WHERE invoice_id=?", (invoice_id,))}
    return {"document_type": inv["doc_type"], "fields": fields, "tax_breakdown": data.get("tax_breakdown", []),
            "line_items": data.get("line_items", []), "issues": data.get("issues", []),
            "extraction_problem": inv["extraction_problem"], "seq": inv["seq"], "document_id": inv["document_id"]}


def _keys(rec: dict, vendors: list[dict]) -> tuple[str | None, str | None]:
    vendor = (rec["fields"].get("vendor_name") or {}).get("value")
    number = (rec["fields"].get("invoice_number") or {}).get("value")
    match = rules.vendor_match(vendor, vendors)
    if match["severity"] == "pass":  # use the canonical master name, so OCR variants still collide
        vendor = match["message"].removeprefix("known vendor: ")
    return (ground.norm(vendor) or None) if vendor else None, (ground.norm(number) or None) if number else None


def db_vendors(con) -> list[dict]:
    return [{"name": r["name"], "aliases": json.loads(r["aliases_json"] or "[]")}
            for r in con.execute("SELECT name, aliases_json FROM vendors")]


def _validate(con, invoice_id: int) -> list[dict]:
    """Run every rule on the current values, store the results as a new run, return them."""
    rec = load_record(con, invoice_id)
    vendors = db_vendors(con)
    vkey, nkey = _keys(rec, vendors)
    con.execute("UPDATE invoices SET vendor_key=?, number_key=? WHERE id=?", (vkey, nkey, invoice_id))
    dup = vkey and nkey and con.execute(
        "SELECT id FROM invoices WHERE vendor_key=? AND number_key=? AND id<>? AND seq < ? "
        "AND status NOT IN ('rejected','failed') ORDER BY seq LIMIT 1", (vkey, nkey, invoice_id, rec["seq"])).fetchone()
    prows = con.execute("SELECT * FROM pages WHERE document_id=? ORDER BY page_no", (rec["document_id"],)).fetchall()
    ctx = {"page_text": "\n".join(p["text"] or "" for p in prows),
           "ocr_pages": [{"page": p["page_no"], "mean_conf": p["ocr_mean_conf"], "words": len(json.loads(p["words_json"]))}
                         for p in prows if p["ocr_engine"]],
           "duplicate_of": dup["id"] if dup else None, "vendors": vendors, "today": config.today(),
           "extraction_problem": rec["extraction_problem"]}
    results = rules.run(rec, ctx)
    run_no = con.execute("SELECT COALESCE(MAX(run_no), 0) + 1 FROM rule_results WHERE invoice_id=?",
                         (invoice_id,)).fetchone()[0]
    con.executemany("INSERT INTO rule_results(invoice_id, run_no, rule_id, field, severity, message, blocking) "
                    "VALUES (?,?,?,?,?,?,?)", [(invoice_id, run_no, r["rule_id"], r["field"], r["severity"],
                                                r["message"], int(r["blocking"])) for r in results])
    return results


def _final_values(con, invoice_id) -> dict:
    return {r["field"]: r["final_value"] for r in
            con.execute("SELECT field, final_value FROM field_values WHERE invoice_id=? ORDER BY field", (invoice_id,))}


def _set_status(con, invoice_id, status, seconds=None, actor=None):
    vals = _final_values(con, invoice_id)
    total = rules.dec(vals.get("total"))
    final = json.dumps(vals) if status in ("auto_approved", "approved") else None
    con.execute("UPDATE invoices SET status=?, final_json=?, total_minor=?, currency=?, "
                "seconds=COALESCE(?, seconds), reviewed_by=COALESCE(?, reviewed_by), "
                "reviewed_at=CASE WHEN ? IS NULL THEN reviewed_at ELSE datetime('now') END WHERE id=?",
                (status, final, int(total * 100) if total is not None else None, (vals.get("currency") or None),
                 seconds, actor, actor, invoice_id))


def _status(con, invoice_id) -> str:
    row = con.execute("SELECT status FROM invoices WHERE id=?", (invoice_id,)).fetchone()
    if not row:
        raise KeyError(invoice_id)
    return row["status"]


# ---------------------------------------------------------------- review actions
def edit_fields(invoice_id: int, changes: dict, actor: str) -> list[dict]:
    """Reviewer edits -> audit rows -> rules re-run immediately. Returns the new rule results."""
    with _decide, db.db() as con:
        if (st := _status(con, invoice_id)) != "needs_review":
            raise Conflict(f"invoice is {st}; reopen it before editing")
        for field, new in changes.items():
            if field not in extract.FIELDS:
                raise ValueError(f"unknown field {field}")
            new = None if new is None or str(new).strip() == "" else str(new).strip()
            row = con.execute("SELECT ai_value, final_value FROM field_values WHERE invoice_id=? AND field=?",
                              (invoice_id, field)).fetchone()
            if row["final_value"] == new:
                continue
            con.execute("UPDATE field_values SET final_value=?, edited=1 WHERE invoice_id=? AND field=?",
                        (new, invoice_id, field))
            audit(con, invoice_id, actor, "edit", field, row["final_value"], new, note=f"AI value: {row['ai_value']}")
        return _validate(con, invoice_id)


def approve(invoice_id: int, actor: str, override_reason: str | None = None) -> str:
    with _decide, db.db() as con:
        if (st := _status(con, invoice_id)) != "needs_review":
            raise Conflict(f"invoice is {st}; only invoices in review can be approved")
        results = _validate(con, invoice_id)
        fails = [r for r in results if r["severity"] in ("fail", "reject")]
        if fails and not (override_reason or "").strip():
            raise Conflict("failed rules remain; fix them or approve with an override reason",
                           [{k: r[k] for k in ("rule_id", "field", "message")} for r in fails])
        _set_status(con, invoice_id, "approved", actor=actor)
        note = (f"override: {override_reason.strip()} (open fails: {', '.join(r['rule_id'] for r in fails)})"
                if fails else None)
        audit(con, invoice_id, actor, "approve", old=st, new="approved", note=note)
    return "approved"


def reject(invoice_id: int, actor: str, reason: str) -> str:
    with db.db() as con:
        if (st := _status(con, invoice_id)) != "needs_review":
            raise Conflict(f"invoice is {st}; only invoices in review can be rejected")
        _set_status(con, invoice_id, "rejected", actor=actor)
        audit(con, invoice_id, actor, "reject", old=st, new="rejected", note=reason)
    return "rejected"


def reopen(invoice_id: int, actor: str, reason: str) -> str:
    with db.db() as con:
        if (st := _status(con, invoice_id)) not in ("auto_approved", "approved", "rejected"):
            raise Conflict(f"invoice is {st}; only decided invoices can be reopened")
        _set_status(con, invoice_id, "needs_review", actor=actor)
        audit(con, invoice_id, actor, "reopen", old=st, new="needs_review", note=reason)
    return "needs_review"


def retry(invoice_id: int, actor: str) -> str:
    with db.db() as con:
        if (st := _status(con, invoice_id)) != "failed":
            raise Conflict(f"invoice is {st}; only failed invoices can be retried")
        con.execute("UPDATE invoices SET status='queued' WHERE id=?", (invoice_id,))
        audit(con, invoice_id, actor, "retry", old=st, new="queued")
    return process(invoice_id)


# ---------------------------------------------------------------- batch
def ingest_folder(folder: Path, concurrency: int | None = None, source="folder") -> list[dict]:
    """Ingest every PDF/PNG/JPEG in a folder (sorted by name) and process them with a worker pool."""
    files = sorted(p for p in folder.iterdir() if p.suffix.lower() in (".pdf", ".png", ".jpg", ".jpeg"))
    results = [ingest(p.name, p.read_bytes(), source) for p in files]
    todo = [r for r in results if r.get("status") == "queued"]
    with ThreadPoolExecutor(max_workers=concurrency or config.WORKER_CONCURRENCY) as pool:
        for r, status in zip(todo, pool.map(lambda r: process(r["invoice_id"]), todo)):
            r["status"] = status
    return results


def summary_line(results: list[dict], seconds: float) -> str:
    ids = [r["invoice_id"] for r in results if r.get("invoice_id") and not r.get("duplicate_file")]
    dupes = sum(1 for r in results if r.get("duplicate_file"))
    with db.db() as con:
        rows = con.execute(f"SELECT status, cost_usd FROM invoices WHERE id IN ({','.join('?' * len(ids))})",
                           ids).fetchall() if ids else []
    count = lambda *s: sum(1 for r in rows if r["status"] in s)  # noqa: E731
    cost = sum(r["cost_usd"] or 0 for r in rows)
    errors = sum(1 for r in results if r.get("error"))
    return (f"{len(results)} files: approved {count('auto_approved', 'approved')} / review {count('needs_review')} / "
            f"rejected {count('rejected')} / failed {count('failed')}"
            f"{f' / not accepted {errors}' if errors else ''}{f' / already processed {dupes}' if dupes else ''} | total cost ${cost:.4f} | total time {seconds:.1f}s "
            f"({seconds / max(len(results), 1):.2f}s per file)")

