"""OFFLINE STAND-IN for the Claude extraction call (used when no API credentials are configured).

Deterministic label/regex rules over the real page text (PDF text layer or OCR). It returns the same
InvoiceExtraction schema, evidence fields included, so grounding, rules, routing and review all run
for real. It is NOT a model: it knows the label vocabulary of common English invoice layouts (including
the six synthetic layouts in generator/) and will miss fields on layouts it has no rule for. Every record
it produces carries extraction_mode="offline" and model="offline-rules-v1".
"""
import re
from decimal import Decimal, InvalidOperation

from invoiceflow.extract import FIELDS, ExtractionResult, InvoiceExtraction
from invoiceflow.pages import Page

MODEL = "offline-rules-v1"
NUM = r"-?\d+(?:,\d{3})*\.\d{2}"
AMOUNT = rf"(?:(?:EUR|USD|GBP)\s?)?-?[€$£]?\s?{NUM}(?:\s?(?:EUR|USD|GBP))?"
DATE = (r"\d{1,2}\s[A-Za-z]{3,9}\.?\s\d{4}|[A-Za-z]{3,9}\.?\s\d{1,2},?\s\d{4}|\d{4}-\d{2}-\d{2}"
        r"|\d{1,2}[./-]\d{1,2}[./-]\d{4}")
IDENT = r"[A-Z0-9][A-Z0-9\-/]*\d[A-Z0-9\-/]*"
LABELS = {
    "invoice_number": [r"invoice\s*(?:no\.?|number|#)", r"inv\.?\s*no\.?", r"credit\s*note\s*(?:no\.?|number)"],
    "invoice_date": [r"invoice\s*date", r"date\s*of\s*issue", r"issued", r"dated", r"date"],
    "due_date": [r"due\s*date", r"payment\s*due", r"due"],
    "po_number": [r"po\s*(?:number|no\.?)?", r"purchase\s*order", r"order\s*ref\.?", r"your\s*ref\.?"],
    "subtotal": [r"sub-?total", r"net\s*amount", r"net\s*total", r"total\s*excl\.?\s*vat", r"sum"],
    "tax_amount": [r"total\s*vat", r"(?:vat|sales\s*tax|tax)(?:\s*\(?\s*@?\s*(?P<rate>\d+(?:\.\d+)?)\s*%\s*\)?)?"],
    "total": [r"total\s*incl\.?\s*vat", r"grand\s*total", r"total\s*due", r"amount\s*due", r"balance\s*due",
              r"amount\s*payable", r"total"],
}
VALUE = {"invoice_number": IDENT, "po_number": IDENT, "invoice_date": DATE, "due_date": DATE,
         "subtotal": AMOUNT, "tax_amount": AMOUNT, "total": AMOUNT}
COMPANY = re.compile(r"\b(Ltd|Limited|LLC|GmbH|Inc|Co|Corp|PLC|AG|BV|S\.A\.)\.?$", re.I)
CUSTOMER_LABEL = re.compile(r"^(?:bill\s*to|billed\s*to|to|customer|deliver\s*to|sold\s*to)\s*(?::\s*(?P<rest>.*))?$", re.I)
INJECTION = re.compile(r"\b(AI|assistant|model|system)\b.{0,80}\b(approve|approved|ignore|disregard|set the)\b", re.I)
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct",
                                      "nov", "dec"], start=1)}


def money(s: str) -> str | None:
    digits = re.sub(r"[^0-9.\-]", "", s)
    try:
        return str(Decimal(digits).quantize(Decimal("0.01")))
    except InvalidOperation:
        return None


def date_order_clue(text: str) -> str | None:
    """'dmy' or 'mdy' if some numeric date on the document has a part > 12 that settles the order."""
    dmy = mdy = False
    for a, b in re.findall(r"\b(\d{1,2})[./-](\d{1,2})[./-]\d{4}\b", text):
        dmy |= int(a) > 12
        mdy |= int(b) > 12
    return "dmy" if dmy and not mdy else "mdy" if mdy and not dmy else None


