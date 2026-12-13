import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, type Detail, type Field, type Rule } from "./api";
import { ModeBadge, StatusBadge } from "./App";
import { Icon } from "./icons";

const LABEL: Record<string, string> = {
  vendor_name: "Vendor", vendor_tax_id: "Vendor tax id", vendor_address: "Vendor address", customer_name: "Customer",
  customer_tax_id: "Customer tax id", invoice_number: "Invoice number", po_number: "PO number",
  invoice_date: "Invoice date", due_date: "Due date", currency: "Currency", subtotal: "Subtotal",
  tax_amount: "Tax", total: "Total",
};
const SEV: Record<string, string> = {
  fail: "text-rose-700", reject: "text-rose-700", warn: "text-amber-700", pass: "text-emerald-700", skip: "text-slate-400",
};
type State = "red" | "amber" | "grey" | "ok";
const fieldState = (f: Field, rules: Rule[]): State => {
  const sev = rules.filter((r) => r.field === f.field).map((r) => r.severity);
  if (sev.includes("fail") || sev.includes("reject")) return "red";
  if (sev.includes("warn")) return "amber";
  if (f.grounded === false && !f.edited) return "grey";
  return "ok";
};
const INPUT: Record<State, string> = {
  red: "border-rose-500 bg-rose-50", amber: "border-amber-500 bg-amber-50", grey: "border-slate-400 bg-slate-100 text-slate-600",
  ok: "border-slate-300 bg-white",
};
const BOX: Record<State, string> = {
  red: "border-rose-500", amber: "border-amber-500", grey: "border-slate-500", ok: "border-brand-500/60",
};

