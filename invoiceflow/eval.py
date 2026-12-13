"""Accuracy script.  uv run python -m invoiceflow.eval [--data data/labelled] [--concurrency 4]

Runs the real pipeline on every labelled file (a file with a sibling <name>.truth.json) in a fresh store,
then reports: field accuracy split clean/degraded, document accuracy, touchless rate, the error rate inside
the auto-approved set, flag recall on planted problems, false-flag rate, seconds and cost per invoice.
Writes eval_results/latest.json and appends a summary line to eval_results/history.jsonl.
"""
import argparse
import json
import shutil
import statistics
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from invoiceflow import config, db, pipeline

RESULTS_DIR = config.ROOT / "eval_results"
EVAL_FIELDS = ["vendor_name", "invoice_number", "invoice_date", "currency", "subtotal", "tax_amount", "total",
               "due_date", "po_number", "customer_name", "vendor_tax_id"]
BARS = {"critical_accuracy_clean": 0.97, "critical_accuracy_degraded": 0.90, "auto_approved_error": 0.0,
        "flag_recall": 0.95, "false_flag_rate": 0.15}


def same(field: str, got, want) -> bool:
    if got in (None, "") or want in (None, ""):
        return got in (None, "") and want in (None, "")
    if field in ("subtotal", "tax_amount", "total"):
        try:
            return Decimal(str(got)) == Decimal(str(want))
        except InvalidOperation:
            return False
    return " ".join(str(got).split()).casefold() == " ".join(str(want).split()).casefold()


def evaluate(data_dir: Path, concurrency: int) -> dict:
    manifest = json.loads((data_dir / "manifest.json").read_text(encoding="utf-8")) \
        if (data_dir / "manifest.json").exists() else {}
    config.DATA_DIR = config.ROOT / "data" / "eval_store"
    shutil.rmtree(config.DATA_DIR, ignore_errors=True)
    if manifest.get("reference_date"):
        config.RULES["reference_date"] = manifest["reference_date"]  # expectations were computed for this "today"
    db.init()
    t0 = time.perf_counter()
    ingested = pipeline.ingest_folder(data_dir, concurrency, source="eval")
    wall = time.perf_counter() - t0
    critical = config.RULES["critical_fields"]
    cases = []
    with db.db() as con:
        for r in ingested:
            tf = data_dir / (Path(r["filename"]).stem + ".truth.json")
            if not tf.exists() or not r.get("invoice_id"):
                continue
            truth = json.loads(tf.read_text(encoding="utf-8"))
            want = {**truth["fields"], **truth.get("expected_fields", {})}
            inv = con.execute("SELECT * FROM invoices WHERE id=?", (r["invoice_id"],)).fetchone()
            got = {x["field"]: x["ai_value"] for x in
                   con.execute("SELECT field, ai_value FROM field_values WHERE invoice_id=?", (r["invoice_id"],))}
            reasons = con.execute("SELECT DISTINCT rule_id FROM rule_results WHERE invoice_id=? AND run_no=1 "
                                  "AND blocking=1 ORDER BY rule_id", (r["invoice_id"],)).fetchall()
            fields_ok = {f: same(f, got.get(f), want.get(f)) for f in EVAL_FIELDS if f in want}
            cases.append({
                "case_id": truth["case_id"], "category": truth["category"], "description": truth.get("description"),
                "expected_status": truth["expected"]["status"], "expected_reasons": truth["expected"]["reasons"],
                "status": inv["status"], "reasons": [x["rule_id"] for x in reasons],
                "fields_ok": fields_ok, "critical_ok": all(fields_ok.get(f, True) for f in critical),
                "wrong": {f: {"got": got.get(f), "want": want.get(f)} for f, ok in fields_ok.items() if not ok},
                "seconds": inv["seconds"], "cost_usd": inv["cost_usd"] or 0.0, "mode": inv["extraction_mode"],
                "model": inv["model"], "problem": inv["extraction_problem"], "error": inv["error"],
            })
    return summarize(cases, wall, manifest)


def share(xs) -> float | None:
    xs = list(xs)
    return round(sum(xs) / len(xs), 4) if xs else None


