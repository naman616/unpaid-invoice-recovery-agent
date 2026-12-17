"""Bank statement import and payment matching. Deterministic Python only.
Safety: the statement narration contains text the payer typed, so it is used only to FIND the debtor.
Money is applied automatically only when the debtor name AND the exact amount both fit; everything else waits for a person."""
from __future__ import annotations

import hashlib
import itertools
import re
from datetime import timedelta

import pandas as pd

from . import actions, alerts, config, db, engine, importer
from .money import inr, to_paise

STOP = {"PVT", "PRIVATE", "LTD", "LIMITED", "LLP", "CO", "COMPANY", "AND", "THE", "OF", "MS", "INDIA", "NEFT", "RTGS", "IMPS", "UPI", "CR", "BY", "TO", "FROM"}
HEADERS = {
    "date": ["date", "txn date", "transaction date", "value date", "tran date", "posting date"],
    "narration": ["narration", "description", "particulars", "remarks", "transaction remarks", "details", "transaction details"],
    "credit": ["credit", "deposit", "deposits", "credit amount", "cr amount", "amount (cr)", "deposit amt."],
    "debit": ["debit", "withdrawal", "withdrawals", "debit amount", "dr amount", "withdrawal amt."],
    "amount": ["amount", "txn amount", "transaction amount"],
    "type": ["dr/cr", "cr/dr", "type", "txn type"],
    "ref": ["ref", "reference", "utr", "utr no", "ref no", "chq no", "cheque no", "chq./ref.no.", "reference no", "chq/ref number", "ref no./cheque no."],
}


def _norm(s) -> str:
    return re.sub(r"\s+", " ", str(s or "").strip().lower())


def read_statement(buf, name: str) -> pd.DataFrame:
    """Read a bank export. Banks put a few lines of account details above the table, so find the header row first."""
    raw = pd.read_excel(buf, header=None, dtype=object) if name.lower().endswith((".xlsx", ".xls", ".xlsm")) else pd.read_csv(buf, header=None, dtype=str, skip_blank_lines=True, on_bad_lines="skip", engine="python")
    for i in range(min(40, len(raw))):
        cells = [_norm(c) for c in raw.iloc[i].tolist()]
        if any(c in HEADERS["date"] for c in cells) and any(c in HEADERS["credit"] + HEADERS["amount"] for c in cells):
            df = raw.iloc[i + 1:].copy(); df.columns = cells
            return df.reset_index(drop=True)
    raise ValueError("could not find the header row (need a date column and a credit or amount column)")


def parse_statement(df: pd.DataFrame) -> list[dict]:
    """-> credits only: [{date, amount (paise), narration, ref}]"""
    col = lambda k: next((c for c in df.columns if c in HEADERS[k]), None)
    cd, cn, cc, cdb, ca, ct, cr = (col(k) for k in ("date", "narration", "credit", "debit", "amount", "type", "ref"))
    out = []
    for _, r in df.iterrows():
        try:
            d = importer.parse_date(r[cd])
            if d is None:
                continue
            amt = 0
            if cc and str(r[cc]).strip() not in ("", "nan", "None"):
                amt = to_paise(r[cc])
            elif ca and ct and _norm(r[ct]) in ("cr", "credit", "c"):
                amt = to_paise(r[ca])
            if amt > 0:
                out.append({"date": d, "amount": amt, "narration": importer.clean_text(r[cn] if cn else "", 300),
                            "ref": importer.clean_text(r[cr] if cr else "", 60)})
        except Exception:
            continue  # footer lines, opening balance rows, blanks
    return out


# ---------------------------------------------------------------- matching
def tokens(s: str) -> list[str]:
    return [t for t in re.findall(r"[A-Z0-9]+", s.upper()) if t not in STOP and len(t) >= 2]


