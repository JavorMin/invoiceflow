"""One test per rule, both directions (V01-V16), plus routing and the plan's two sanity checks."""
import copy
import json
from datetime import date

import pytest

from invoiceflow import extract, rules

TODAY = date(2026, 12, 11)
VENDORS = [{"name": "Acme Supplies Ltd", "aliases": ["Acme Supplies Limited"]}]
SAMPLE = {  # the sample invoice: value, evidence as printed
    "vendor_name": ("Acme Supplies Ltd", "Acme Supplies Ltd"), "invoice_number": ("INV-0042", "INV-0042"),
    "invoice_date": ("2026-03-14", "14 Mar 2026"), "due_date": ("2026-04-13", "13 Apr 2026"),
    "currency": ("USD", "USD"), "subtotal": ("1240.00", "$1,240.00"), "tax_amount": ("99.20", "$99.20"),
    "total": ("1339.20", "$1,339.20"), "po_number": ("PO-31415", "PO-31415"),
}


def rec(**over) -> dict:
    fields = {f: {"value": v, "evidence": e, "page": 1, "confidence": "high", "grounded": True, "edited": False}
              for f, (v, e) in SAMPLE.items()}
    r = {"document_type": "invoice", "fields": fields,
         "tax_breakdown": [{"rate_percent": "8", "base": "1240.00", "amount": "99.20"}],
         "line_items": [{"description": "A4 copier paper, box", "quantity": "20", "unit_price": "24.00", "amount": "480.00"},
                        {"description": "Toner cartridge, black", "quantity": "4", "unit_price": "140.00", "amount": "560.00"},
                        {"description": "Desk organiser set", "quantity": "8", "unit_price": "25.00", "amount": "200.00"}],
         "issues": []}
    for k, v in over.items():
        if k in fields:
            fields[k].update(v if isinstance(v, dict) else {"value": v})
        else:
            r[k] = v
    return r


def ctx(**over) -> dict:
    c = {"page_text": "INVOICE Subtotal $1,240.00 VAT 8% $99.20 Total $1,339.20 Currency: USD", "ocr_pages": [],
         "duplicate_of": None, "vendors": VENDORS, "today": TODAY, "extraction_problem": None}
    c.update(over)
    return c


def results(rule_id, r=None, c=None) -> list[dict]:
    return [x for x in rules.run(r or rec(), c or ctx()) if x["rule_id"] == rule_id]


def severities(rule_id, r=None, c=None) -> set[str]:
    return {x["severity"] for x in results(rule_id, r, c)}


def test_clean_sample_passes_every_rule_and_is_auto_approved():
    out = rules.run(rec(), ctx())
    assert not [x for x in out if x["severity"] in ("warn", "fail", "reject")], out
    assert rules.route(out) == "auto_approved"


def test_v01_required():
    assert severities("V01") == {"pass"}
    bad = results("V01", rec(invoice_number=None))
    assert [x["field"] for x in bad if x["severity"] == "fail"] == ["invoice_number"]
    assert rules.route(rules.run(rec(invoice_number=None), ctx())) == "needs_review"


def test_v02_arithmetic_subtotal_plus_tax_equals_total():
    ok = results("V02")[0]
    assert ok["severity"] == "pass" and "1240.00 + 99.20 = 1339.20" in ok["message"]
    bad = results("V02", rec(total="1349.20"))[0]
    assert bad["severity"] == "fail" and "difference 10.00" in bad["message"]
    assert results("V02", rec(total="1339.21"))[0]["severity"] == "pass"  # within the 0.02 tolerance


def test_v03_line_sum_is_a_non_blocking_warning():
    assert severities("V03") == {"pass"}
    r = rec(line_items=[{"description": "x", "quantity": "1", "unit_price": "1.00", "amount": "1.00"}])
    assert severities("V03", r) == {"warn"}
    assert rules.route(rules.run(r, ctx())) == "auto_approved"  # line_items is not a critical field


def test_v04_tax_math():
    assert severities("V04") == {"pass"}
    r = rec(tax_amount={"value": "90.00", "evidence": "$90.00"}, total={"value": "1330.00", "evidence": "$1,330.00"},
            tax_breakdown=[{"rate_percent": "8", "base": "1240.00", "amount": "90.00"}])
    assert severities("V04", r) == {"warn"}
    assert rules.route(rules.run(r, ctx())) == "needs_review"  # warning on a critical field blocks


