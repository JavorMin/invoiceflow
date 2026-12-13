"""SQLite schema and a connection helper (one file, WAL mode)."""
import contextlib
import json
import sqlite3

from invoiceflow import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents(
  id INTEGER PRIMARY KEY, filename TEXT NOT NULL, sha256 TEXT NOT NULL UNIQUE, mime TEXT NOT NULL,
  n_pages INTEGER, source TEXT, path TEXT NOT NULL, received_at TEXT NOT NULL DEFAULT (datetime('now')));
CREATE TABLE IF NOT EXISTS pages(
  document_id INTEGER NOT NULL REFERENCES documents(id), page_no INTEGER NOT NULL, image_path TEXT,
  width INTEGER, height INTEGER, text TEXT, words_json TEXT, ocr_engine TEXT, ocr_mean_conf REAL, rotation INTEGER,
  PRIMARY KEY(document_id, page_no));
CREATE TABLE IF NOT EXISTS invoices(
  id INTEGER PRIMARY KEY, document_id INTEGER NOT NULL REFERENCES documents(id),
  status TEXT NOT NULL CHECK(status IN ('queued','extracting','auto_approved','needs_review','approved','rejected','failed')),
  doc_type TEXT, extracted_json TEXT, final_json TEXT, extraction_mode TEXT, model TEXT, prompt_version TEXT,
  input_tokens INTEGER, output_tokens INTEGER, cost_usd REAL, seconds REAL, error TEXT, extraction_problem TEXT,
  vendor_key TEXT, number_key TEXT, seq INTEGER, total_minor INTEGER, currency TEXT,
  created_at TEXT NOT NULL DEFAULT (datetime('now')), processed_at TEXT, reviewed_by TEXT, reviewed_at TEXT);
CREATE INDEX IF NOT EXISTS invoices_dupe ON invoices(vendor_key, number_key);
CREATE TABLE IF NOT EXISTS field_values(
  invoice_id INTEGER NOT NULL REFERENCES invoices(id), field TEXT NOT NULL, ai_value TEXT, final_value TEXT,
  evidence TEXT, page INTEGER, boxes_json TEXT, ground_note TEXT, confidence TEXT, grounded INTEGER, edited INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY(invoice_id, field));
CREATE TABLE IF NOT EXISTS rule_results(
  invoice_id INTEGER NOT NULL REFERENCES invoices(id), run_no INTEGER NOT NULL, rule_id TEXT NOT NULL,
  field TEXT, severity TEXT NOT NULL, message TEXT NOT NULL, blocking INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY, invoice_id INTEGER NOT NULL REFERENCES invoices(id), actor TEXT NOT NULL,
  action TEXT NOT NULL, field TEXT, old_value TEXT, new_value TEXT, note TEXT,
  at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')));
CREATE TABLE IF NOT EXISTS vendors(id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, tax_id TEXT, aliases_json TEXT);
CREATE TABLE IF NOT EXISTS exports(
  id INTEGER PRIMARY KEY, invoice_id INTEGER NOT NULL REFERENCES invoices(id), target TEXT NOT NULL,
  status TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 1, at TEXT NOT NULL DEFAULT (datetime('now')));
"""


def connect() -> sqlite3.Connection:
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(config.DATA_DIR / "invoiceflow.db", timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA foreign_keys=ON")
    return con


@contextlib.contextmanager
def db():
    """One transaction: commit on success, rollback on error, always close."""
    con = connect()
    try:
        with con:
            yield con
    finally:
        con.close()


def init():
    with db() as con:
        con.executescript(SCHEMA)
        if config.VENDORS_FILE.exists():
            for v in json.loads(config.VENDORS_FILE.read_text(encoding="utf-8")):
                con.execute("INSERT OR IGNORE INTO vendors(name, tax_id, aliases_json) VALUES (?,?,?)",
                            (v["name"], v.get("tax_id"), json.dumps(v.get("aliases", []))))


def vendors() -> list[dict]:
    with db() as con:
        return [{"name": r["name"], "tax_id": r["tax_id"], "aliases": json.loads(r["aliases_json"] or "[]")}
                for r in con.execute("SELECT * FROM vendors ORDER BY name")]
