import { useCallback, useEffect, useState } from "react";
import { api, type Listing, type Metrics, type Mode, type Status } from "./api";
import Review from "./Review";
import { Icon, LOGO } from "./icons";

export const STATUS_STYLE: Record<Status, string> = {
  queued: "bg-slate-200 text-slate-700", extracting: "bg-brand-100 text-brand-800",
  auto_approved: "bg-emerald-100 text-emerald-800", approved: "bg-emerald-200 text-emerald-900",
  needs_review: "bg-amber-100 text-amber-900", rejected: "bg-rose-100 text-rose-800", failed: "bg-rose-200 text-rose-900",
};
export const StatusBadge = ({ s }: { s: Status }) => (
  <span className={`rounded px-2 py-0.5 text-xs font-medium ${STATUS_STYLE[s]}`}>{s.replace("_", " ")}</span>
);
export const ModeBadge = ({ m }: { m: Mode | null }) =>
  m === "offline" ? (
    <span title="Extracted by the rule-based offline stand-in, not by Claude"
      className="rounded border border-amber-400 bg-amber-50 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-amber-800">
      offline
    </span>
  ) : m === "claude" ? (
    <span className="rounded border border-violet-300 bg-violet-50 px-1.5 py-0.5 text-[10px] font-semibold uppercase text-violet-800">
      claude
    </span>
  ) : null;

function useHash() {
  const [hash, setHash] = useState(location.hash || "#/");
  useEffect(() => {
    const on = () => setHash(location.hash || "#/");
    addEventListener("hashchange", on);
    return () => removeEventListener("hashchange", on);
  }, []);
  return hash;
}

