"""Deterministic validation rules V01-V16 and the routing decision. The model extracts; this code decides.

run(rec, ctx) -> list of {rule_id, field, severity, message}; severity is pass | warn | fail | reject | skip
(skip = the rule could not be checked because its inputs are missing; another rule reports that).
route(results) -> auto_approved | needs_review | rejected.

rec  = {"document_type", "fields": {name: {value, evidence, page, confidence, grounded, edited}},
        "tax_breakdown", "line_items", "issues"}
ctx  = {"page_text", "ocr_pages": [{page, mean_conf, words}], "duplicate_of", "vendors", "today",
        "extraction_problem"}
A field edited by the reviewer counts as human-verified: the AI-signal rules (V06 ambiguity, V08 grounding,
V15 model issues) accept it; the data rules (arithmetic, dates, duplicates, ...) still apply.
"""
import re
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from rapidfuzz import fuzz, process

from invoiceflow import config
from invoiceflow.offline import date_order_clue

ISO_4217 = {"EUR", "USD", "GBP", "CHF", "JPY", "CNY", "CAD", "AUD", "NZD", "SEK", "NOK", "DKK", "PLN", "CZK", "HUF",
            "RON", "BGN", "TRY", "INR", "ZAR", "BRL", "MXN", "SGD", "HKD", "KRW", "AED", "SAR", "ILS", "ISK"}
SYMBOL_CURRENCIES = {"€": {"EUR"}, "£": {"GBP"}, "$": {"USD", "CAD", "AUD", "NZD", "SGD", "HKD", "MXN"}}
NUMERIC_DATE = re.compile(r"^\s*(\d{1,2})[./-](\d{1,2})[./-](\d{2,4})\s*$")


def R(rule_id, severity, message, field=None):
    return {"rule_id": rule_id, "field": field, "severity": severity, "message": message}


def dec(v) -> Decimal | None:
    try:
        return Decimal(str(v)) if v not in (None, "") else None
    except InvalidOperation:
        return None


def iso(v) -> date | None:
    try:
        return date.fromisoformat(v) if v else None
    except (TypeError, ValueError):
        return None


def critical() -> list[str]:
    return config.RULES["critical_fields"]