def name_score(debtor_name: str, narration: str) -> tuple[float, int]:
    dt, nt = tokens(debtor_name), tokens(narration)
    if not dt:
        return 0.0, 0
    hit = sum(1 for t in dt if any(n == t or (len(n) >= 4 and t.startswith(n)) or (len(t) >= 4 and n.startswith(t)) for n in nt))
    return hit / len(dt), hit


def amount_fit(view: engine.DebtorView, amount: int, promise_amounts=()) -> tuple[str, list[tuple[str, int]]] | None:
    """Does this amount exactly equal one open invoice, a combination of them, everything owed, or a standing promise?"""
    open_ = sorted(view.open(), key=lambda i: (i.invoice_date, i.id))
    # combinations grow explosively with the number of open invoices, so only search them for small accounts;
    # larger ones still match a single invoice or the full balance, anything else goes to a person
    sizes = range(1, min(len(open_), 4) + 1) if len(open_) <= 15 else range(1, 2)
    for n in sizes:
        for combo in itertools.combinations(open_, n):
            if sum(i.outstanding for i in combo) == amount:
                return ("invoice" if n == 1 else "invoices", [(i.invoice_no, i.outstanding) for i in combo])
    if open_ and sum(i.outstanding for i in open_) == amount:
        return "invoices", [(i.invoice_no, i.outstanding) for i in open_]
    if amount in promise_amounts:
        return "promise", []
    return None


def learn_aliases(conn, debtor_id, narration):
    """After a person confirms a payment, remember the payer's UPI id (the one after 'from'/'by' only), so the next payment
    from it is recognised. Never the owner's own ids, never overwriting an id that belongs to another debtor."""
    own = {(db.creditor(conn)["email"] or "").lower()} | {x.lower() for x in config.PAYMENT_ALERT_DOMAINS}
    for v in alerts.payer_vpas(narration):
        if v in own or len(v) < 6:
            continue
        cur = db.row(conn, "SELECT debtor_id FROM payer_aliases WHERE alias=?", (v,))
        if cur and cur["debtor_id"] != debtor_id:
            db.audit(conn, "payer_alias_conflict", {"alias": v, "existing": cur["debtor_id"], "new": debtor_id}, actor="system")
        elif not cur:
            db.execute(conn, "INSERT INTO payer_aliases VALUES(?,?)", (v, debtor_id))


def alias_debtor(conn, narration: str):
    """Exact payer-id match (whole token, not substring); only if it points to exactly one debtor."""
    ids = {r["debtor_id"] for v in alerts.payer_vpas(narration) for r in db.rows(conn, "SELECT debtor_id FROM payer_aliases WHERE alias=?", (v,))}
    return db.row(conn, "SELECT * FROM debtors WHERE id=?", (ids.pop(),)) if len(ids) == 1 else None


def match_txn(conn, txn: dict) -> dict:
    cands = []
    known = alias_debtor(conn, txn["narration"])
    for d in db.rows(conn, "SELECT * FROM debtors"):
        score, hit = name_score(d["name"], txn["narration"])
        if score >= 0.5 and hit >= 1:
            cands.append((score, hit, d))
    if known and not any(c[2]["id"] == known["id"] for c in cands):
        cands.append((0.6, 0, known))               # known payer id but no name evidence: a person must confirm, never auto
    cands.sort(key=lambda x: (-x[0], -x[1]))
    promises = {}
    if cands:
        best, second = cands[0], (cands[1] if len(cands) > 1 else None)
        score, hit, d = best
        ambiguous = second is not None and second[0] >= score - 0.15
        strong = (score >= 0.6 and hit >= 2) or (score == 1.0 and hit >= 1)
        if strong and not ambiguous:
            v = engine.load_view(conn, d["id"])
            pr = {p["amount"] for p in db.rows(conn, "SELECT amount FROM promises WHERE debtor_id=? AND status='pending'", (d["id"],))}
            fit = amount_fit(v, txn["amount"], pr)
            if fit:
                return {"status": "auto", "debtor_id": d["id"], "invoice_nos": fit[1], "confidence": "high",
                        "reason": f"name matches {d['name']} and amount equals {fit[0]}"}
            return {"status": "suggested", "debtor_id": d["id"], "invoice_nos": [], "confidence": "medium",
                    "reason": f"name matches {d['name']} but amount fits no invoice (part payment or advance?)"}
        return {"status": "suggested", "debtor_id": d["id"] if not ambiguous else None, "invoice_nos": [], "confidence": "low",
                "reason": "name only partly matches" + (" / more than one debtor fits" if ambiguous else "")}
    hits = []
    for d in db.rows(conn, "SELECT id, name FROM debtors"):
        fit = amount_fit(engine.load_view(conn, d["id"]), txn["amount"])
        if fit and fit[0] != "promise":
            hits.append((d, fit))
    if len(hits) == 1:
        return {"status": "suggested", "debtor_id": hits[0][0]["id"], "invoice_nos": hits[0][1][1], "confidence": "low",
                "reason": f"no name match, but amount equals {hits[0][1][0]} of {hits[0][0]['name']} only"}
    return {"status": "unmatched", "debtor_id": None, "invoice_nos": [], "confidence": "none", "reason": "no debtor name or unique amount match"}


