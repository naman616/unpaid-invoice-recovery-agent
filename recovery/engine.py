"""Deterministic money logic: allocation, due dates, MSMED eligibility and interest.
The LLM never touches this; it only reads the results."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from dateutil.relativedelta import relativedelta

from . import config, db

MSMED_MULTIPLIER = Decimal(3)      # Section 16: three times the RBI bank rate
STATUTORY_MAX_DAYS = 45            # Section 15: agreed period can't exceed 45 days from acceptance
NO_AGREEMENT_DAYS = 15             # Section 15: no written agreement -> 15 days
UDYAM_RE = re.compile(r"^UDYAM-[A-Z]{2}-\d{2}-\d{7}$")


class RateMissing(Exception):
    pass


def D(x) -> date | None:
    if x in (None, ""):
        return None
    return x if isinstance(x, date) else date.fromisoformat(str(x)[:10])


def _paise(x: Decimal) -> int:
    return int(x.quantize(Decimal(1), ROUND_HALF_UP))


# ---- allocation -------------------------------------------------------------
def allocate(invoices, events, as_of):
    """Apply receipts and credit notes to invoices.
    invoices: [{id, date, amount}]; events: [{key, kind: receipt|credit, date, amount, ref, alloc: [(invoice_id, amt)]}]
    Pass 1 honours explicit allocations (one payment against many invoices, credit note against one invoice).
    Pass 2 spreads whatever is left oldest invoice first (advances, on-account credits).
    An advance applies from the day the invoice exists. Returns (applications_by_invoice, unapplied_credit)."""
    inv = {i["id"]: i for i in invoices if i["date"] <= as_of}
    remaining = {k: v["amount"] for k, v in inv.items()}
    apps = {k: [] for k in inv}
    evs = sorted((e for e in events if e["date"] <= as_of), key=lambda e: (e["date"], str(e["key"])))
    used = {e["key"]: 0 for e in evs}

    def apply(e, iid, amt):
        take = min(amt, remaining[iid])
        if take > 0:
            remaining[iid] -= take
            used[e["key"]] += take
            apps[iid].append({"date": max(e["date"], inv[iid]["date"]), "amount": take,
                              "kind": e["kind"], "ref": e["ref"]})

    for e in evs:
        for iid, amt in e.get("alloc", []):
            if iid in inv:
                apply(e, iid, min(amt, e["amount"] - used[e["key"]]))
    order = sorted(inv.values(), key=lambda i: (i["date"], i["id"]))
    unapplied = 0
    for e in evs:
        left = e["amount"] - used[e["key"]]
        for i in order:
            if left <= 0:
                break
            before = used[e["key"]]
            apply(e, i["id"], left)
            left -= used[e["key"]] - before
        unapplied += left
    return apps, unapplied


# ---- due dates (MSMED Act s.15) ---------------------------------------------------
def acceptance_date(inv: dict) -> date:
    """Day of acceptance = explicit acceptance date, else day of delivery (deemed acceptance), else invoice date."""
    return D(inv.get("acceptance_date")) or D(inv.get("delivery_date")) or D(inv["invoice_date"])


def commercial_due(inv: dict, default_days=config.DEFAULT_CREDIT_DAYS) -> date:
    if D(inv.get("due_date")):
        return D(inv["due_date"])
    days = inv.get("credit_days")
    return D(inv["invoice_date"]) + timedelta(days=default_days if days is None else int(days))


def statutory_due(inv: dict) -> tuple[date, str]:
    acc = acceptance_date(inv)
    agreed = None
    if D(inv.get("due_date")):
        agreed = D(inv["due_date"])
    elif inv.get("credit_days") is not None:
        agreed = D(inv["invoice_date"]) + timedelta(days=int(inv["credit_days"]))
    cap = acc + timedelta(days=STATUTORY_MAX_DAYS)
    if agreed is None:
        return acc + timedelta(days=NO_AGREEMENT_DAYS), f"no agreed date: {NO_AGREEMENT_DAYS} days from acceptance"
    if agreed > cap:
        return cap, f"agreed date {agreed:%d %b %Y} capped at {STATUTORY_MAX_DAYS} days from acceptance"
    return agreed, "agreed date (within 45 days of acceptance)"


# ---- eligibility ------------------------------------------------------------------
def msmed_eligibility(creditor: dict, inv: dict) -> tuple[str, list[str]]:
    """-> ('eligible'|'ineligible'|'review', reasons). Conservative: unsure means review, never eligible."""
    why = []
    if not UDYAM_RE.match((creditor.get("udyam_no") or "").strip().upper()):
        return "ineligible", ["no valid Udyam registration number on file"]
    etype = (creditor.get("enterprise_type") or "unknown").lower()
    if etype in ("medium", "large"):
        return "ineligible", [f"creditor is a {etype} enterprise; only micro and small suppliers qualify"]
    if etype not in ("micro", "small"):
        why.append("enterprise type (micro/small) not confirmed")
    supply = (inv.get("supply_type") or creditor.get("activity") or "unknown").lower()
    if supply == "trading" and not creditor.get("trader_eligible"):
        return "ineligible", ["trading supply: traders are excluded by default"]
    if supply not in ("manufacturing", "services", "trading"):
        why.append("nature of supply (manufacturing/services) not confirmed")
    udate = D(creditor.get("udyam_date"))
    if udate is None:
        why.append("Udyam registration date missing")
    elif udate > acceptance_date(inv):
        return "ineligible", [f"Udyam registered {udate:%d %b %Y}, after the supply was accepted"]
    return ("review", why) if why else ("eligible", ["micro/small supplier with valid Udyam for this supply"])


# ---- interest (MSMED Act s.16) ------------------------------------------------------
def bank_rate_on(rates, d: date) -> Decimal:
    cur = None
    for eff, r in rates:
        if eff <= d:
            cur = r
    if cur is None:
        raise RateMissing(f"no RBI bank rate on or before {d}")
    return cur


def msmed_interest(principal: int, credits, due: date, as_of: date, rates) -> dict:
    """Compound interest, monthly rests, at 3x bank rate. credits: [(date, paise)] already applied to this invoice.
    Daily accrual on (unpaid principal + interest capitalised at earlier rests); capitalised on each monthly
    anniversary of the first interest day. A payment is applied at the start of its day. Payments reduce principal;
    once principal is nil, accrual stops. Returns {'interest': paise, 'days': n}."""
    start = due + timedelta(days=1)
    if as_of < start:
        return {"interest": 0, "days": 0}
    pays = sorted(credits)
    P, cap, acc = Decimal(principal), Decimal(0), Decimal(0)
    pi, k, nxt, d, days = 0, 1, start + relativedelta(months=1), start, 0
    while d <= as_of:
        if d >= nxt:
            cap += Decimal(_paise(acc)); acc = Decimal(0)
            k += 1; nxt = start + relativedelta(months=k)
        while pi < len(pays) and pays[pi][0] <= d:
            P = max(Decimal(0), P - pays[pi][1]); pi += 1
        if P > 0:
            acc += (P + cap) * (MSMED_MULTIPLIER * bank_rate_on(rates, d)) / 100 / 365
            days += 1
        d += timedelta(days=1)
    return {"interest": _paise(cap + acc), "days": days}


# ---- views -------------------------------------------------------------------------
@dataclass
class InvoiceView:
    id: int; invoice_no: str; invoice_date: date; amount: int
    paid: int; credited: int; outstanding: int
    due_date: date; commercial_due: date; statutory_due: date; due_basis: str
    days_overdue: int; msmed_status: str; msmed_reasons: list
    interest: int; interest_note: str; disputed: bool
    settled_on: date | None; applications: list = field(default_factory=list)


BUCKETS = ["Not yet due", "1-30 days", "31-60 days", "61-90 days", "90+ days"]


def bucket(days_overdue: int) -> str:
    if days_overdue <= 0: return BUCKETS[0]
    if days_overdue <= 30: return BUCKETS[1]
    if days_overdue <= 60: return BUCKETS[2]
    if days_overdue <= 90: return BUCKETS[3]
    return BUCKETS[4]


@dataclass
class DebtorView:
    debtor_id: int; as_of: date; invoices: list
    unapplied_credit: int = 0

    def open(self): return [i for i in self.invoices if i.outstanding > 0]
    def undisputed(self): return [i for i in self.open() if not i.disputed]
    @property
    def total_outstanding(self): return sum(i.outstanding for i in self.open())
    @property
    def undisputed_outstanding(self): return sum(i.outstanding for i in self.undisputed())
    @property
    def overdue_total(self): return sum(i.outstanding for i in self.open() if i.days_overdue > 0)
    @property
    def undisputed_overdue(self): return sum(i.outstanding for i in self.undisputed() if i.days_overdue > 0)
    @property
    def interest_total(self): return sum(i.interest for i in self.open() if i.msmed_status == "eligible")
    @property
    def interest_undisputed(self): return sum(i.interest for i in self.undisputed() if i.msmed_status == "eligible")
    @property
    def max_days_overdue(self): return max([i.days_overdue for i in self.open()] + [0])

    def ageing(self) -> dict:
        out = {b: 0 for b in BUCKETS}
        for i in self.open():
            out[bucket(i.days_overdue)] += i.outstanding
        return out


def load_view(conn, debtor_id, as_of: date | None = None) -> DebtorView:
    as_of = as_of or db.today(conn)
    cred, rates = db.creditor(conn), db.load_rates(conn)
    default_days = int(db.get_setting(conn, "default_credit_days", config.DEFAULT_CREDIT_DAYS))
    invs = [dict(r) for r in db.rows(conn, "SELECT * FROM invoices WHERE debtor_id=?", (debtor_id,))]
    events = []
    for r in db.rows(conn, "SELECT * FROM receipts WHERE debtor_id=?", (debtor_id,)):
        al = [(a["invoice_id"], a["amount"]) for a in db.rows(conn, "SELECT * FROM receipt_alloc WHERE receipt_id=?", (r["id"],))]
        events.append({"key": f"r{r['id']}", "kind": "receipt", "date": D(r["date"]), "amount": r["amount"], "ref": r["ref"], "alloc": al})
    for c in db.rows(conn, "SELECT * FROM credit_notes WHERE debtor_id=?", (debtor_id,)):
        events.append({"key": f"c{c['id']}", "kind": "credit", "date": D(c["date"]), "amount": c["amount"], "ref": c["cn_no"],
                       "alloc": [(c["invoice_id"], c["amount"])] if c["invoice_id"] else []})
    apps, unapplied = allocate([{"id": i["id"], "date": D(i["invoice_date"]), "amount": i["amount"]} for i in invs], events, as_of)
    disputed = db.disputed_invoice_ids(conn, debtor_id)
    views = []
    for i in sorted(invs, key=lambda r: (r["invoice_date"], r["id"])):
        if D(i["invoice_date"]) > as_of:
            continue
        a = apps[i["id"]]
        paid = sum(x["amount"] for x in a if x["kind"] == "receipt")
        credited = sum(x["amount"] for x in a if x["kind"] == "credit")
        out = i["amount"] - paid - credited
        status, reasons = msmed_eligibility(cred, i)
        s_due, s_why = statutory_due(i)
        c_due = commercial_due(i, default_days)
        interest, note = 0, ""
        if status == "eligible":
            due, basis = s_due, "statutory (MSMED s.15): " + s_why
        else:
            due, basis = c_due, "commercial terms"
        if status == "eligible" and out > 0:
            try:
                interest = msmed_interest(i["amount"], [(x["date"], x["amount"]) for x in a], s_due, as_of, rates)["interest"]
            except RateMissing as e:
                status, reasons, note = "review", [str(e)], "bank rate table has no rate for this period"
        views.append(InvoiceView(
            id=i["id"], invoice_no=i["invoice_no"], invoice_date=D(i["invoice_date"]), amount=i["amount"],
            paid=paid, credited=credited, outstanding=out, due_date=due, commercial_due=c_due, statutory_due=s_due,
            due_basis=basis, days_overdue=max(0, (as_of - due).days) if out > 0 else 0,
            msmed_status=status, msmed_reasons=reasons, interest=interest, interest_note=note,
            disputed=i["id"] in disputed, settled_on=max((x["date"] for x in a), default=None) if out <= 0 else None,
            applications=a))
    return DebtorView(debtor_id, as_of, views, unapplied)