def run(rec: dict, ctx: dict) -> list[dict]:
    T = config.RULES
    tol = Decimal(T["arithmetic_tolerance"])
    F = rec["fields"]
    val = lambda f: (F.get(f) or {}).get("value")  # noqa: E731
    ev = lambda f: (F.get(f) or {}).get("evidence")  # noqa: E731
    edited = lambda f: bool((F.get(f) or {}).get("edited"))  # noqa: E731
    out = []

    if ctx.get("extraction_problem"):
        out.append(R("EXTRACT", "fail", ctx["extraction_problem"]))

    # V01 required fields
    for f in T["required_fields"]:
        if val(f) in (None, ""):
            if f == "invoice_date" and ev(f):
                out.append(R("V01", "pass", "invoice date printed; see V05/V06", f))
            else:
                out.append(R("V01", "fail", f"{f.replace('_', ' ')} is missing", f))
        else:
            out.append(R("V01", "pass", "present", f))

    # V02 arithmetic: subtotal + tax = total
    sub, tax, total = dec(val("subtotal")), dec(val("tax_amount")), dec(val("total"))
    if None in (sub, tax, total):
        out.append(R("V02", "skip", "not checked: subtotal, tax or total missing", "total"))
    elif abs(sub + tax - total) <= tol:
        out.append(R("V02", "pass", f"subtotal + tax = total: {sub} + {tax} = {total}", "total"))
    else:
        out.append(R("V02", "fail", f"subtotal + tax = {sub + tax}, but total is {total} "
                                    f"(difference {total - sub - tax})", "total"))

    # V03 line items sum to the subtotal
    amounts = [dec(i.get("amount")) for i in rec.get("line_items") or []]
    if not amounts or None in amounts or sub is None:
        out.append(R("V03", "skip", "not checked: no complete line items", "line_items"))
    elif abs(sum(amounts) - sub) <= tol:
        out.append(R("V03", "pass", f"line items sum to {sum(amounts)}", "line_items"))
    else:
        out.append(R("V03", "warn", f"line items sum to {sum(amounts)}, subtotal is {sub}", "line_items"))

    # V04 tax math: base x rate = amount for each rate; amounts add up to the tax total
    tb = rec.get("tax_breakdown") or []
    if not tb or tax is None:
        out.append(R("V04", "skip", "not checked: no tax breakdown", "tax_amount"))
    else:
        problems = []
        for b in tb:
            rate, amt = dec(b.get("rate_percent")), dec(b.get("amount"))
            base = dec(b.get("base")) if b.get("base") is not None else (sub if len(tb) == 1 else None)
            if None in (rate, amt, base):
                continue
            expect = (base * rate / 100).quantize(Decimal("0.01"))
            if abs(expect - amt) > tol:
                problems.append(f"{rate}% of {base} is {expect}, printed {amt}")
        amts = [dec(b.get("amount")) for b in tb]
        if None not in amts and abs(sum(amts) - tax) > tol:
            problems.append(f"tax lines sum to {sum(amts)}, tax total is {tax}")
        out.append(R("V04", "warn", "; ".join(problems), "tax_amount") if problems
                   else R("V04", "pass", "tax amounts match base x rate", "tax_amount"))

    # V05 date parse / V06 date ambiguity
    clue = date_order_clue(ctx.get("page_text") or "")
    for f in ("invoice_date", "due_date"):
        v, e = val(f), ev(f)
        amb = _ambiguous(e, clue) if e and not edited(f) else None
        if v and not iso(v):
            out.append(R("V05", "fail" if f == "invoice_date" else "warn", f"'{v}' is not a real date", f))
        elif not v and e and amb:
            out.append(R("V05", "skip", "day/month order unclear, see V06", f))
        elif not v and e:
            out.append(R("V05", "fail" if f == "invoice_date" else "warn", f"printed date '{e}' could not be read", f))
        elif v:
            out.append(R("V05", "pass", "valid date", f))
        if f == "invoice_date":
            if amb:
                out.append(R("V06", "fail", f"date unclear: '{e}' could be {amb}", f))
            elif e and clue and not edited(f) and (m := NUMERIC_DATE.match(e)) and v:
                a, b, y = map(int, m.groups())
                d, mo = (a, b) if clue == "dmy" else (b, a)
                ok = iso(v) and (iso(v).day, iso(v).month) == (d, mo)
                out.append(R("V06", "pass" if ok else "fail", "day/month order settled by other dates on the page"
                             if ok else f"'{e}' read as {v}, but other dates on the page use {clue.upper()} order", f))
            else:
                out.append(R("V06", "pass", "date order is unambiguous" if not edited(f) else "set by reviewer", f))

    # V07 date sanity
    today, inv_d, due_d = ctx.get("today") or config.today(), iso(val("invoice_date")), iso(val("due_date"))
    if inv_d:
        if inv_d > today:
            out.append(R("V07", "warn", f"invoice date {inv_d} is in the future (today {today})", "invoice_date"))
        elif inv_d < today - timedelta(days=T["max_age_days"]):
            out.append(R("V07", "warn", f"invoice date {inv_d} is more than {T['max_age_days']} days old",
                         "invoice_date"))
        else:
            out.append(R("V07", "pass", "invoice date is plausible", "invoice_date"))
    if inv_d and due_d and due_d < inv_d:
        out.append(R("V07", "warn", f"due date {due_d} is before the invoice date {inv_d}", "due_date"))

    # V08 grounding: every critical value must be found on the page
    bad = False
    for f in critical():
        x = F.get(f) or {}
        if x.get("edited"):
            continue
        if x.get("value") in (None, "") and f not in T["required_fields"]:
            out.append(R("V08", "fail", f"{f.replace('_', ' ')} missing, nothing to verify on the page", f))
            bad = True
        elif x.get("value") not in (None, "") and not x.get("grounded"):
            out.append(R("V08", "fail", f"'{x.get('value')}' not found on the page"
                                        f"{': ' + x['ground_why'] if x.get('ground_why') else ''}", f))
            bad = True
    if not bad:
        out.append(R("V08", "pass", "all critical values found on the page"))

    # V09 duplicate: same vendor + invoice number already stored (different file)
    if ctx.get("duplicate_of"):
        out.append(R("V09", "fail", f"same vendor and invoice number as invoice #{ctx['duplicate_of']}",
                     "invoice_number"))
    else:
        out.append(R("V09", "pass", "no earlier invoice with this vendor and number", "invoice_number"))

    # V10 vendor master match
    out.append(vendor_match(val("vendor_name"), ctx.get("vendors") or []))

    # V11 currency: valid ISO code; symbols on the page agree with it
    cur = (val("currency") or "").upper()
    if not cur:
        out.append(R("V11", "skip", "not checked: currency missing", "currency"))
    elif cur not in ISO_4217:
        out.append(R("V11", "warn", f"'{cur}' is not a known ISO 4217 code", "currency"))
    else:
        clash = [s for s, codes in SYMBOL_CURRENCIES.items() if s in (ctx.get("page_text") or "") and cur not in codes]
        out.append(R("V11", "warn", f"symbol {' '.join(clash)} on the page disagrees with currency {cur}", "currency")
                   if clash else R("V11", "pass", f"{cur} is valid and matches the symbols on the page", "currency"))

    # V12 sign: a negative total only on a credit note
    if total is not None and total < 0 and rec.get("document_type") != "credit_note":
        out.append(R("V12", "fail", f"negative total {total} on a {rec.get('document_type')}", "total"))
    elif total is not None:
        out.append(R("V12", "pass", "sign matches the document type", "total"))

    # V13 high value
    limit = Decimal(T["high_value_threshold"])
    if total is not None and abs(total) > limit:
        out.append(R("V13", "warn", f"total {total} is above the review threshold {limit}", "total"))
    elif total is not None:
        out.append(R("V13", "pass", f"total under {limit}", "total"))

    # V14 OCR quality of every scanned page
    low = [p for p in ctx.get("ocr_pages") or []
           if p["mean_conf"] < T["ocr_min_confidence"] or p["words"] < T["ocr_min_words"]]
    for p in low:
        out.append(R("V14", "warn", f"page {p['page']}: OCR found {p['words']} words, mean confidence "
                                    f"{p['mean_conf']:.2f} (needs >= {T['ocr_min_words']} words and "
                                    f">= {T['ocr_min_confidence']:.2f}) - scan may be unreadable"))
    if ctx.get("ocr_pages") and not low:
        out.append(R("V14", "pass", "OCR quality is good"))

    # V15 issues the model itself reported
    for i in rec.get("issues") or []:
        f = i.get("field")
        if f in F and edited(f):
            continue
        out.append(R("V15", "warn", f"extraction reported: {i.get('problem')}", None if f not in F else f))

    # V16 document type
    dt = rec.get("document_type")
    if dt == "not_an_invoice":
        out.append(R("V16", "reject", "not an invoice"))
    elif dt in ("receipt", "proforma"):
        out.append(R("V16", "warn", f"document type is {dt}, not an invoice"))
    else:
        out.append(R("V16", "pass", f"document type: {dt}"))
    for r in out:
        r["blocking"] = is_blocking(r)
    return out


