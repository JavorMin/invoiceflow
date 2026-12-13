"""FastAPI app: the API plus the built React UI (web/dist), one process, one port (8103)."""
import csv
import io
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from invoiceflow import config, db, extract, offline, pipeline, rules

EXPORT_COLUMNS = ["invoice_id", "status", "filename", "vendor_name", "vendor_tax_id", "invoice_number", "invoice_date",
                  "due_date", "currency", "subtotal", "tax_amount", "total", "po_number", "customer_name",
                  "reviewed_by", "reviewed_at", "extraction_mode"]
FIELD_GROUPS = {"header": ["vendor_name", "vendor_tax_id", "vendor_address", "customer_name", "customer_tax_id",
                           "invoice_number", "po_number", "invoice_date", "due_date"],
                "amounts": ["currency", "subtotal", "tax_amount", "total"]}


@asynccontextmanager
async def lifespan(_app):
    db.init()
    with db.db() as con:  # work interrupted by a restart is surfaced, not silently lost
        for row in con.execute("SELECT id FROM invoices WHERE status IN ('queued','extracting')").fetchall():
            con.execute("UPDATE invoices SET status='failed', error='interrupted by a server restart; retry' "
                        "WHERE id=?", (row["id"],))
            pipeline.audit(con, row["id"], "system", "failed", note="interrupted by a server restart")
    yield


app = FastAPI(title="invoiceflow", lifespan=lifespan)


def mode_info() -> dict:
    mode = config.extraction_mode()
    return {"mode": mode, "model": config.CLAUDE_MODEL if mode == "claude" else offline.MODEL}


class Edit(BaseModel):
    fields: dict[str, str | None]
    actor: str = Field("reviewer", min_length=1, max_length=64)


class Decision(BaseModel):
    actor: str = Field("reviewer", min_length=1, max_length=64)
    reason: str | None = Field(None, max_length=500)
    override_reason: str | None = Field(None, max_length=500)


def _guard(fn, *args):
    try:
        return fn(*args)
    except KeyError:
        raise HTTPException(404, "invoice not found")
    except pipeline.Conflict as e:
        raise HTTPException(409, {"message": str(e), "failed_rules": e.detail})
    except ValueError as e:
        raise HTTPException(422, str(e))


def _process_all(ids: list[int]):
    with ThreadPoolExecutor(max_workers=config.WORKER_CONCURRENCY) as pool:
        list(pool.map(pipeline.process, ids))


@app.get("/health")
def health():
    return {"status": "ok", **mode_info(), "ocr_engine": config.OCR_ENGINE}


@app.post("/api/invoices", status_code=202)
async def upload(background: BackgroundTasks, files: list[UploadFile] = File(...)):
    results = []
    for f in files:
        data = await f.read(config.MAX_UPLOAD_BYTES + 1)
        results.append(pipeline.ingest(f.filename or "upload", data))
    queued = [r["invoice_id"] for r in results if r.get("status") == "queued"]
    if queued:
        background.add_task(_process_all, queued)
    return {**mode_info(), "results": results}


def _latest_rules(con, invoice_id: int) -> list[dict]:
    return [dict(r) for r in con.execute(
        "SELECT rule_id, field, severity, message, blocking FROM rule_results WHERE invoice_id=? AND run_no="
        "(SELECT MAX(run_no) FROM rule_results WHERE invoice_id=?) ORDER BY rowid", (invoice_id, invoice_id))]


@app.get("/api/invoices")
def list_invoices(status: str | None = None, reason: str | None = None):
    with db.db() as con:
        rows = con.execute(
            "SELECT i.id, i.status, i.doc_type, i.extraction_mode, i.currency, i.total_minor, i.error, d.filename, "
            "d.received_at, (SELECT final_value FROM field_values f WHERE f.invoice_id=i.id AND f.field='vendor_name') "
            "vendor, (SELECT final_value FROM field_values f WHERE f.invoice_id=i.id AND f.field='invoice_number') "
            "number, (SELECT final_value FROM field_values f WHERE f.invoice_id=i.id AND f.field='invoice_date') "
            "date, (SELECT final_value FROM field_values f WHERE f.invoice_id=i.id AND f.field='total') total "
            "FROM invoices i JOIN documents d ON d.id=i.document_id ORDER BY i.id").fetchall()
        blocking: dict[int, list[str]] = {}
        for r in con.execute("SELECT r.invoice_id, r.rule_id FROM rule_results r JOIN (SELECT invoice_id, MAX(run_no) m "
                             "FROM rule_results GROUP BY invoice_id) x ON x.invoice_id=r.invoice_id AND r.run_no=x.m "
                             "WHERE r.blocking=1 ORDER BY r.rowid"):
            blocking.setdefault(r["invoice_id"], [])
            if r["rule_id"] not in blocking[r["invoice_id"]]:
                blocking[r["invoice_id"]].append(r["rule_id"])
    items = [{**dict(r), "reasons": blocking.get(r["id"], [])} for r in rows]
    counts = Counter(i["status"] for i in items)
    if status:
        items = [i for i in items if i["status"] == status]
    if reason:
        items = [i for i in items if reason in i["reasons"]]
    return {**mode_info(), "counts": counts, "invoices": items}


