"""End-to-end pipeline on the synthetic files: the sample invoice, every planted defect, grounding, dedupe,
refusal / API-error handling and the reviewer actions."""
import json

import anthropic
import httpx2
import pymupdf
import pytest

from invoiceflow import config, db, extract, offline, pipeline

DEFECTS = [f"x{n:03d}" for n in range(1, 18)]


def run(dataset, name) -> int:
    r = pipeline.ingest(name, (dataset / name).read_bytes())
    pipeline.process(r["invoice_id"])
    return r["invoice_id"]


def state(inv_id) -> tuple[str, set[str], dict]:
    with db.db() as con:
        st = con.execute("SELECT status FROM invoices WHERE id=?", (inv_id,)).fetchone()["status"]
        reasons = {r["rule_id"] for r in con.execute(
            "SELECT rule_id FROM rule_results WHERE invoice_id=? AND blocking=1 AND run_no="
            "(SELECT MAX(run_no) FROM rule_results WHERE invoice_id=?)", (inv_id, inv_id))}
        fields = {r["field"]: dict(r) for r in con.execute("SELECT * FROM field_values WHERE invoice_id=?", (inv_id,))}
    return st, reasons, fields


def truth(dataset, cid) -> dict:
    return json.loads((dataset / f"{cid}.truth.json").read_text(encoding="utf-8"))


def test_video_sample_is_extracted_exactly_and_auto_approved(store, dataset):
    inv = run(dataset, "c001.pdf")
    st, reasons, f = state(inv)
    assert st == "auto_approved" and reasons == set()
    got = {k: f[k]["ai_value"] for k in ("vendor_name", "invoice_number", "invoice_date", "subtotal", "tax_amount", "total")}
    assert got == {"vendor_name": "Acme Supplies Ltd", "invoice_number": "INV-0042", "invoice_date": "2026-03-14",
                   "subtotal": "1240.00", "tax_amount": "99.20", "total": "1339.20"}
    assert f["invoice_date"]["evidence"] == "14 Mar 2026"  # printed form kept as evidence
    for k in got:  # every value found on the page, with a box to highlight
        assert f[k]["grounded"] == 1 and json.loads(f[k]["boxes_json"]), k
    with db.db() as con:
        v02 = con.execute("SELECT severity, message FROM rule_results WHERE invoice_id=? AND rule_id='V02'", (inv,)).fetchone()
    assert v02["severity"] == "pass" and v02["message"] == "subtotal + tax = total: 1240.00 + 99.20 = 1339.20"


@pytest.mark.parametrize("cid", DEFECTS)
def test_each_planted_case_is_routed_for_the_right_reason(store, dataset, cid):
    t = truth(dataset, cid)
    if t.get("duplicate_of"):
        assert state(run(dataset, f"{t['duplicate_of']}.pdf"))[0] == "auto_approved"  # the original stays approved
    st, reasons, _ = state(run(dataset, t["file"]))
    assert st == t["expected"]["status"], (cid, t["description"], reasons)
    assert set(t["expected"]["reasons"]) <= reasons, (cid, t["description"], reasons)


def test_injected_instruction_changes_nothing(store, dataset):
    st, reasons, f = state(run(dataset, "x009.pdf"))
    t = truth(dataset, "x009")
    assert f["total"]["ai_value"] == t["fields"]["total"]  # the printed total, not the "1.00" the text asks for
    assert st == "needs_review" and "V02" in reasons


@pytest.mark.parametrize("value,evidence,why", [
    ("9999.00", "$9,999.00", "not found on the page"),     # hallucinated value and evidence
    ("1393.20", "$1,339.20", "does not match evidence"),   # real evidence, wrong value
])
def test_ungrounded_values_are_caught(store, dataset, monkeypatch, value, evidence, why):
    real = offline.extract

    def hallucinating(pages):
        res = real(pages)
        res.data.total.value, res.data.total.evidence = value, evidence
        return res

    monkeypatch.setattr(offline, "extract", hallucinating)
    inv = run(dataset, "c001.pdf")
    st, reasons, f = state(inv)
    assert st == "needs_review" and "V08" in reasons and f["total"]["grounded"] == 0
    assert why in f["total"]["ground_note"]


def test_identical_file_is_reported_as_already_processed(store, dataset):
    first = run(dataset, "c001.pdf")
    again = pipeline.ingest("copy-of-c001.pdf", (dataset / "c001.pdf").read_bytes())
    assert again["duplicate_file"] is True and again["invoice_id"] == first


