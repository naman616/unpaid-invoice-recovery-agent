"""Import debtors, invoices, receipts and credit notes from Excel (4 sheets) or CSV files.
Imported text is untrusted: it is cleaned and stored as data only."""
from __future__ import annotations

import hashlib
import re
from datetime import date, datetime

import pandas as pd

from . import db
from .money import to_paise

ALIASES = {
    "invoice_number": "invoice_no", "inv_no": "invoice_no", "invoice": "invoice_no", "bill_no": "invoice_no",
    "customer": "debtor", "party": "debtor", "buyer": "debtor", "debtor_name": "debtor", "name": "debtor",
    "inv_date": "invoice_date", "date_of_invoice": "invoice_date", "bill_date": "invoice_date",
    "total": "amount", "invoice_amount": "amount", "value": "amount", "credit_period": "credit_days",
    "terms_days": "credit_days", "reference": "ref", "utr": "ref", "receipt_no": "ref", "receipt_date": "date",
    "cn_number": "cn_no", "credit_note_no": "cn_no", "cn_date": "date", "invoices": "invoice_nos",
    "against": "invoice_nos", "invoice_no_": "invoice_no", "contact_person": "contact", "email_id": "email",
}
KINDS = ("debtors", "invoices", "receipts", "credit_notes")


class Report:
    def __init__(self):
        self.counts = {k: 0 for k in KINDS}
        self.errors: list[str] = []

    def err(self, sheet, i, msg):
        self.errors.append(f"{sheet} row {i + 2}: {msg}")

    def __str__(self):
        return ", ".join(f"{v} {k}" for k, v in self.counts.items()) + (f"; {len(self.errors)} problems" if self.errors else "")


def clean_text(v, limit=500) -> str:
    if v is None or (isinstance(v, float) and pd.isna(v)):
        return ""
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", str(v)).strip()[:limit]


def parse_date(v) -> date | None:
    s = clean_text(v)
    if not s or s.lower() in ("nat", "nan", "none"):
        return None
    if isinstance(v, (datetime, pd.Timestamp)):
        return v.date()
    if re.match(r"^\d{4}-\d{2}-\d{2}", s):
        return date.fromisoformat(s[:10])
    return pd.to_datetime(s, dayfirst=True).date()