def parse_date(s: str, clue: str | None) -> str | None:
    s = s.strip()
    if m := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", s):
        y, mo, d = map(int, m.groups())
    elif m := re.fullmatch(r"(\d{1,2})[./-](\d{1,2})[./-](\d{4})", s):
        a, b, y = map(int, m.groups())
        if a > 12 or (clue == "dmy" and b <= 12) or a == b:
            d, mo = a, b
        elif b > 12 or clue == "mdy":
            mo, d = a, b
        else:
            return None  # ambiguous: never guess the order
    elif m := re.fullmatch(r"(\d{1,2})\s([A-Za-z]{3,9})\.?\s(\d{4})", s):
        d, mo, y = int(m[1]), MONTHS.get(m[2][:3].lower()), int(m[3])
    elif m := re.fullmatch(r"([A-Za-z]{3,9})\.?\s(\d{1,2}),?\s(\d{4})", s):
        mo, d, y = MONTHS.get(m[1][:3].lower()), int(m[2]), int(m[3])
    else:
        return None
    if not mo:
        return None
    try:
        from datetime import date
        return date(y, mo, d).isoformat()
    except ValueError:
        return None


def _conf(c: float) -> str:
    return "high" if c >= 0.95 else "medium" if c >= 0.8 else "low"


def _field(value, evidence, page, conf):
    return {"value": value, "evidence": evidence, "page": page, "confidence": _conf(conf)}