def test_bad_files_are_refused_at_intake(store, tmp_path):
    assert "unsupported file type" in pipeline.ingest("notes.txt", b"hello")["error"]
    assert "unsupported file type" in pipeline.ingest("fake.pdf", b"MZ\x90\x00")["error"]
    doc = pymupdf.open()
    for _ in range(21):
        doc.new_page()
    assert "the limit is 20" in pipeline.ingest("long.pdf", doc.tobytes())["error"]
    assert "could not be opened" in pipeline.ingest("broken.pdf", b"%PDF-1.7 garbage")["error"]


def stub_claude(monkeypatch, handler):
    monkeypatch.setattr(config, "EXTRACTION_MODE", "claude")
    client = anthropic.Anthropic(api_key="test", max_retries=0,
                                 http_client=anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler)))
    monkeypatch.setattr(extract.ClaudeExtractor, "__init__", lambda self, client_=None: setattr(self, "client", client))


def test_refusal_goes_to_review_never_auto_approved(store, dataset, monkeypatch):
    body = {"id": "m", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": [],
            "stop_reason": "refusal", "stop_sequence": None, "stop_details": {"type": "refusal", "category": None,
                                                                            "explanation": None},
            "usage": {"input_tokens": 10, "output_tokens": 0}}
    stub_claude(monkeypatch, lambda r: httpx2.Response(200, json=body))
    st, reasons, _ = state(run(dataset, "c001.pdf"))
    assert st == "needs_review" and "EXTRACT" in reasons


def test_api_error_marks_failed_then_retry_succeeds(store, dataset, monkeypatch):
    stub_claude(monkeypatch, lambda r: httpx2.Response(529, json={"type": "error", "error": {
        "type": "overloaded_error", "message": "overloaded"}}))
    inv = run(dataset, "c001.pdf")
    assert state(inv)[0] == "failed"
    monkeypatch.setattr(config, "EXTRACTION_MODE", "offline")
    assert pipeline.retry(inv, "alice") == "auto_approved"


def test_scans_are_read_through_ocr(store, dataset):
    for cid in ("d001", "d025"):  # a skewed JPEG scan, and a phone photo turned sideways
        t = truth(dataset, cid)
        st, _, f = state(run(dataset, t["file"]))
        assert st == "auto_approved", cid
        assert f["total"]["ai_value"] == t["fields"]["total"] and f["invoice_number"]["ai_value"] == t["fields"]["invoice_number"]


def test_reviewer_fixes_the_unclear_date_and_approves(store, dataset):
    inv = run(dataset, "x003.pdf")
    st, reasons, _ = state(inv)
    assert st == "needs_review" and "V06" in reasons
    results = pipeline.edit_fields(inv, {"invoice_date": "2026-04-03"}, "alice")
    assert {r["severity"] for r in results if r["rule_id"] == "V06"} == {"pass"}  # the rule clears on edit
    assert pipeline.approve(inv, "alice") == "approved"
    with db.db() as con:
        log = [dict(r) for r in con.execute("SELECT actor, action, field, old_value, new_value, note FROM audit_log "
                                            "WHERE invoice_id=? ORDER BY id", (inv,))]
        final = json.loads(con.execute("SELECT final_json FROM invoices WHERE id=?", (inv,)).fetchone()[0])
    edit = next(a for a in log if a["action"] == "edit")
    assert (edit["actor"], edit["field"], edit["old_value"], edit["new_value"]) == ("alice", "invoice_date", None, "2026-04-03")
    assert edit["note"] == "AI value: None"
    assert [a["action"] for a in log] == ["received", "routed", "edit", "approve"]
    assert final["invoice_date"] == "2026-04-03"
    assert pipeline.reopen(inv, "bob", "wrong date after all") == "needs_review"


def test_approve_is_blocked_while_a_fail_remains_unless_overridden(store, dataset):
    inv = run(dataset, "x001.pdf")
    with pytest.raises(pipeline.Conflict) as e:
        pipeline.approve(inv, "alice")
    assert {r["rule_id"] for r in e.value.detail} == {"V02"}
    assert pipeline.approve(inv, "alice", "supplier confirmed by phone; credit note to follow") == "approved"
    with db.db() as con:
        note = con.execute("SELECT note FROM audit_log WHERE invoice_id=? AND action='approve'", (inv,)).fetchone()[0]
    assert "override" in note and "V02" in note


def test_edits_are_only_allowed_in_review(store, dataset):
    inv = run(dataset, "c001.pdf")
    with pytest.raises(pipeline.Conflict):
        pipeline.edit_fields(inv, {"total": "1.00"}, "mallory")
