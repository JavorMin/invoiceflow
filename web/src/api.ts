// Types and calls for the FastAPI backend (invoiceflow/main.py). Every call here is exercised by tests/test_api.py.
export type Mode = "claude" | "offline";
export type Status = "queued" | "extracting" | "auto_approved" | "needs_review" | "approved" | "rejected" | "failed";
export type Severity = "pass" | "skip" | "warn" | "fail" | "reject";

export interface Row {
  id: number; status: Status; doc_type: string | null; extraction_mode: Mode | null; currency: string | null;
  error: string | null; filename: string; received_at: string; vendor: string | null; number: string | null;
  date: string | null; total: string | null; reasons: string[];
}
export interface Listing { mode: Mode; model: string; counts: Record<string, number>; invoices: Row[] }
export interface Box { page: number; b: [number, number, number, number] }
export interface Field {
  field: string; group: "header" | "amounts"; ai_value: string | null; final_value: string | null;
  evidence: string | null; page: number | null; boxes: Box[]; ground_note: string | null;
  confidence: string | null; grounded: boolean | null; edited: boolean;
}
export interface Rule { rule_id: string; field: string | null; severity: Severity; message: string; blocking: number }
export interface Audit {
  actor: string; action: string; field: string | null; old_value: string | null; new_value: string | null;
  note: string | null; at: string;
}
export interface PageInfo {
  page_no: number; width: number; height: number; source: string; ocr_engine: string | null;
  ocr_mean_conf: number | null; rotation: number; image_url: string;
}
export interface Detail {
  id: number; status: Status; doc_type: string | null; mode: Mode; extraction_mode: Mode | null; model: string | null;
  cost_usd: number | null; seconds: number | null; error: string | null; extraction_problem: string | null;
  filename: string; received_at: string; reviewed_by: string | null; reviewed_at: string | null;
  pages: PageInfo[]; fields: Field[]; rules: Rule[]; reasons: Rule[]; audit: Audit[];
  line_items: { description: string | null; quantity: string | null; unit_price: string | null; amount: string | null }[];
  tax_breakdown: { rate_percent: string | null; base: string | null; amount: string | null }[];
  issues: { field: string; problem: string }[];
}
export interface Metrics {
  mode: Mode; model: string; counts: Record<string, number>; processed: number; touchless_rate: number | null;
  top_reasons: { rule_id: string; count: number }[]; per_day: { day: string; count: number }[];
  avg_cost_usd: number | null; total_cost_usd: number | null; avg_seconds: number | null;
  last_eval: null | {
    run_at: string; extraction_mode: Mode; model: string; cases_evaluated: number;
    metrics: Record<string, unknown> & { field_accuracy: Record<string, Record<string, number>> };
  };
}

export class ApiError extends Error {
  constructor(public status: number, public detail: unknown) {
    super(typeof detail === "string" ? detail : (detail as { message?: string })?.message ?? `HTTP ${status}`);
  }
}

async function call<T>(url: string, init?: RequestInit): Promise<T> {
  const r = await fetch(url, init);
  const body = await r.json().catch(() => null);
  if (!r.ok) throw new ApiError(r.status, body?.detail ?? body);
  return body as T;
}
const send = (method: string, body: unknown): RequestInit => ({
  method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
});

export const api = {
  health: () => call<{ mode: Mode; model: string; ocr_engine: string }>("/health"),
  list: () => call<Listing>("/api/invoices"),
  get: (id: number) => call<Detail>(`/api/invoices/${id}`),
  upload: (files: File[]) => {
    const fd = new FormData();
    files.forEach((f) => fd.append("files", f));
    return call<{ results: { filename: string; status?: string; error?: string; message?: string }[] }>(
      "/api/invoices", { method: "POST", body: fd });
  },
  edit: (id: number, fields: Record<string, string | null>, actor: string) =>
    call<{ rules: Rule[] }>(`/api/invoices/${id}/fields`, send("PATCH", { fields, actor })),
  approve: (id: number, actor: string, override_reason?: string) =>
    call<{ status: Status }>(`/api/invoices/${id}/approve`, send("POST", { actor, override_reason })),
  reject: (id: number, actor: string, reason: string) =>
    call<{ status: Status }>(`/api/invoices/${id}/reject`, send("POST", { actor, reason })),
  reopen: (id: number, actor: string, reason: string) =>
    call<{ status: Status }>(`/api/invoices/${id}/reopen`, send("POST", { actor, reason })),
  retry: (id: number, actor: string) => call<{ status: Status }>(`/api/invoices/${id}/retry`, send("POST", { actor })),
  metrics: () => call<Metrics>("/api/metrics"),
};