def _twin_receipt(conn, debtor_id, amount, on, exclude_bank=True):
    lo, hi = (on - timedelta(days=5)).isoformat(), (on + timedelta(days=5)).isoformat()
    return db.row(conn, "SELECT * FROM receipts WHERE debtor_id=? AND amount=? AND date BETWEEN ? AND ? AND COALESCE(source,'')!='bank'",
                  (debtor_id, amount, lo, hi))


def apply_match(conn, txn_id, debtor_id, invoice_nos=None, user="system") -> int | None:
    """Record the payment as a receipt (or link to the same payment already in your accounts)."""
    t = db.row(conn, "SELECT * FROM bank_txns WHERE id=?", (txn_id,))
    if t["status"] == "matched":
        return t["receipt_id"]
    deb = db.row(conn, "SELECT * FROM debtors WHERE id=?", (debtor_id,))
    on = engine.D(t["date"])
    twin = _twin_receipt(conn, debtor_id, t["amount"], on)
    if twin:
        rid, reason = twin["id"], "already in your accounts (same debtor, amount, date within 5 days)"
    else:
        ref = t["ref"] or "BANK-" + t["hash"][:8]
        allocs = ";".join(f"{n}:{a / 100}" for n, a in (invoice_nos or []))
        importer.import_tables(conn, {"receipts": pd.DataFrame([{"debtor": deb["name"], "date": t["date"], "amount": t["amount"] / 100,
                                                                  "ref": ref, "mode": "bank", "invoice_nos": allocs}])}, source="bank")
        rid, reason = db.row(conn, "SELECT id FROM receipts WHERE debtor_id=? AND ref=?", (debtor_id, ref))["id"], t["reason"]
    db.execute(conn, "UPDATE bank_txns SET status='matched', debtor_id=?, receipt_id=?, reason=? WHERE id=?", (debtor_id, rid, reason, txn_id))
    if user != "system":
        learn_aliases(conn, debtor_id, t["narration"])
    for task in db.rows(conn, "SELECT id FROM tasks WHERE debtor_id=? AND kind='verify_payment' AND status='open'", (debtor_id,)):
        actions.complete_task(conn, task["id"], "system")
    db.audit(conn, "payment_matched", {"txn_id": txn_id, "amount": inr(t["amount"]), "receipt_id": rid, "by": user, "reason": reason}, None, debtor_id, user)
    return rid


