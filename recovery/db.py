"""SQLite schema and small helpers. Dates are ISO strings, money is integer paise."""
import json
import sqlite3
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS creditor(
  id INTEGER PRIMARY KEY CHECK(id=1), name TEXT, gstin TEXT, address TEXT, email TEXT,
  udyam_no TEXT, udyam_date TEXT, enterprise_type TEXT DEFAULT 'unknown',
  activity TEXT DEFAULT 'unknown', trader_eligible INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS debtors(
  id INTEGER PRIMARY KEY, name TEXT UNIQUE NOT NULL, email TEXT, phone TEXT,
  contact TEXT, gstin TEXT, address TEXT);
CREATE TABLE IF NOT EXISTS invoices(
  id INTEGER PRIMARY KEY, invoice_no TEXT NOT NULL, debtor_id INTEGER NOT NULL REFERENCES debtors(id),
  invoice_date TEXT NOT NULL, amount INTEGER NOT NULL, credit_days INTEGER, due_date TEXT,
  delivery_date TEXT, acceptance_date TEXT, supply_type TEXT, notes TEXT,
  UNIQUE(debtor_id, invoice_no));
CREATE TABLE IF NOT EXISTS receipts(
  id INTEGER PRIMARY KEY, ref TEXT NOT NULL, debtor_id INTEGER NOT NULL REFERENCES debtors(id),
  date TEXT NOT NULL, amount INTEGER NOT NULL, mode TEXT, notes TEXT, UNIQUE(debtor_id, ref));
CREATE TABLE IF NOT EXISTS receipt_alloc(
  receipt_id INTEGER NOT NULL REFERENCES receipts(id), invoice_id INTEGER NOT NULL REFERENCES invoices(id),
  amount INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS credit_notes(
  id INTEGER PRIMARY KEY, cn_no TEXT NOT NULL, debtor_id INTEGER NOT NULL REFERENCES debtors(id),
  invoice_id INTEGER REFERENCES invoices(id), date TEXT NOT NULL, amount INTEGER NOT NULL,
  reason TEXT, UNIQUE(debtor_id, cn_no));
CREATE TABLE IF NOT EXISTS cases(
  id INTEGER PRIMARY KEY, debtor_id INTEGER NOT NULL REFERENCES debtors(id),
  status TEXT NOT NULL DEFAULT 'open', opened_on TEXT, next_action_date TEXT,
  last_action TEXT, last_action_on TEXT, steps_used INTEGER DEFAULT 0, cost_usd REAL DEFAULT 0,
  closed_on TEXT);
CREATE TABLE IF NOT EXISTS communications(
  id INTEGER PRIMARY KEY, case_id INTEGER, debtor_id INTEGER NOT NULL, direction TEXT NOT NULL,
  kind TEXT, channel TEXT DEFAULT 'email', subject TEXT, body TEXT, created_on TEXT,
  status TEXT, reasoning TEXT, invoice_ids TEXT, classification TEXT, flags TEXT,
  approved_by TEXT, decided_on TEXT, sent_on TEXT, sensitive INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS promises(
  id INTEGER PRIMARY KEY, case_id INTEGER, debtor_id INTEGER NOT NULL, amount INTEGER NOT NULL,
  promised_date TEXT NOT NULL, created_on TEXT NOT NULL, status TEXT DEFAULT 'pending',
  resolved_on TEXT, received INTEGER, source_comm_id INTEGER, note TEXT);
CREATE TABLE IF NOT EXISTS disputes(
  id INTEGER PRIMARY KEY, case_id INTEGER, debtor_id INTEGER NOT NULL, invoice_id INTEGER,
  reason TEXT, status TEXT DEFAULT 'open', created_on TEXT, resolved_on TEXT);
CREATE TABLE IF NOT EXISTS tasks(
  id INTEGER PRIMARY KEY, case_id INTEGER, debtor_id INTEGER, kind TEXT, note TEXT,
  due_date TEXT, status TEXT DEFAULT 'open', created_on TEXT, done_on TEXT);
CREATE TABLE IF NOT EXISTS attempts(
  id INTEGER PRIMARY KEY, case_id INTEGER, debtor_id INTEGER NOT NULL, action TEXT NOT NULL,
  on_date TEXT NOT NULL, outcome TEXT, recovered INTEGER DEFAULT 0, detail TEXT);
CREATE TABLE IF NOT EXISTS audit_log(
  id INTEGER PRIMARY KEY, ts TEXT, sim_date TEXT, case_id INTEGER, debtor_id INTEGER,
  actor TEXT, event TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS bank_txns(
  id INTEGER PRIMARY KEY, hash TEXT UNIQUE, date TEXT, amount INTEGER, narration TEXT, ref TEXT,
  status TEXT, debtor_id INTEGER, invoice_nos TEXT, receipt_id INTEGER, confidence TEXT, reason TEXT, created_on TEXT);
CREATE TABLE IF NOT EXISTS payer_aliases(alias TEXT PRIMARY KEY, debtor_id INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS sync_log(id INTEGER PRIMARY KEY, ts TEXT, source TEXT, ok INTEGER, detail TEXT);
CREATE TABLE IF NOT EXISTS inbound_seen(msg_id TEXT PRIMARY KEY, ts TEXT);
CREATE TABLE IF NOT EXISTS unmatched_inbox(
  id INTEGER PRIMARY KEY, ts TEXT, channel TEXT, sender TEXT, body TEXT, status TEXT DEFAULT 'new');
CREATE TABLE IF NOT EXISTS notified(key TEXT PRIMARY KEY, ts TEXT);
CREATE TABLE IF NOT EXISTS bank_rates(
  effective_from TEXT PRIMARY KEY, rate_pct TEXT NOT NULL, source TEXT, verified INTEGER DEFAULT 0);
"""

# RBI Bank Rate (= MSF rate). verified=1 only where an RBI page was read; effective dates of other rows are unconfirmed.
NOTIF = "RBI notification RBI/2026-27/324 of 4 Dec 2026 (rbi.org.in/scripts/NotificationUser.aspx?Id=13777)"
SEED_RATES = [
    ("2022-12-07", "6.50", "seed - unverified", 0), ("2023-02-08", "6.75", "seed - unverified", 0),
    ("2025-02-07", "6.50", "seed - unverified", 0), ("2025-04-09", "6.25", "seed - unverified", 0),
    ("2025-06-06", "5.75", "seed - unverified", 0),
    ("2025-12-05", "5.50", "level confirmed in RBI MPC minutes Feb and Apr 2026; effective date unconfirmed", 0),
    ("2026-10-07", "5.75", "level confirmed as the pre-4-Dec-2026 rate in " + NOTIF + "; effective date unconfirmed", 0),
    ("2026-12-04", "6.25", NOTIF + "; also RBI home page Current Rates 16 Dec 2026", 1),
]


def connect(path=None) -> sqlite3.Connection:
    p = Path(path or config.DB_PATH)
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(p, check_same_thread=False, timeout=30)  # dashboard and worker share the file
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    if "source" not in [r[1] for r in conn.execute("PRAGMA table_info(receipts)")]:
        conn.execute("ALTER TABLE receipts ADD COLUMN source TEXT")  # 'bank', 'tally', 'zoho', ... (NULL = manual import)
    if not conn.execute("SELECT 1 FROM bank_rates").fetchone():
        conn.executemany("INSERT INTO bank_rates VALUES(?,?,?,?)", SEED_RATES)
    if not conn.execute("SELECT 1 FROM creditor").fetchone():
        conn.execute("INSERT INTO creditor(id,name) VALUES(1,'My Company')")
    conn.commit()
    return conn


def rows(conn, sql, args=()):
    return conn.execute(sql, args).fetchall()


def row(conn, sql, args=()):
    return conn.execute(sql, args).fetchone()


def execute(conn, sql, args=()):
    cur = conn.execute(sql, args)
    conn.commit()
    return cur.lastrowid


def today(conn) -> date:
    r = row(conn, "SELECT value FROM settings WHERE key='today'")
    return date.fromisoformat(r[0]) if r and r[0] else date.today()


def set_today(conn, d: date | None):
    if d is None:
        execute(conn, "DELETE FROM settings WHERE key='today'")
    else:
        execute(conn, "INSERT INTO settings VALUES('today',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (d.isoformat(),))


def get_setting(conn, key, default=None):
    r = row(conn, "SELECT value FROM settings WHERE key=?", (key,))
    return r[0] if r else default


def audit(conn, event, detail=None, case_id=None, debtor_id=None, actor="system"):
    execute(conn, "INSERT INTO audit_log(ts,sim_date,case_id,debtor_id,actor,event,detail) VALUES(?,?,?,?,?,?,?)",
            (datetime.now().isoformat(timespec="seconds"), today(conn).isoformat(), case_id, debtor_id,
             actor, event, json.dumps(detail, default=str, ensure_ascii=False)))


def creditor(conn) -> dict:
    return dict(row(conn, "SELECT * FROM creditor WHERE id=1"))


def load_rates(conn):
    return [(date.fromisoformat(r["effective_from"]), Decimal(r["rate_pct"]))
            for r in rows(conn, "SELECT * FROM bank_rates ORDER BY effective_from")]


# ---- cases -------------------------------------------------------------
def get_case(conn, debtor_id):
    """The debtor's current (not closed) case, or None."""
    return row(conn, "SELECT * FROM cases WHERE debtor_id=? AND status!='closed' ORDER BY id DESC", (debtor_id,))


def open_case(conn, debtor_id, on: date):
    c = get_case(conn, debtor_id)
    if c:
        return c["id"]
    cid = execute(conn, "INSERT INTO cases(debtor_id,status,opened_on,next_action_date) VALUES(?,?,?,?)",
                  (debtor_id, "open", on.isoformat(), on.isoformat()))
    audit(conn, "case_opened", {"debtor_id": debtor_id}, cid, debtor_id, "system")
    return cid


def update_case(conn, case_id, **fields):
    cols = ", ".join(f"{k}=?" for k in fields)
    execute(conn, f"UPDATE cases SET {cols} WHERE id=?", (*[v.isoformat() if isinstance(v, date) else v
                                                          for v in fields.values()], case_id))


def disputed_invoice_ids(conn, debtor_id) -> set:
    """Invoices under open dispute. A dispute with no invoice covers the whole account."""
    ds = rows(conn, "SELECT invoice_id FROM disputes WHERE debtor_id=? AND status='open'", (debtor_id,))
    if any(d["invoice_id"] is None for d in ds):
        return {r["id"] for r in rows(conn, "SELECT id FROM invoices WHERE debtor_id=?", (debtor_id,))}
    return {d["invoice_id"] for d in ds}