def _ambiguous(evidence: str, clue: str | None) -> str | None:
    m = NUMERIC_DATE.match(evidence or "")
    if not m or clue:
        return None
    a, b, y = m.groups()
    a, b = int(a), int(b)
    if a <= 12 and b <= 12 and a != b:
        months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
        return f"{a} {months[b - 1]} or {b} {months[a - 1]}"
    return None


def vendor_match(name: str | None, vendors: list[dict]) -> dict:
    if not name:
        return R("V10", "skip", "not checked: vendor name missing", "vendor_name")
    choices = {alias.casefold(): v["name"] for v in vendors for alias in [v["name"], *v.get("aliases", [])]}
    best = process.extractOne(name.casefold(), list(choices), scorer=fuzz.ratio) if choices else None
    if best and best[1] >= config.RULES["vendor_match_exact"]:
        return R("V10", "pass", f"known vendor: {choices[best[0]]}", "vendor_name")
    if best and best[1] >= config.RULES["vendor_match_near"]:
        return R("V10", "warn", f"near-miss of known vendor '{choices[best[0]]}' (similarity {best[1]:.0f}) - "
                                f"check for a look-alike", "vendor_name")
    return R("V10", "warn", "vendor not in the vendor master list", "vendor_name")


def is_blocking(r: dict) -> bool:
    if r["severity"] in ("fail", "reject"):
        return True
    return r["severity"] == "warn" and (r["field"] is None or r["field"] in critical())


def route(results: list[dict]) -> str:
    if any(r["severity"] == "reject" for r in results):
        return "rejected"
    return "needs_review" if any(is_blocking(r) for r in results) else "auto_approved"


def reasons(results: list[dict]) -> list[dict]:
    return [r for r in results if is_blocking(r)]