def _frame(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    df.columns = [ALIASES.get(c, c) for c in (re.sub(r"[^a-z0-9]+", "_", str(c).strip().lower()).strip("_") for c in df.columns)]
    return df.dropna(how="all")


def read_file(path_or_buffer, name: str) -> dict[str, pd.DataFrame]:
    """CSV -> one frame guessed from its filename; Excel -> one frame per sheet named like the kinds."""
    n = name.lower()
    if n.endswith((".xlsx", ".xlsm", ".xls")):
        sheets = pd.read_excel(path_or_buffer, sheet_name=None, dtype=object)
        return {re.sub(r"[^a-z]+", "_", k.lower()).strip("_"): _frame(v) for k, v in sheets.items()}
    df = _frame(pd.read_csv(path_or_buffer, dtype=str))
    for k in KINDS:
        if k.rstrip("s") in n or k in n:
            return {k: df}
    if "invoice_no" in df.columns and "amount" in df.columns and "invoice_date" in df.columns:
        return {"invoices": df}
    raise ValueError(f"cannot tell what {name} contains; name it invoices/receipts/credit_notes/debtors")


def _debtor_id(conn, name, extra=None) -> int:
    name = clean_text(name, 200)
    r = db.row(conn, "SELECT id FROM debtors WHERE lower(name)=lower(?)", (name,))
    if r:
        return r["id"]
    e = extra or {}
    return db.execute(conn, "INSERT INTO debtors(name,email,phone,contact,gstin,address) VALUES(?,?,?,?,?,?)",
                      (name, clean_text(e.get("email")), clean_text(e.get("phone")), clean_text(e.get("contact")),
                       clean_text(e.get("gstin")), clean_text(e.get("address"))))


def _need(row, cols):
    for c in cols:
        if c not in row or clean_text(row[c]) == "":
            raise ValueError(f"missing {c}")


def _opt_int(v):
    s = clean_text(v)
    return int(float(s)) if s else None


def import_tables(conn, tables: dict[str, pd.DataFrame], source: str | None = None) -> Report:
    rep = Report()
    for i, r in tables.get("debtors", pd.DataFrame()).iterrows():
        try:
            _need(r, ["debtor"])
            name = clean_text(r["debtor"], 200)
            ex = db.row(conn, "SELECT id FROM debtors WHERE lower(name)=lower(?)", (name,))
            if ex:
                db.execute(conn, "UPDATE debtors SET email=?,phone=?,contact=?,gstin=?,address=? WHERE id=?",
                           tuple(clean_text(r.get(c)) for c in ("email", "phone", "contact", "gstin", "address")) + (ex["id"],))
            else:
                _debtor_id(conn, name, r.to_dict())
            rep.counts["debtors"] += 1
        except Exception as e:
            rep.err("debtors", i, e)
    for i, r in tables.get("invoices", pd.DataFrame()).iterrows():
        try:
            _need(r, ["invoice_no", "debtor", "invoice_date", "amount"])
            amt = to_paise(r["amount"])
            if amt <= 0:
                raise ValueError("amount must be positive")
            did = _debtor_id(conn, r["debtor"], r.to_dict())
            vals = (clean_text(r["invoice_no"], 60), did, parse_date(r["invoice_date"]).isoformat(), amt,
                    _opt_int(r.get("credit_days")), *[(parse_date(r.get(c)).isoformat() if parse_date(r.get(c)) else None)
                    for c in ("due_date", "delivery_date", "acceptance_date")],
                    clean_text(r.get("supply_type"), 20).lower() or None, clean_text(r.get("notes")))
            db.execute(conn, """INSERT INTO invoices(invoice_no,debtor_id,invoice_date,amount,credit_days,due_date,delivery_date,
                acceptance_date,supply_type,notes) VALUES(?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(debtor_id,invoice_no) DO UPDATE SET invoice_date=excluded.invoice_date,amount=excluded.amount,
                credit_days=excluded.credit_days,due_date=excluded.due_date,delivery_date=excluded.delivery_date,
                acceptance_date=excluded.acceptance_date,supply_type=excluded.supply_type,notes=excluded.notes""", vals)
            rep.counts["invoices"] += 1
        except Exception as e:
            rep.err("invoices", i, e)
    for i, r in tables.get("receipts", pd.DataFrame()).iterrows():
        try:
            _need(r, ["debtor", "date", "amount"])
            amt, dt = to_paise(r["amount"]), parse_date(r["date"])
            if amt <= 0:
                raise ValueError("amount must be positive")
            did = _debtor_id(conn, r["debtor"])
            ref = clean_text(r.get("ref"), 60) or "AUTO-" + hashlib.md5(f"{did}{dt}{amt}".encode()).hexdigest()[:8]
            allocs = []
            for part in [p for p in re.split(r"[;|]", clean_text(r.get("invoice_nos"), 1000)) if p.strip()]:
                no, _, a = part.partition(":")
                inv = db.row(conn, "SELECT id FROM invoices WHERE debtor_id=? AND invoice_no=?", (did, no.strip()))
                if not inv:
                    raise ValueError(f"unknown invoice {no.strip()}")
                allocs.append((inv["id"], to_paise(a) if a.strip() else amt))
            if db.row(conn, "SELECT 1 FROM receipts WHERE debtor_id=? AND ref=?", (did, ref)):
                db.execute(conn, "DELETE FROM receipt_alloc WHERE receipt_id=(SELECT id FROM receipts WHERE debtor_id=? AND ref=?)", (did, ref))
                db.execute(conn, "UPDATE receipts SET date=?,amount=?,mode=?,notes=? WHERE debtor_id=? AND ref=?",
                           (dt.isoformat(), amt, clean_text(r.get("mode"), 30), clean_text(r.get("notes")), did, ref))
            else:
                db.execute(conn, "INSERT INTO receipts(ref,debtor_id,date,amount,mode,notes,source) VALUES(?,?,?,?,?,?,?)",
                           (ref, did, dt.isoformat(), amt, clean_text(r.get("mode"), 30), clean_text(r.get("notes")), source))
            rid = db.row(conn, "SELECT id FROM receipts WHERE debtor_id=? AND ref=?", (did, ref))["id"]
            for iid, a in allocs:
                db.execute(conn, "INSERT INTO receipt_alloc VALUES(?,?,?)", (rid, iid, a))
            rep.counts["receipts"] += 1
        except Exception as e:
            rep.err("receipts", i, e)
    for i, r in tables.get("credit_notes", pd.DataFrame()).iterrows():
        try:
            _need(r, ["cn_no", "debtor", "date", "amount"])
            amt = to_paise(r["amount"])
            if amt <= 0:
                raise ValueError("amount must be positive")
            did = _debtor_id(conn, r["debtor"])
            iid = None
            if clean_text(r.get("invoice_no")):
                inv = db.row(conn, "SELECT id FROM invoices WHERE debtor_id=? AND invoice_no=?", (did, clean_text(r["invoice_no"])))
                if not inv:
                    raise ValueError(f"unknown invoice {clean_text(r['invoice_no'])}")
                iid = inv["id"]
            db.execute(conn, """INSERT INTO credit_notes(cn_no,debtor_id,invoice_id,date,amount,reason) VALUES(?,?,?,?,?,?)
                ON CONFLICT(debtor_id,cn_no) DO UPDATE SET invoice_id=excluded.invoice_id,date=excluded.date,
                amount=excluded.amount,reason=excluded.reason""",
                       (clean_text(r["cn_no"], 60), did, iid, parse_date(r["date"]).isoformat(), amt, clean_text(r.get("reason"))))
            rep.counts["credit_notes"] += 1
        except Exception as e:
            rep.err("credit_notes", i, e)
    db.audit(conn, "import", {"counts": rep.counts, "errors": rep.errors[:20]}, actor="human")
    return rep


def import_files(conn, files: list[tuple[str, object]]) -> Report:
    """files: [(filename, path_or_buffer)]. Debtors first, then invoices, receipts, credit notes."""
    tables: dict[str, pd.DataFrame] = {}
    for name, buf in files:
        for k, df in read_file(buf, name).items():
            if k in KINDS:
                tables[k] = pd.concat([tables[k], df]) if k in tables else df
    return import_tables(conn, tables)