def summarize(cases: list[dict], wall: float, manifest: dict) -> dict:
    by = lambda cat: [c for c in cases if c["category"] == cat]  # noqa: E731
    field_acc = {cat: {f: share(c["fields_ok"][f] for c in by(cat) if f in c["fields_ok"]) for f in EVAL_FIELDS}
                 for cat in ("clean", "degraded")}
    done = [c for c in cases if c["status"] != "failed"]  # API failures are not wrong extractions
    auto = [c for c in done if c["status"] == "auto_approved"]
    planted = [c for c in cases if c["expected_status"] != "auto_approved"]
    should_pass = [c for c in done if c["expected_status"] == "auto_approved" and c["critical_ok"]]
    secs = [c["seconds"] for c in done if c["seconds"] is not None]
    m = {
        "field_accuracy": field_acc,
        "critical_accuracy_clean": share(c["critical_ok"] for c in by("clean")),
        "critical_accuracy_degraded": share(c["critical_ok"] for c in by("degraded")),
        "touchless_rate_all": share(c["status"] == "auto_approved" for c in done),
        "touchless_rate_clean": share(c["status"] == "auto_approved" for c in by("clean")),
        "touchless_rate_degraded": share(c["status"] == "auto_approved" for c in by("degraded")),
        "auto_approved_count": len(auto),
        "auto_approved_error": share(not c["critical_ok"] for c in auto) if auto else 0.0,
        "flag_recall": share(c["status"] in ("needs_review", "rejected") for c in planted),
        "reason_recall": share(c["status"] == c["expected_status"] and set(c["expected_reasons"]) <= set(c["reasons"])
                               for c in planted),
        "false_flag_rate": share(c["status"] != "auto_approved" for c in should_pass),
        "status_match": share(c["status"] == c["expected_status"] for c in cases),
        "seconds_per_invoice_mean": round(statistics.mean(secs), 3) if secs else None,
        "seconds_per_invoice_max": round(max(secs), 3) if secs else None,
        "cost_per_invoice_usd": round(statistics.mean(c["cost_usd"] for c in done), 6) if done else None,
        "failed": sum(c["status"] == "failed" for c in cases),
        "extraction_problems": sum(bool(c["problem"]) for c in cases),
        "wall_seconds": round(wall, 1),
    }
    m["bars"] = {k: {"bar": v, "value": m[k], "met": m[k] is not None and (m[k] <= v if k in (
        "auto_approved_error", "false_flag_rate") else m[k] >= v)} for k, v in BARS.items()}
    modes = sorted({c["mode"] for c in cases if c["mode"]})
    return {"run_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "cases_evaluated": len(cases),
            "counts": {cat: len(by(cat)) for cat in ("clean", "degraded", "adversarial")},
            "extraction_mode": ",".join(modes), "model": ",".join(sorted({c["model"] for c in cases if c["model"]})),
            "reference_date": manifest.get("reference_date"), "metrics": m, "cases": cases}


def pct(x) -> str:
    return "  n/a" if x is None else f"{100 * x:5.1f}%"


def report(res: dict) -> str:
    m = res["metrics"]
    out = [f"invoiceflow eval  {res['run_at']}  mode={res['extraction_mode']}  model={res['model']}  "
           f"cases={res['cases_evaluated']} {res['counts']}"]
    if "offline" in res["extraction_mode"]:
        out.append("NOTE: offline mode - fields come from the rule-based stand-in, not from Claude. Field accuracy "
                   "here measures the stand-in on layouts it was written for; the routing metrics are real.")
    out += ["", f"{'field':16s} {'clean':>7s} {'degraded':>9s}", "-" * 34]
    for f in EVAL_FIELDS:
        out.append(f"{f:16s} {pct(m['field_accuracy']['clean'][f]):>7s} {pct(m['field_accuracy']['degraded'][f]):>9s}")
    out += ["-" * 34,
            f"{'all critical ok':16s} {pct(m['critical_accuracy_clean']):>7s} {pct(m['critical_accuracy_degraded']):>9s}",
            f"{'touchless':16s} {pct(m['touchless_rate_clean']):>7s} {pct(m['touchless_rate_degraded']):>9s}", "",
            f"touchless rate (all processed)     {pct(m['touchless_rate_all'])}",
            f"auto-approved error ({m['auto_approved_count']} auto-approved) {pct(m['auto_approved_error'])}",
            f"flag recall (planted problems)     {pct(m['flag_recall'])}   right reason: {pct(m['reason_recall'])}",
            f"false-flag rate (correct + clean)  {pct(m['false_flag_rate'])}",
            f"seconds per invoice                {m['seconds_per_invoice_mean']} mean, {m['seconds_per_invoice_max']} max "
            f"(latency incl. queueing); throughput {m['wall_seconds'] / max(res['cases_evaluated'], 1):.2f}s per file",
            f"cost per invoice                   ${m['cost_per_invoice_usd']:.4f}",
            f"failed / extraction problems       {m['failed']} / {m['extraction_problems']}", "",
            "bars: " + ", ".join(f"{k} {'MET' if v['met'] else 'MISSED'}" for k, v in m["bars"].items()), "",
            f"{'case':6s} {'expected':14s} {'got':14s} {'reasons':24s} description"]
    for c in res["cases"]:
        if c["category"] == "adversarial" or c["status"] != c["expected_status"] or c["wrong"]:
            ok = c["status"] == c["expected_status"] and set(c["expected_reasons"]) <= set(c["reasons"])
            out.append(f"{c['case_id']:6s} {c['expected_status'] + ' ' + ','.join(c['expected_reasons']):14s} "
                       f"{c['status']:14s} {','.join(c['reasons']):24s} {'ok ' if ok else 'BAD'} {c['description']}"
                       + (f"  wrong={c['wrong']}" if c["wrong"] and c["category"] != "adversarial" else ""))
    return "\n".join(out)


def save(res: dict):
    RESULTS_DIR.mkdir(exist_ok=True)
    (RESULTS_DIR / "latest.json").write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
    line = {k: res[k] for k in ("run_at", "extraction_mode", "model", "cases_evaluated")}
    line.update({k: v for k, v in res["metrics"].items() if k not in ("field_accuracy", "bars")})
    with (RESULTS_DIR / "history.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(line) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="invoiceflow eval")
    ap.add_argument("--data", default=str(config.ROOT / "data" / "labelled"))
    ap.add_argument("--concurrency", type=int, default=config.WORKER_CONCURRENCY)
    args = ap.parse_args(argv)
    res = evaluate(Path(args.data), args.concurrency)
    save(res)
    print(report(res))
    print(f"\nsaved {RESULTS_DIR / 'latest.json'} and appended {RESULTS_DIR / 'history.jsonl'}")


if __name__ == "__main__":
    main()