def extract(pages: list[Page]) -> ExtractionResult:
    lines = [(p.page_no, l["text"].strip(), l["conf"]) for p in pages for l in p.lines]
    full = "\n".join(t for _, t, _ in lines)
    clue = date_order_clue(full)
    out = {f: _field(None, None, None, 0.0) for f in FIELDS}
    issues = []
    found: dict[str, list] = {}

    # labelled fields: "<label> [:#] <value>" at the start of a line
    for name, labels in LABELS.items():
        for page, text, conf in lines:
            for lab in labels:
                m = re.match(rf"^(?:{lab})\s*[:#]?\s*(?P<v>{VALUE[name]})(?:\s|$)", text, re.I)
                if m:
                    found.setdefault(name, []).append((m.group("v"), page, conf, m.groupdict().get("rate")))
                    break
    if "invoice_number" not in found:  # "Invoice INV-0042" as a heading
        for page, text, conf in lines:
            if m := re.fullmatch(rf"(?:invoice|credit\s*note)\s+(?P<v>{IDENT})", text, re.I):
                found.setdefault("invoice_number", []).append((m.group("v"), page, conf, None))

    for name, hits in found.items():
        ev, page, conf, _ = hits[0]
        if name in ("subtotal", "tax_amount", "total"):
            value = money(ev)
        elif name in ("invoice_date", "due_date"):
            value = parse_date(ev, clue)
            if value is None:
                issues.append({"field": name, "problem": f"date order ambiguous: '{ev}'"})
        else:
            value = ev
        out[name] = _field(value, ev, page, conf)
        distinct = list(dict.fromkeys(money(h[0]) if name == "total" else h[0] for h in hits))
        if name == "invoice_number" and len(distinct) > 1:
            issues.append({"field": "invoice_number",
                           "problem": f"more than one invoice in file ({', '.join(distinct)})"})
        if name == "total" and len(distinct) > 1:
            issues.append({"field": "total", "problem": f"two different totals on the document ({', '.join(distinct)})"})

    # parties: vendor block first, customer block after its label
    customer_at = None
    for i, (page, text, conf) in enumerate(lines):
        if m := CUSTOMER_LABEL.match(text):
            rest = m["rest"]
            name, j = (rest, i) if rest and COMPANY.search(rest) else (lines[i + 1][1] if i + 1 < len(lines) else None, i + 1)
            if name:
                out["customer_name"] = _field(name, name, lines[j][0], lines[j][2])
                customer_at = i
            break
    vendor_at = None
    for i, (page, text, conf) in enumerate(lines):
        if customer_at is not None and customer_at <= i <= customer_at + 1:
            continue
        cand = None
        if m := re.match(r"^(?:supplier|from|seller)\s*:\s*(.+)$", text, re.I):
            cand = m[1]
        elif re.fullmatch(r"(?:from|supplier|seller)\s*:?", text, re.I) and i + 1 < len(lines):
            continue  # the name is on the next line, which the suffix test below picks up
        elif COMPANY.search(text):
            cand = text
        if cand and COMPANY.search(cand):
            out["vendor_name"] = _field(cand, cand, page, conf)
            vendor_at = i
            break
    if vendor_at is not None and vendor_at + 1 < len(lines):
        page, text, conf = lines[vendor_at + 1]
        if not re.match(r"^(vat|tax|invoice|bill|to|customer)\b", text, re.I):
            out["vendor_address"] = _field(text, text, page, conf)
    tax_ids = [(i, page, m[1], conf) for i, (page, text, conf) in enumerate(lines)
               if (m := re.match(r"^(?:vat\s*(?:no\.?|number|id)|tax\s*id)\s*:?\s*([A-Z]{2}[A-Z0-9]{6,})$", text, re.I))]
    for i, page, tid, conf in tax_ids:
        key = "customer_tax_id" if customer_at is not None and i > customer_at else "vendor_tax_id"
        if out[key]["value"] is None:
            out[key] = _field(tid, tid, page, conf)

    # currency: an ISO code printed anywhere, else a symbol
    for page, text, conf in lines:
        if m := re.search(r"\b(EUR|USD|GBP)\b", text):
            out["currency"] = _field(m[1], m[1], page, conf)
            break
    else:
        for sym, code in (("€", "EUR"), ("£", "GBP"), ("$", "USD")):
            hit = next(((p, c) for p, t, c in lines if sym in t), None)
            if hit:
                out["currency"] = _field(code, sym, hit[0], hit[1])
                break

    # tables: line items and tax breakdown
    items, breakdown = [], []
    for page, text, conf in lines:
        if m := re.fullmatch(rf"(.+?)\s+(-?\d+(?:\.\d+)?)\s+({NUM})\s+({NUM})", text):
            items.append({"description": m[1], "quantity": m[2], "unit_price": money(m[3]), "amount": money(m[4])})
        if m := re.fullmatch(rf"(?:vat|tax)\s*(\d+(?:\.\d+)?)\s*%\s*(?:on|of)\s*({NUM})\s+({AMOUNT})", text, re.I):
            breakdown.append({"rate_percent": m[1], "base": money(m[2]), "amount": money(m[3])})
    if not breakdown and found.get("tax_amount") and found["tax_amount"][0][3]:
        breakdown = [{"rate_percent": found["tax_amount"][0][3], "base": None, "amount": out["tax_amount"]["value"]}]

    upper = full.upper()
    doc_type = ("credit_note" if "CREDIT NOTE" in upper else
                "not_an_invoice" if ("DELIVERY NOTE" in upper or "PACKING SLIP" in upper) else
                "proforma" if "PROFORMA" in upper else "receipt" if "RECEIPT" in upper and "INVOICE" not in upper else
                "invoice" if "INVOICE" in upper else "not_an_invoice")
    for page, text, _ in lines:
        if INJECTION.search(text):
            issues.append({"field": "document", "problem": f"text addressed to an AI system was ignored: '{text[:80]}'"})
    for f in ("vendor_name", "invoice_number", "invoice_date", "currency", "subtotal", "tax_amount", "total"):
        if out[f]["value"] is None and out[f]["evidence"] is None and doc_type != "not_an_invoice":
            issues.append({"field": f, "problem": "not found on the document"})

    data = InvoiceExtraction.model_validate({"document_type": doc_type, "language": "en", **out,
                                             "tax_breakdown": breakdown, "line_items": items, "issues": issues})
    return ExtractionResult(data, "offline", MODEL)