export default function Review({ id, actor }: { id: number; actor: string }) {
  const [d, setD] = useState<Detail | null>(null);
  const [page, setPage] = useState(1);
  const [zoom, setZoom] = useState(1);
  const [hover, setHover] = useState<string | null>(null);
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const [override, setOverride] = useState("");
  const [reason, setReason] = useState("");
  const [msg, setMsg] = useState<string | null>(null);
  const inputs = useRef<Record<string, HTMLInputElement | null>>({});
  const overrideRef = useRef<HTMLInputElement | null>(null);

  const load = useCallback(() => api.get(id).then((x) => { setD(x); setDrafts({}); }).catch((e) => setMsg(String(e))), [id]);
  useEffect(() => { setPage(1); setMsg(null); setOverride(""); setReason(""); load(); }, [id, load]);
  useEffect(() => {  // still being processed: poll
    if (!d || (d.status !== "queued" && d.status !== "extracting")) return;
    const t = setTimeout(load, 1500);
    return () => clearTimeout(t);
  }, [d, load]);

  const editable = d?.status === "needs_review";
  const fails = (d?.rules ?? []).filter((r) => r.severity === "fail" || r.severity === "reject");

  const run = async (fn: () => Promise<unknown>, after?: () => void) => {
    setMsg(null);
    try { await fn(); after ? after() : load(); } catch (e) {
      const detail = e instanceof ApiError ? e.detail : null;
      const failed = (detail as { failed_rules?: Rule[] })?.failed_rules;
      setMsg(failed ? `Blocked by: ${failed.map((r) => `${r.rule_id} ${r.message}`).join("; ")}` : String((e as Error).message));
    }
  };
  const nextInvoice = async () => {
    const queue = (await api.list()).invoices.filter((i) => i.status === "needs_review" && i.id !== id).map((i) => i.id);
    const next = queue.find((x) => x > id) ?? queue[0];
    location.hash = next ? `#/invoice/${next}` : "#/";
  };
  const save = (f: Field) => {
    const v = drafts[f.field];
    if (v === undefined || v === (f.final_value ?? "")) return Promise.resolve();
    return run(() => api.edit(id, { [f.field]: v.trim() === "" ? null : v.trim() }, actor));
  };
  const approve = () => {
    if (fails.length && !override.trim()) {
      setMsg("A failed rule remains: fix the field, or type an override reason to approve anyway.");
      overrideRef.current?.focus();
      return;
    }
    run(() => api.approve(id, actor, override.trim() || undefined), nextInvoice);
  };

  // keyboard: f = next flagged field, n = next invoice, a = approve, Esc = inbox; Enter in a field saves and moves on
  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      if (!d || e.ctrlKey || e.metaKey || e.altKey) return;
      const tag = (e.target as HTMLElement).tagName;
      if (tag === "INPUT" || tag === "TEXTAREA") return;
      if (e.key === "Escape") location.hash = "#/";
      else if (e.key === "n") nextInvoice();
      else if (e.key === "a" && editable) approve();
      else if (e.key === "f") {
        const flagged = d.fields.filter((f) => fieldState(f, d.rules) !== "ok");
        (inputs.current[(flagged[0] ?? d.fields[0])?.field] ?? null)?.focus();
        e.preventDefault();
      }
    };
    addEventListener("keydown", on);
    return () => removeEventListener("keydown", on);
  });

  if (!d) return <p>{msg ?? "Loading..."}</p>;
  const pg = d.pages.find((p) => p.page_no === page) ?? d.pages[0];
  const order = d.fields.map((f) => f.field);
  const focusNext = (field: string) => inputs.current[order[(order.indexOf(field) + 1) % order.length]]?.focus();

  const fieldRow = (f: Field) => {
    const st = fieldState(f, d.rules);
    const rules = d.rules.filter((r) => r.field === f.field && r.severity !== "pass" && r.severity !== "skip");
    return (
      <div key={f.field} className={`rounded px-2 py-1.5 ${hover === f.field ? "bg-yellow-50" : ""}`}
        onMouseEnter={() => { setHover(f.field); const p = f.boxes[0]?.page; if (p && p !== page) setPage(p); }}
        onMouseLeave={() => setHover(null)}>
        <div className="flex items-center gap-2">
          <label htmlFor={`f-${f.field}`} className="w-32 shrink-0 text-xs text-slate-600">{LABEL[f.field] ?? f.field}</label>
          <input id={`f-${f.field}`} ref={(el) => { inputs.current[f.field] = el; }} disabled={!editable}
            value={drafts[f.field] ?? f.final_value ?? ""} placeholder="(empty)"
            onChange={(e) => setDrafts({ ...drafts, [f.field]: e.target.value })}
            onFocus={() => setHover(f.field)} onBlur={() => save(f)}
            onKeyDown={(e) => { if (e.key === "Enter") { e.preventDefault(); save(f); focusNext(f.field); } }}
            className={`w-full rounded border px-2 py-1 font-mono text-sm ${INPUT[st]}`} />
          {f.edited && <span className="text-[10px] font-semibold uppercase text-violet-700">edited</span>}
        </div>
        <div className="ml-34 pl-0.5 text-[11px] text-slate-500">
          {f.evidence ? <>evidence “{f.evidence}”{f.page ? ` p${f.page}` : ""}</> : "no evidence"}
          {f.confidence && f.confidence !== "high" && <> · {f.confidence} confidence</>}
          {f.edited && <> · AI value: {f.ai_value ?? "(empty)"}</>}
          {f.grounded === false && !f.edited && <span className="text-slate-700"> · not found on the page{f.ground_note ? `: ${f.ground_note}` : ""}</span>}
          {rules.map((r, i) => <div key={i} className={SEV[r.severity]}>{r.rule_id} {r.message}</div>)}
        </div>
      </div>
    );
  };

  return (
    <div className="grid gap-6 lg:grid-cols-[minmax(0,1fr)_32rem]">
      <section className="rounded-lg bg-white p-3 shadow-sm">
        <div className="mb-2 flex items-center gap-2 text-sm">
          {d.pages.map((p) => (
            <button key={p.page_no} onClick={() => setPage(p.page_no)}
              className={`rounded px-2 py-0.5 ${p.page_no === pg?.page_no ? "bg-brand-700 text-white" : "bg-slate-100"}`}>p{p.page_no}</button>
          ))}
          <span className="ml-2 text-xs text-slate-500">
            {pg && (pg.source === "ocr" ? `OCR ${pg.ocr_engine} · mean conf ${pg.ocr_mean_conf?.toFixed(3)}${pg.rotation ? ` · rotated ${pg.rotation}°` : ""}` : "digital text layer")}
          </span>
          <span className="ml-auto flex gap-1">
            <button className="rounded bg-slate-100 px-2" aria-label="Zoom out" onClick={() => setZoom((z) => Math.max(0.5, z - 0.25))}><Icon name="minus" className="size-3.5" /></button>
            <button className="rounded bg-slate-100 px-2" onClick={() => setZoom(1)}>{Math.round(zoom * 100)}%</button>
            <button className="rounded bg-slate-100 px-2" aria-label="Zoom in" onClick={() => setZoom((z) => Math.min(4, z + 0.25))}><Icon name="plus" className="size-3.5" /></button>
          </span>
        </div>
        {pg ? (
          <div className="max-h-[80vh] overflow-auto rounded border border-slate-200">
            <div className="relative" style={{ width: `${zoom * 100}%` }}>
              <img src={pg.image_url} alt={`page ${pg.page_no}`} className="block w-full select-none" draggable={false} />
              {d.fields.flatMap((f) => f.boxes.filter((b) => b.page === pg.page_no).map((b, i) => (
                <div key={`${f.field}-${i}`} title={LABEL[f.field]}
                  className={`absolute border-2 ${hover === f.field ? "border-yellow-500 bg-yellow-300/40" : `${BOX[fieldState(f, d.rules)]} ${hover ? "opacity-20" : ""}`}`}
                  style={{
                    left: `${(b.b[0] / pg.width) * 100}%`, top: `${(b.b[1] / pg.height) * 100}%`,
                    width: `${((b.b[2] - b.b[0]) / pg.width) * 100}%`, height: `${((b.b[3] - b.b[1]) / pg.height) * 100}%`,
                  }} />
              )))}
            </div>
          </div>
        ) : <p className="text-sm text-slate-400">No page image (file not processed yet).</p>}
      </section>

      <section className="space-y-4">
        <div className="rounded-lg bg-white p-4 shadow-sm">
          <div className="flex items-center gap-2">
            <a href="#/" className="inline-flex items-center gap-1.5 text-sm text-brand-700"><Icon name="back" />Inbox</a>
            <h1 className="truncate font-semibold">#{d.id} {d.filename}</h1>
            <StatusBadge s={d.status} /><ModeBadge m={d.extraction_mode ?? d.mode} />
          </div>
          <p className="mt-1 text-xs text-slate-500">
            {d.doc_type ?? "-"} · model {d.model ?? "-"} · {d.seconds?.toFixed(2) ?? "-"} s · ${(d.cost_usd ?? 0).toFixed(4)}
            {d.reviewed_by && <> · last decision by {d.reviewed_by}</>}
          </p>
          {d.error && <p className="mt-2 text-sm text-rose-700">Error: {d.error}</p>}
          {d.extraction_problem && <p className="mt-2 text-sm text-rose-700">Extraction problem: {d.extraction_problem}</p>}
          {d.reasons.length > 0 && (
            <ul className="mt-2 space-y-0.5 text-sm">
              {d.reasons.map((r, i) => <li key={i} className={SEV[r.severity]}><b className="font-mono">{r.rule_id}</b>{r.field ? ` ${r.field}` : ""}: {r.message}</li>)}
            </ul>
          )}
        </div>

        {(["header", "amounts"] as const).map((g) => (
          <div key={g} className="rounded-lg bg-white p-3 shadow-sm">
            <h2 className="mb-1 flex items-center gap-1.5 text-xs font-semibold uppercase text-slate-500"><Icon name={g === "header" ? "receipt" : "calc"} />{g}</h2>
            {d.fields.filter((f) => f.group === g).map(fieldRow)}
          </div>
        ))}

        <div className="rounded-lg bg-white p-3 shadow-sm text-sm">
          <h2 className="mb-1 flex items-center gap-1.5 text-xs font-semibold uppercase text-slate-500"><Icon name="plan" />lines</h2>
          <table className="w-full font-mono text-xs">
            <tbody>
              {d.line_items.map((l, i) => (
                <tr key={i} className="border-t border-slate-100"><td className="py-0.5 font-sans">{l.description}</td>
                  <td className="text-right">{l.quantity}</td><td className="text-right">{l.unit_price}</td><td className="text-right">{l.amount}</td></tr>
              ))}
              {d.tax_breakdown.map((t, i) => (
                <tr key={`t${i}`} className="border-t border-slate-100 text-slate-500"><td className="font-sans">tax {t.rate_percent}%</td>
                  <td /><td className="text-right">{t.base}</td><td className="text-right">{t.amount}</td></tr>
              ))}
            </tbody>
          </table>
          {d.issues.length > 0 && (
            <ul className="mt-2 text-xs text-amber-800">{d.issues.map((x, i) => <li key={i}>extractor note on {x.field}: {x.problem}</li>)}</ul>
          )}
        </div>

        <div className="rounded-lg bg-white p-4 shadow-sm">
          {msg && <p className="mb-2 text-sm text-rose-700">{msg}</p>}
          {editable && (
            <div className="space-y-2">
              {fails.length > 0 && (
                <input ref={overrideRef} value={override} onChange={(e) => setOverride(e.target.value)} maxLength={500}
                  placeholder="Override reason (required to approve while a rule fails)"
                  className="w-full rounded border border-rose-300 px-2 py-1 text-sm" />
              )}
              <div className="flex gap-2">
                <button onClick={approve} className="inline-flex items-center gap-1.5 rounded bg-emerald-600 px-4 py-1.5 text-sm font-semibold text-white">
                  <Icon name="stamp" />
                  {fails.length ? "Approve with override" : "Approve"} (a)
                </button>
                <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Reject reason" maxLength={500}
                  className="flex-1 rounded border border-slate-300 px-2 py-1 text-sm" />
                <button disabled={!reason.trim()} onClick={() => run(() => api.reject(id, actor, reason.trim()), nextInvoice)}
                  className="inline-flex items-center gap-1.5 rounded bg-rose-600 px-4 py-1.5 text-sm font-semibold text-white disabled:opacity-40"><Icon name="cross" />Reject</button>
              </div>
            </div>
          )}
          {(d.status === "approved" || d.status === "auto_approved" || d.status === "rejected") && (
            <div className="flex gap-2">
              <input value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Reason to reopen" maxLength={500}
                className="flex-1 rounded border border-slate-300 px-2 py-1 text-sm" />
              <button onClick={() => run(() => api.reopen(id, actor, reason.trim()))}
                className="inline-flex items-center gap-1.5 rounded bg-brand-700 px-4 py-1.5 text-sm font-semibold text-white"><Icon name="reopen" />Reopen for review</button>
            </div>
          )}
          {d.status === "failed" && (
            <button onClick={() => run(() => api.retry(id, actor))}
              className="inline-flex items-center gap-1.5 rounded bg-brand-700 px-4 py-1.5 text-sm font-semibold text-white"><Icon name="retry" />Retry processing</button>
          )}
          <p className="mt-2 text-[11px] text-slate-500">Keys: f next flagged field · Enter save and next field · a approve · n next invoice · Esc inbox</p>
        </div>

        <details className="rounded-lg bg-white p-3 shadow-sm text-sm">
          <summary className="cursor-pointer text-xs font-semibold uppercase text-slate-500">all rules ({d.rules.length})</summary>
          {d.rules.map((r, i) => (
            <div key={i} className={`font-mono text-xs ${SEV[r.severity]}`}>{r.rule_id} {r.severity} {r.field ?? ""}: <span className="font-sans">{r.message}</span></div>
          ))}
        </details>

        <div className="rounded-lg bg-white p-3 shadow-sm text-xs">
          <h2 className="mb-1 flex items-center gap-1.5 font-semibold uppercase text-slate-500"><Icon name="clock" />audit trail</h2>
          {d.audit.map((a, i) => (
            <div key={i} className="border-t border-slate-100 py-0.5">
              <span className="text-slate-400">{a.at}</span> <b>{a.actor}</b> {a.action}
              {a.field && <> {a.field}: “{a.old_value ?? ""}” &rarr; “{a.new_value ?? ""}”</>}
              {!a.field && a.new_value && <> &rarr; {a.new_value}</>}
              {a.note && <span className="text-slate-500"> ({a.note})</span>}
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}
