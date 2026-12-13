"""HTTP API through the in-process ASGI client (no real port). Covers every call the web UI makes."""
import csv
import io

import pytest
from fastapi.testclient import TestClient

from invoiceflow import config
from invoiceflow.main import app


@pytest.fixture
def client(store):
    with TestClient(app) as c:  # runs the lifespan (db init)
        yield c


def upload(client, dataset, *names):
    r = client.post("/api/invoices", files=[("files", (n, (dataset / n).read_bytes(), "application/octet-stream"))
                                            for n in names])
    assert r.status_code == 202, r.text
    return r.json()


def by_file(client, filename) -> dict:
    return next(i for i in client.get("/api/invoices").json()["invoices"] if i["filename"] == filename)


def test_main_flow_upload_review_fix_approve_export(client, dataset):
    health = client.get("/health").json()
    assert health["mode"] == "offline" and health["model"] == "offline-rules-v1" and health["ocr_engine"] == "rapidocr"

    up = upload(client, dataset, "c001.pdf", "x001.pdf")
    assert up["mode"] == "offline" and [r["status"] for r in up["results"]] == ["queued", "queued"]

    listing = client.get("/api/invoices").json()
    assert listing["mode"] == "offline" and listing["counts"] == {"auto_approved": 1, "needs_review": 1}
    sample = by_file(client, "c001.pdf")
    assert (sample["status"], sample["vendor"], sample["number"], sample["date"], sample["total"]) == \
        ("auto_approved", "Acme Supplies Ltd", "INV-0042", "2026-03-14", "1339.20")

    detail = client.get(f"/api/invoices/{sample['id']}").json()
    assert detail["mode"] == "offline" and detail["extraction_mode"] == "offline"
    values = {f["field"]: f["final_value"] for f in detail["fields"]}
    assert {k: values[k] for k in ("vendor_name", "invoice_number", "invoice_date", "total", "tax_amount")} == {
        "vendor_name": "Acme Supplies Ltd", "invoice_number": "INV-0042", "invoice_date": "2026-03-14",
        "total": "1339.20", "tax_amount": "99.20"}
    v02 = next(r for r in detail["rules"] if r["rule_id"] == "V02")
    assert v02["severity"] == "pass" and "1240.00 + 99.20 = 1339.20" in v02["message"]
    img = client.get(detail["pages"][0]["image_url"])
    assert img.status_code == 200 and img.headers["content-type"] == "image/png" and img.content[:4] == b"\x89PNG"

    queue = client.get("/api/invoices", params={"status": "needs_review"}).json()["invoices"]
    assert [i["filename"] for i in queue] == ["x001.pdf"] and queue[0]["reasons"] == ["V02"]
    assert [i["filename"] for i in client.get("/api/invoices", params={"reason": "V02"}).json()["invoices"]] == ["x001.pdf"]
    bad = client.get(f"/api/invoices/{queue[0]['id']}").json()
    assert [r["rule_id"] for r in bad["reasons"]] == ["V02"]

    vals = {f["field"]: f["final_value"] for f in bad["fields"]}
    fixed_total = f"{float(vals['subtotal']) + float(vals['tax_amount']):.2f}"
    r = client.patch(f"/api/invoices/{bad['id']}/fields", json={"fields": {"total": fixed_total}, "actor": "alice"})
    assert r.status_code == 200
    assert {x["severity"] for x in r.json()["rules"] if x["rule_id"] == "V02"} == {"pass"}
    assert r.json()["route_if_decided_now"] == "auto_approved"
    assert client.post(f"/api/invoices/{bad['id']}/approve", json={"actor": "alice"}).json() == {"status": "approved"}

    audit = client.get(f"/api/invoices/{bad['id']}").json()["audit"]
    assert [(a["actor"], a["action"]) for a in audit] == [("system", "received"), ("system", "routed"),
                                                          ("alice", "edit"), ("alice", "approve")]
    edit = audit[2]
    assert edit["field"] == "total" and edit["new_value"] == fixed_total and edit["old_value"] != fixed_total
    assert edit["note"] == f"AI value: {edit['old_value']}"

    rows = list(csv.DictReader(io.StringIO(client.get("/api/export.csv").text)))
    assert [(r["invoice_number"], r["status"]) for r in rows] == [("INV-0042", "auto_approved"),
                                                                  (vals["invoice_number"], "approved")]
    assert rows[1]["total"] == fixed_total and rows[1]["reviewed_by"] == "alice"
    assert len(client.get("/api/export.json").json()["invoices"]) == 2

    m = client.get("/api/metrics").json()
    assert m["touchless_rate"] == 0.5 and m["top_reasons"] == [{"rule_id": "V02", "count": 1}]
    assert m["counts"] == {"auto_approved": 1, "approved": 1} and m["mode"] == "offline"


def test_review_guards(client, dataset):
    upload(client, dataset, "x001.pdf", "c001.pdf")
    inv, ok = by_file(client, "x001.pdf")["id"], by_file(client, "c001.pdf")["id"]
    r = client.post(f"/api/invoices/{inv}/approve", json={"actor": "alice"})
    assert r.status_code == 409 and r.json()["detail"]["failed_rules"][0]["rule_id"] == "V02"
    assert client.post(f"/api/invoices/{inv}/reject", json={"actor": "alice"}).status_code == 422
    assert client.post(f"/api/invoices/{inv}/reject", json={"actor": "alice", "reason": "wrong total"}).json() == \
        {"status": "rejected"}
    assert client.post(f"/api/invoices/{inv}/reopen", json={"actor": "bob", "reason": "supplier resent"}).json() == \
        {"status": "needs_review"}
    assert client.patch(f"/api/invoices/{ok}/fields", json={"fields": {"total": "1.00"}}).status_code == 409
    assert client.patch(f"/api/invoices/{inv}/fields", json={"fields": {"nope": "1"}}).status_code == 422
    assert client.post(f"/api/invoices/{ok}/retry", json={}).status_code == 409
    assert client.get("/api/invoices/9999").status_code == 404
    assert client.post("/api/invoices/9999/approve", json={}).status_code == 404


def test_upload_reports_duplicates_and_bad_files(client, dataset):
    upload(client, dataset, "c001.pdf")
    r = client.post("/api/invoices", files=[("files", ("again.pdf", (dataset / "c001.pdf").read_bytes())),
                                            ("files", ("notes.txt", b"hello"))]).json()
    assert r["results"][0]["duplicate_file"] is True
    assert "unsupported file type" in r["results"][1]["error"]


def test_built_ui_is_served(client):
    if not (config.ROOT / "web" / "dist" / "index.html").exists():
        pytest.skip("web UI not built (cd web && npm run build)")
    r = client.get("/")
    assert r.status_code == 200 and 'id="root"' in r.text