@app.get("/api/invoices/{invoice_id}")
def get_invoice(invoice_id: int):
    with db.db() as con:
        inv = con.execute("SELECT i.*, d.filename, d.received_at, d.mime, d.n_pages FROM invoices i "
                          "JOIN documents d ON d.id=i.document_id WHERE i.id=?", (invoice_id,)).fetchone()
        if not inv:
            raise HTTPException(404, "invoice not found")
        pages = [{"page_no": p["page_no"], "width": p["width"], "height": p["height"],
                  "source": "ocr" if p["ocr_engine"] else "text_layer", "ocr_engine": p["ocr_engine"],
                  "ocr_mean_conf": p["ocr_mean_conf"], "rotation": p["rotation"],
                  "image_url": f"/api/invoices/{invoice_id}/pages/{p['page_no']}/image"}
                 for p in con.execute("SELECT * FROM pages WHERE document_id=? ORDER BY page_no", (inv["document_id"],))]
        fv = {r["field"]: r for r in con.execute("SELECT * FROM field_values WHERE invoice_id=?", (invoice_id,))}
        fields = [{"field": f, "group": g, "ai_value": fv[f]["ai_value"], "final_value": fv[f]["final_value"],
                   "evidence": fv[f]["evidence"], "page": fv[f]["page"], "boxes": json.loads(fv[f]["boxes_json"] or "[]"),
                   "ground_note": fv[f]["ground_note"], "confidence": fv[f]["confidence"],
                   "grounded": None if fv[f]["grounded"] is None else bool(fv[f]["grounded"]), "edited": bool(fv[f]["edited"])}
                  for g, names in FIELD_GROUPS.items() for f in names if f in fv]
        data = json.loads(inv["extracted_json"]) if inv["extracted_json"] else {}
        rules_now = _latest_rules(con, invoice_id)
        audit = [dict(a) for a in con.execute("SELECT actor, action, field, old_value, new_value, note, at FROM audit_log "
                                              "WHERE invoice_id=? ORDER BY id", (invoice_id,))]
    keep = ("id", "status", "doc_type", "extraction_mode", "model", "prompt_version", "input_tokens", "output_tokens",
            "cost_usd", "seconds", "error", "extraction_problem", "filename", "received_at", "reviewed_by",
            "reviewed_at", "mime", "n_pages")
    return {**{k: inv[k] for k in keep}, "mode": inv["extraction_mode"] or config.extraction_mode(),
            "pages": pages, "fields": fields, "tax_breakdown": data.get("tax_breakdown", []),
            "line_items": data.get("line_items", []), "issues": data.get("issues", []), "rules": rules_now,
            "reasons": [r for r in rules_now if r["blocking"]], "audit": audit}


@app.get("/api/invoices/{invoice_id}/pages/{page_no}/image")
def page_image(invoice_id: int, page_no: int):
    with db.db() as con:
        row = con.execute("SELECT p.image_path FROM pages p JOIN invoices i ON i.document_id=p.document_id "
                          "WHERE i.id=? AND p.page_no=?", (invoice_id, page_no)).fetchone()
    if not row or not Path(row["image_path"]).exists():
        raise HTTPException(404, "page not found")
    return FileResponse(row["image_path"], media_type="image/png")


def _rules_response(invoice_id: int, results: list[dict]) -> dict:
    return {"invoice_id": invoice_id, "rules": results, "reasons": rules.reasons(results),
            "route_if_decided_now": rules.route(results)}


@app.patch("/api/invoices/{invoice_id}/fields")
def edit(invoice_id: int, body: Edit):
    return _rules_response(invoice_id, _guard(pipeline.edit_fields, invoice_id, body.fields, body.actor.strip()))