export default function App() {
  const hash = useHash();
  const [health, setHealth] = useState<{ mode: Mode; model: string; ocr_engine: string } | null>(null);
  const [actor, setActor] = useState(() => localStorage.getItem("reviewer") || "reviewer");
  useEffect(() => { api.health().then(setHealth).catch(() => setHealth(null)); }, []);
  useEffect(() => { localStorage.setItem("reviewer", actor); }, [actor]);
  const invoiceId = hash.match(/^#\/invoice\/(\d+)/)?.[1];

  return (
    <div className="min-h-screen">
      {health?.mode === "offline" && (
        <div className="bg-amber-400 px-4 py-1.5 text-center text-sm font-semibold text-amber-950" role="status">
          OFFLINE MODE: fields are extracted by the rule-based stand-in ({health.model}), not by Claude.
          Set ANTHROPIC_API_KEY (or run ant auth login) to use the model.
        </div>
      )}
      <header className="flex items-center gap-6 border-b-4 border-brand-500 bg-slate-900 px-6 py-3 text-white">
        <a href="#/" className="flex items-center gap-2 font-display text-lg font-bold"><img src={LOGO} alt="" className="size-7" />invoiceflow</a>
        <nav className="flex gap-4 text-sm">
          <a href="#/" className={`inline-flex items-center gap-1.5 ${!invoiceId && hash !== "#/metrics" ? "font-semibold text-brand-300" : "text-slate-300 hover:text-white"}`}><Icon name="inbox" />Inbox</a>
          <a href="#/metrics" className={`inline-flex items-center gap-1.5 ${hash === "#/metrics" ? "font-semibold text-brand-300" : "text-slate-300 hover:text-white"}`}><Icon name="chart" />Metrics</a>
        </nav>
        <span className="ml-auto text-xs text-slate-300">
          {health ? <>model {health.model} · OCR {health.ocr_engine}</> : "backend not reachable"}
        </span>
        <label className="text-sm text-slate-300">
          Reviewer{" "}
          <input value={actor} onChange={(e) => setActor(e.target.value)} maxLength={64}
            className="ml-1 w-32 rounded border border-slate-600 bg-slate-800 px-2 text-white py-0.5" />
        </label>
      </header>
      <main className="p-6">
        {invoiceId ? <Review id={Number(invoiceId)} actor={actor.trim() || "reviewer"} />
          : hash === "#/metrics" ? <MetricsPage /> : <Inbox />}
      </main>
    </div>
  );
}

const FILTERS: (Status | "all")[] = ["all", "needs_review", "auto_approved", "approved", "rejected", "failed", "queued", "extracting"];

function Inbox() {
  const [data, setData] = useState<Listing | null>(null);
  const [filter, setFilter] = useState<Status | "all">(() => (sessionStorage.getItem("filter") as Status) || "all");
  const [reason, setReason] = useState("");
  const [drag, setDrag] = useState(false);
  const [notes, setNotes] = useState<string[]>([]);
  const load = useCallback(() => api.list().then(setData), []);
  useEffect(() => { load(); }, [load]);
  useEffect(() => { sessionStorage.setItem("filter", filter); }, [filter]);
  const busy = data?.invoices.some((i) => i.status === "queued" || i.status === "extracting");
  useEffect(() => {
    if (!busy) return;
    const t = setInterval(load, 1500);
    return () => clearInterval(t);
  }, [busy, load]);

  const upload = async (files: File[]) => {
    if (!files.length) return;
    const r = await api.upload(files);
    setNotes(r.results.filter((x) => x.error || x.message).map((x) => `${x.filename}: ${x.error ?? x.message}`));
    load();
  };
  const rows = (data?.invoices ?? []).filter((i) => (filter === "all" || i.status === filter)
    && (!reason || i.reasons.includes(reason)));
  const allReasons = [...new Set((data?.invoices ?? []).flatMap((i) => i.reasons))].sort();

  return (
    <div className="space-y-4">
      <div onDragOver={(e) => { e.preventDefault(); setDrag(true); }} onDragLeave={() => setDrag(false)}
        onDrop={(e) => { e.preventDefault(); setDrag(false); upload([...e.dataTransfer.files]); }}
        className={`rounded-lg border-2 border-dashed p-6 text-center text-sm ${drag ? "border-brand-500 bg-brand-50" : "border-slate-300 bg-white"}`}>
        <Icon name="receipt" className="mx-auto mb-1 block! size-7 text-slate-400" />
        Drop invoices here (PDF, PNG, JPEG) or{" "}
        <label className="cursor-pointer text-brand-700 underline">
          choose files
          <input type="file" multiple accept=".pdf,.png,.jpg,.jpeg" className="hidden"
            onChange={(e) => { upload([...(e.target.files ?? [])]); e.target.value = ""; }} />
        </label>
        {notes.map((n) => <div key={n} className="mt-1 text-rose-700">{n}</div>)}
      </div>

      <div className="flex flex-wrap items-center gap-2 text-sm">
        {FILTERS.map((f) => (
          <button key={f} onClick={() => setFilter(f)}
            className={`rounded-full border px-3 py-1 ${filter === f ? "border-brand-700 bg-brand-700 text-white" : "border-slate-300 bg-white"}`}>
            {f.replace("_", " ")} {f === "all" ? data?.invoices.length ?? 0 : data?.counts[f] ?? 0}
          </button>
        ))}
        <select value={reason} onChange={(e) => setReason(e.target.value)} className="rounded border border-slate-300 px-2 py-1">
          <option value="">any reason</option>
          {allReasons.map((r) => <option key={r}>{r}</option>)}
        </select>
        <span className="ml-auto flex gap-3">
          <a className="inline-flex items-center gap-1.5 text-brand-700 underline" href="/api/export.csv"><Icon name="download" />Export CSV</a>
          <a className="inline-flex items-center gap-1.5 text-brand-700 underline" href="/api/export.json"><Icon name="download" />Export JSON</a>
        </span>
      </div>

      <table className="w-full overflow-hidden rounded-lg bg-white text-sm shadow-sm">
        <thead className="bg-slate-100 text-left text-xs uppercase text-slate-500">
          <tr>{["#", "File", "Vendor", "Number", "Date", "Total", "Status", "Reasons", ""].map((h) => <th key={h} className="px-3 py-2">{h}</th>)}</tr>
        </thead>
        <tbody>
          {rows.map((i) => (
            <tr key={i.id} className="cursor-pointer border-t border-slate-100 hover:bg-slate-50"
              onClick={() => { location.hash = `#/invoice/${i.id}`; }}>
              <td className="px-3 py-2 text-slate-400">{i.id}</td>
              <td className="px-3 py-2">{i.filename}</td>
              <td className="px-3 py-2">{i.vendor ?? "-"}</td>
              <td className="px-3 py-2 font-mono">{i.number ?? "-"}</td>
              <td className="px-3 py-2 font-mono">{i.date ?? "-"}</td>
              <td className="px-3 py-2 text-right font-mono">{i.total ? `${i.total} ${i.currency ?? ""}` : "-"}</td>
              <td className="px-3 py-2"><StatusBadge s={i.status} /></td>
              <td className="px-3 py-2 font-mono text-xs text-rose-700">{i.reasons.join(" ") || (i.error ?? "")}</td>
              <td className="px-3 py-2"><ModeBadge m={i.extraction_mode} /></td>
            </tr>
          ))}
          {!rows.length && <tr><td colSpan={9} className="px-3 py-8 text-center text-slate-400">No invoices</td></tr>}
        </tbody>
      </table>
    </div>
  );
}

const pct = (v: unknown) => (typeof v === "number" ? `${(v * 100).toFixed(1)}%` : "-");

function MetricsPage() {
  const [m, setM] = useState<Metrics | null>(null);
  useEffect(() => { api.metrics().then(setM); }, []);
  if (!m) return <p>Loading...</p>;
  const maxDay = Math.max(1, ...m.per_day.map((d) => d.count));
  const ev = m.last_eval;
  const stat = (label: string, value: string) => (
    <div className="rounded-lg bg-white p-4 shadow-sm">
      <div className="text-xs uppercase text-slate-500">{label}</div>
      <div className="mt-1 text-2xl font-semibold">{value}</div>
    </div>
  );
  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 gap-4 md:grid-cols-5">
        {stat("processed", String(m.processed))}
        {stat("touchless rate", pct(m.touchless_rate))}
        {stat("in review now", String(m.counts.needs_review ?? 0))}
        {stat("avg cost / invoice", m.avg_cost_usd == null ? "-" : `$${m.avg_cost_usd.toFixed(4)}`)}
        {stat("avg seconds / invoice", m.avg_seconds == null ? "-" : m.avg_seconds.toFixed(2))}
      </div>
      <div className="grid gap-6 md:grid-cols-2">
        <section className="rounded-lg bg-white p-4 shadow-sm">
          <h2 className="mb-3 flex items-center gap-2 font-semibold"><Icon name="chart" className="size-5" />Processed per day</h2>
          {m.per_day.map((d) => (
            <div key={d.day} className="flex items-center gap-2 text-sm">
              <span className="w-24 font-mono text-xs">{d.day}</span>
              <div className="h-3 rounded bg-brand-500" style={{ width: `${(d.count / maxDay) * 70}%` }} />
              <span>{d.count}</span>
            </div>
          ))}
        </section>
        <section className="rounded-lg bg-white p-4 shadow-sm">
          <h2 className="mb-3 flex items-center gap-2 font-semibold"><Icon name="eye" className="size-5" />Top review reasons (first routing)</h2>
          {m.top_reasons.length ? m.top_reasons.map((r) => (
            <div key={r.rule_id} className="flex justify-between border-b border-slate-100 py-1 text-sm">
              <span className="font-mono">{r.rule_id}</span>
              <span>{r.count}</span>
            </div>
          )) : <p className="text-sm text-slate-400">none</p>}
        </section>
      </div>
      <section className="rounded-lg bg-white p-4 shadow-sm">
        <h2 className="mb-1 flex items-center gap-2 font-semibold"><Icon name="ground" className="size-5" />Field accuracy from the last eval</h2>
        {!ev ? <p className="text-sm text-slate-400">No eval run yet (uv run invoiceflow eval).</p> : (
          <>
            <p className="mb-3 text-xs text-slate-500">
              {ev.run_at} · {ev.cases_evaluated} cases · mode <ModeBadge m={ev.extraction_mode} /> {ev.model}
              {ev.extraction_mode === "offline" && " (stand-in accuracy on its own synthetic layouts; not a model result)"}
            </p>
            <table className="text-sm">
              <thead><tr><th className="pr-6 text-left">field</th>{Object.keys(ev.metrics.field_accuracy).map((c) => <th key={c} className="pr-6 text-right">{c}</th>)}</tr></thead>
              <tbody>
                {Object.keys(Object.values(ev.metrics.field_accuracy)[0] ?? {}).map((f) => (
                  <tr key={f}><td className="pr-6 font-mono">{f}</td>
                    {Object.values(ev.metrics.field_accuracy).map((cat, i) => <td key={i} className="pr-6 text-right">{pct(cat[f])}</td>)}</tr>
                ))}
              </tbody>
            </table>
            <p className="mt-3 text-sm">
              touchless {pct(ev.metrics.touchless_rate_all)} · auto-approved error {pct(ev.metrics.auto_approved_error)} ·
              flag recall {pct(ev.metrics.flag_recall)} · false flags {pct(ev.metrics.false_flag_rate)}
            </p>
          </>
        )}
      </section>
    </div>
  );
}