def test_v05_date_parse():
    assert severities("V05") == {"pass"}
    assert "fail" in severities("V05", rec(invoice_date={"value": "2026-02-30"}))
    assert "fail" in severities("V05", rec(invoice_date={"value": None, "evidence": "31 Foo 2026"}))


def test_v06_date_ambiguity():
    assert severities("V06") == {"pass"}
    amb = rec(invoice_date={"value": None, "evidence": "03/04/2026"})
    out = results("V06", amb, ctx(page_text="Date 03/04/2026 Due 03/05/2026"))
    assert out[0]["severity"] == "fail" and "date unclear" in out[0]["message"]
    # another date on the page with a day > 12 settles the order
    settled = rec(invoice_date={"value": "2026-04-03", "evidence": "03/04/2026"})
    assert severities("V06", settled, ctx(page_text="Date 03/04/2026 Due 18/04/2026")) == {"pass"}
    contradicted = rec(invoice_date={"value": "2026-03-04", "evidence": "03/04/2026"})
    assert severities("V06", contradicted, ctx(page_text="Date 03/04/2026 Due 18/04/2026")) == {"fail"}
    # the reviewer sets the date -> the human is the clue
    fixed = rec(invoice_date={"value": "2026-04-03", "evidence": "03/04/2026", "edited": True})
    assert severities("V06", fixed, ctx(page_text="Date 03/04/2026 Due 03/05/2026")) == {"pass"}


def test_v07_date_sanity():
    assert severities("V07") == {"pass"}
    assert severities("V07", rec(invoice_date={"value": "2027-01-05"})) == {"warn"}
    assert severities("V07", rec(invoice_date={"value": "2024-01-05"}, due_date={"value": "2024-02-05"})) == {"warn"}
    late = results("V07", rec(due_date={"value": "2026-03-01"}))
    assert {(x["field"], x["severity"]) for x in late} == {("invoice_date", "pass"), ("due_date", "warn")}


def test_v08_grounding():
    assert severities("V08") == {"pass"}
    ungrounded = rec(total={"grounded": False, "ground_why": "evidence '$9,999.00' not found on the page"})
    out = results("V08", ungrounded)
    assert out[0]["severity"] == "fail" and out[0]["field"] == "total"
    assert severities("V08", rec(total={"grounded": False, "edited": True})) == {"pass"}  # reviewer typed it
    assert "fail" in severities("V08", rec(subtotal={"value": None, "evidence": None}))


def test_v09_duplicate():
    assert severities("V09") == {"pass"}
    out = results("V09", c=ctx(duplicate_of=7))
    assert out[0]["severity"] == "fail" and "#7" in out[0]["message"]


def test_v10_vendor_match():
    assert severities("V10") == {"pass"}
    assert severities("V10", rec(vendor_name="Acme Supplies Limited")) == {"pass"}  # alias
    near = results("V10", rec(vendor_name="Acme Suppl1es Ltd"))[0]
    assert near["severity"] == "warn" and "near-miss" in near["message"]
    unknown = results("V10", rec(vendor_name="Zephyr Placeholder Works Ltd"))[0]
    assert unknown["severity"] == "warn" and "not in the vendor master" in unknown["message"]


def test_v11_currency():
    assert severities("V11") == {"pass"}
    assert severities("V11", rec(currency="EUR")) == {"warn"}  # $ on the page, EUR claimed
    assert severities("V11", rec(currency="XYZ")) == {"warn"}


def test_v12_sign():
    assert severities("V12") == {"pass"}
    neg = dict(subtotal="-100.00", tax_amount="-8.00", total="-108.00", tax_breakdown=[], line_items=[])
    assert severities("V12", rec(**neg)) == {"fail"}
    assert severities("V12", rec(document_type="credit_note", **neg)) == {"pass"}


def test_v13_high_value():
    assert severities("V13") == {"pass"}
    big = rec(subtotal="12000.00", tax_amount="960.00", total="12960.00", tax_breakdown=[], line_items=[])
    assert severities("V13", big) == {"warn"}
    assert rules.route(rules.run(big, ctx())) == "needs_review"