@app.post("/api/invoices/{invoice_id}/approve")
def approve(invoice_id: int, body: Decision):
    return {"status": _guard(pipeline.approve, invoice_id, body.actor.strip(), body.override_reason)}


@app.post("/api/invoices/{invoice_id}/reject")
def reject(invoice_id: int, body: Decision):
    if not (body.reason or "").strip():
        raise HTTPException(422, "a reason is required to reject")
    return {"status": _guard(pipeline.reject, invoice_id, body.actor.strip(), body.reason.strip())}


@app.post("/api/invoices/{invoice_id}/reopen")
def reopen(invoice_id: int, body: Decision):
    return {"status": _guard(pipeline.reopen, invoice_id, body.actor.strip(), body.reason or "")}


@app.post("/api/invoices/{invoice_id}/retry")
def retry(invoice_id: int, body: Decision):
    return {"status": _guard(pipeline.retry, invoice_id, body.actor.strip())}


def _approved_rows(target: str) -> list[dict]:
    with db.db() as con:
        rows = con.execute("SELECT i.id, i.status, i.final_json, i.reviewed_by, i.reviewed_at, i.extraction_mode, "
                           "d.filename FROM invoices i JOIN documents d ON d.id=i.document_id "
                           "WHERE i.status IN ('auto_approved','approved') ORDER BY i.id").fetchall()
        out = []
        for r in rows:
            vals = json.loads(r["final_json"] or "{}")
            out.append({"invoice_id": r["id"], "status": r["status"], "filename": r["filename"],
                        **{c: vals.get(c) for c in EXPORT_COLUMNS if c in extract.FIELDS},
                        "reviewed_by": r["reviewed_by"], "reviewed_at": r["reviewed_at"],
                        "extraction_mode": r["extraction_mode"]})
            con.execute("INSERT INTO exports(invoice_id, target, status) VALUES (?,?, 'ok')", (r["id"], target))
    return out


@app.get("/api/export.csv")
def export_csv():
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=EXPORT_COLUMNS)
    w.writeheader()
    w.writerows(_approved_rows("csv"))
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": 'attachment; filename="invoices_approved.csv"'})


@app.get("/api/export.json")
def export_json():
    return JSONResponse({**mode_info(), "invoices": _approved_rows("json")},
                        headers={"Content-Disposition": 'attachment; filename="invoices_approved.json"'})


@app.get("/api/metrics")
def metrics():
    with db.db() as con:
        counts = Counter(r["status"] for r in con.execute("SELECT status FROM invoices"))
        first_route = {r["invoice_id"]: r["new_value"] for r in con.execute(
            "SELECT invoice_id, new_value FROM audit_log WHERE id IN (SELECT MIN(id) FROM audit_log "
            "WHERE action='routed' GROUP BY invoice_id)")}
        top = Counter(r["rule_id"] for r in con.execute(
            "SELECT DISTINCT invoice_id, rule_id FROM rule_results WHERE run_no=1 AND blocking=1"))
        per_day = [dict(r) for r in con.execute(
            "SELECT date(d.received_at) day, COUNT(*) count FROM invoices i JOIN documents d ON d.id=i.document_id "
            "GROUP BY day ORDER BY day")]
        ops = con.execute("SELECT AVG(cost_usd) c, SUM(cost_usd) s, AVG(seconds) t FROM invoices "
                          "WHERE status NOT IN ('queued','extracting','failed')").fetchone()
    latest = config.ROOT / "eval_results" / "latest.json"
    last_eval = None
    if latest.exists():
        ev = json.loads(latest.read_text(encoding="utf-8"))
        last_eval = {k: ev[k] for k in ("run_at", "extraction_mode", "model", "cases_evaluated", "counts")}
        last_eval["metrics"] = {k: v for k, v in ev["metrics"].items()}
    routed = len(first_route)
    return {**mode_info(), "counts": counts, "processed": routed,
            "touchless_rate": round(sum(v == "auto_approved" for v in first_route.values()) / routed, 4) if routed else None,
            "top_reasons": [{"rule_id": k, "count": v} for k, v in top.most_common()],
            "per_day": per_day, "avg_cost_usd": ops["c"], "total_cost_usd": ops["s"], "avg_seconds": ops["t"],
            "last_eval": last_eval}


WEB = config.ROOT / "web" / "dist"
if WEB.exists():
    app.mount("/", StaticFiles(directory=WEB, html=True), name="web")