def ingest(conn, txns: list[dict], allow_auto: bool = True) -> dict:
    """Store new bank credits (duplicates are skipped), match them, and auto-apply the safe ones."""
    stats = {"new": 0, "duplicate": 0, "auto": 0, "suggested": 0, "unmatched": 0}
    for t in txns:
        h = hashlib.md5(f"{t['date']}|{t['amount']}|{t['ref']}|{t['narration'][:60]}".encode()).hexdigest()
        rrns = re.findall(r"\b\d{12}\b", f"{t['ref']} {t['narration']}")
        if db.row(conn, "SELECT 1 FROM bank_txns WHERE hash=?", (h,)) or any(
                db.row(conn, "SELECT 1 FROM bank_txns WHERE amount=? AND (ref=? OR narration LIKE ?)", (t["amount"], r, f"%{r}%")) for r in rrns):
            stats["duplicate"] += 1; continue          # same hash, or the same UPI reference seen in an alert and a statement
        m = match_txn(conn, t)
        if m["status"] == "auto" and db.row(conn, "SELECT 1 FROM bank_txns WHERE status='matched' AND debtor_id=? AND amount=? AND ABS(julianday(date)-julianday(?))<=1",
                                            (m["debtor_id"], t["amount"], t["date"].isoformat())):
            m = {**m, "status": "suggested", "confidence": "medium", "reason": "same debtor, same amount, same day as a payment already recorded: possible duplicate"}
        tid = db.execute(conn, "INSERT INTO bank_txns(hash,date,amount,narration,ref,status,debtor_id,confidence,reason,created_on) VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (h, t["date"].isoformat(), t["amount"], t["narration"], t["ref"], "suggested" if m["status"] == "auto" else m["status"],
                          m["debtor_id"], m["confidence"], m["reason"], db.today(conn).isoformat()))
        stats["new"] += 1
        if m["status"] == "auto" and config.AUTO_APPLY_PAYMENTS and allow_auto:
            apply_match(conn, tid, m["debtor_id"], m["invoice_nos"]); stats["auto"] += 1
        else:
            stats["suggested" if m["status"] in ("auto", "suggested") else "unmatched"] += 1
    db.audit(conn, "bank_statement_ingested", stats, actor="system")
    return stats


def import_statement(conn, buf, name) -> dict:
    return ingest(conn, parse_statement(read_statement(buf, name)))


def import_bank_folder(conn, folder) -> list[str]:
    from pathlib import Path
    import shutil
    from datetime import datetime
    p = Path(folder); p.mkdir(parents=True, exist_ok=True); (p / "processed").mkdir(exist_ok=True)
    out = []
    for f in sorted(x for x in p.iterdir() if x.is_file() and x.suffix.lower() in (".csv", ".xlsx", ".xls")):
        try:
            out.append(f"{f.name}: {import_statement(conn, str(f), f.name)}")
            shutil.move(str(f), str(p / "processed" / f"{datetime.now():%Y%m%d-%H%M%S}-{f.name}"))
        except Exception as e:
            out.append(f"{f.name}: FAILED {e}")
    return out


def ignore_txn(conn, txn_id, user="human"):
    db.execute(conn, "UPDATE bank_txns SET status='ignored' WHERE id=?", (txn_id,))
    db.audit(conn, "bank_txn_ignored", {"txn_id": txn_id}, actor=user)


def reconcile_with_books(conn) -> int:
    """If a bank-matched receipt later shows up in the accounting software, keep the accounting one and drop the bank copy,
    so the same money is never counted twice."""
    n = 0
    for b in db.rows(conn, "SELECT * FROM receipts WHERE source='bank'"):
        twin = _twin_receipt(conn, b["debtor_id"], b["amount"], engine.D(b["date"]))
        if twin:
            db.execute(conn, "DELETE FROM receipt_alloc WHERE receipt_id=?", (b["id"],))
            db.execute(conn, "DELETE FROM receipts WHERE id=?", (b["id"],))
            db.execute(conn, "UPDATE bank_txns SET receipt_id=?, reason='confirmed by accounting entry' WHERE receipt_id=?", (twin["id"], b["id"]))
            db.audit(conn, "receipt_deduplicated", {"dropped": b["id"], "kept": twin["id"]}, None, b["debtor_id"], "system")
            n += 1
    return n