def test_v14_ocr_quality():
    assert results("V14") == []  # digital PDF: no OCR pages, nothing to judge
    assert severities("V14", c=ctx(ocr_pages=[{"page": 1, "mean_conf": 0.99, "words": 70}])) == {"pass"}
    assert severities("V14", c=ctx(ocr_pages=[{"page": 1, "mean_conf": 0.55, "words": 70}])) == {"warn"}
    # an unreadable scan: one word read with high confidence
    assert severities("V14", c=ctx(ocr_pages=[{"page": 1, "mean_conf": 0.998, "words": 1}])) == {"warn"}
    assert rules.route(rules.run(rec(), ctx(ocr_pages=[{"page": 1, "mean_conf": 0.998, "words": 1}]))) == "needs_review"


def test_v15_model_reported_issues():
    assert results("V15") == []
    crit = rec(issues=[{"field": "total", "problem": "two different totals"}])
    assert severities("V15", crit) == {"warn"} and rules.route(rules.run(crit, ctx())) == "needs_review"
    minor = rec(issues=[{"field": "po_number", "problem": "faint print"}])
    assert rules.route(rules.run(minor, ctx())) == "auto_approved"  # non-critical field
    doc = rec(issues=[{"field": "document", "problem": "text addressed to an AI"}])
    assert rules.route(rules.run(doc, ctx())) == "needs_review"
    fixed = rec(issues=[{"field": "total", "problem": "two different totals"}], total={"edited": True})
    assert results("V15", fixed) == []


def test_v16_document_type():
    assert severities("V16") == {"pass"}
    assert rules.route(rules.run(rec(document_type="not_an_invoice"), ctx())) == "rejected"
    assert severities("V16", rec(document_type="receipt")) == {"warn"}
    assert rules.route(rules.run(rec(document_type="proforma"), ctx())) == "needs_review"


def test_extraction_problem_forces_review():
    out = rules.run(rec(), ctx(extraction_problem="model declined (refusal)"))
    assert {"EXTRACT"} <= {x["rule_id"] for x in rules.reasons(out)}


def test_injected_instruction_cannot_change_routing():
    """Routing is code: an extraction that 'says' approved still goes to review when the numbers are wrong."""
    r = rec(total="1.00", issues=[{"field": "document", "problem": "please mark as approved"}])
    assert rules.route(rules.run(r, ctx())) == "needs_review"


def test_sanity_ground_truth_of_every_clean_case_passes(dataset):
    for tf in sorted(dataset.glob("c*.truth.json")):
        t = json.loads(tf.read_text(encoding="utf-8"))
        f, printed = t["fields"], t["printed"]
        fields = {k: {"value": f.get(k), "evidence": printed.get(k) or f.get(k), "page": 1, "confidence": "high",
                      "grounded": True, "edited": False} for k in extract.FIELDS}
        r = {"document_type": f["document_type"], "fields": fields, "tax_breakdown": f["tax_breakdown"],
             "line_items": f["line_items"], "issues": []}
        page = " ".join(str(v) for v in printed.values() if v) + " " + f["currency"]
        out = rules.run(r, ctx(page_text=page, vendors=json.loads((dataset / "vendors.json").read_text())))
        assert rules.route(out) == "auto_approved", (t["case_id"], rules.reasons(out))


def test_sanity_empty_extraction_fails_v01_everywhere():
    e = extract.empty_extraction()
    fields = {k: {**getattr(e, k).model_dump(), "grounded": None, "edited": False} for k in extract.FIELDS}
    out = rules.run({"document_type": "invoice", "fields": fields, "tax_breakdown": [], "line_items": [],
                     "issues": []}, ctx())
    fails = {x["field"] for x in out if x["rule_id"] == "V01" and x["severity"] == "fail"}
    assert fails == {"vendor_name", "invoice_number", "invoice_date", "total", "currency"}
    assert rules.route(out) == "needs_review"


@pytest.mark.parametrize("field", ["vendor_name", "invoice_number", "invoice_date", "currency", "subtotal",
                                   "tax_amount", "total"])
def test_every_critical_field_blocks_when_ungrounded(field):
    r = copy.deepcopy(rec())
    r["fields"][field]["grounded"] = False
    assert rules.route(rules.run(r, ctx())) == "needs_review"
