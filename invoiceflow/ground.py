"""Grounding: is each extracted value really on the page? Evidence string -> word boxes for highlighting.

A value is grounded when (1) its evidence text is found in the page words (PDF text layer or OCR) and
(2) the value agrees with that evidence (money parses to the same amount, text contains the value, the date
reads as the same day). Anything else is a strong hallucination signal and forces review (rule V08).
"""
import re
from decimal import Decimal, InvalidOperation

from invoiceflow.offline import date_order_clue, money, parse_date
from invoiceflow.pages import Page

MONEY = {"subtotal", "tax_amount", "total"}
DATES = {"invoice_date", "due_date"}
SYMBOLS = {"€": "EUR", "$": "USD", "£": "GBP"}


def norm(s: str) -> str:
    return re.sub(r"[^0-9a-z]", "", s.casefold())


def find_boxes(evidence: str, pages: list[Page], prefer_page: int | None, last: bool) -> list[dict]:
    target = norm(evidence)
    order = sorted(pages, key=lambda p: p.page_no != prefer_page)
    for p in order:
        seq = [i for line in p.lines for i in line["words"]]
        if not target:  # symbol-only evidence such as "€"
            hits = [i for i in seq if evidence.strip() and evidence.strip() in p.words[i]["t"]]
            if hits:
                return [{"page": p.page_no, "b": p.words[hits[0]]["b"]}]
            continue
        s, owner = "", []
        for i in seq:
            n = norm(p.words[i]["t"])
            s += n
            owner += [i] * len(n)
        at = s.rfind(target) if last else s.find(target)
        if at >= 0:
            idx = list(dict.fromkeys(owner[at:at + len(target)]))
            return [{"page": p.page_no, "b": p.words[i]["b"]} for i in idx]
    return []


def agrees(field: str, value: str, evidence: str, clue: str | None) -> bool:
    if field in MONEY:
        try:
            return money(evidence) is not None and Decimal(money(evidence)) == Decimal(value)
        except InvalidOperation:
            return False
    if field in DATES:
        parsed = parse_date(evidence, clue)
        return parsed is None or parsed == value  # unparseable/ambiguous print is V05/V06's business
    if field == "currency":
        return value.upper() in evidence.upper() or SYMBOLS.get(evidence.strip()) == value.upper()
    nv, ne = norm(value), norm(evidence)
    return bool(nv) and (nv in ne or ne in nv)


def ground(fields: dict[str, dict], pages: list[Page]) -> dict[str, dict]:
    """fields: name -> {value, evidence, page, ...}. Returns name -> {grounded, boxes, why}."""
    clue = date_order_clue("\n".join(p.text for p in pages))
    out = {}
    for name, f in fields.items():
        value, ev = f.get("value"), f.get("evidence")
        if value is None and not ev:
            out[name] = {"grounded": None, "boxes": [], "why": "no value"}
            continue
        if not ev:
            out[name] = {"grounded": False, "boxes": [], "why": "no evidence text given"}
            continue
        boxes = find_boxes(ev, pages, f.get("page"), last=name in MONEY)
        if not boxes:
            out[name] = {"grounded": False, "boxes": [], "why": f"evidence '{ev}' not found on the page"}
        elif value is not None and not agrees(name, value, ev, clue):
            out[name] = {"grounded": False, "boxes": boxes, "why": f"value '{value}' does not match evidence '{ev}'"}
        else:
            out[name] = {"grounded": True, "boxes": boxes, "why": ""}
    return out
