"""What we know about a debtor: payment behaviour, promises, and which actions we tried and what worked."""
from __future__ import annotations

from datetime import timedelta

from . import db, engine
from .money import inr

WINDOW_DAYS = 14  # money received within this many days of an action counts as that action working


def update_attempt_outcomes(conn, today):
    """Link receipts to the attempts that preceded them. Deterministic, run by the scheduler."""
    for a in db.rows(conn, "SELECT * FROM attempts"):
        start = engine.D(a["on_date"])
        end = min(start + timedelta(days=WINDOW_DAYS), today)
        got = db.row(conn, "SELECT COALESCE(SUM(amount),0) s FROM receipts WHERE debtor_id=? AND date>=? AND date<=?",
                     (a["debtor_id"], start.isoformat(), end.isoformat()))["s"]
        outcome = a["outcome"]
        if got > 0:
            outcome = "paid"
        elif outcome is None and today > start + timedelta(days=WINDOW_DAYS):
            outcome = "no_response"
        if (outcome, got) != (a["outcome"], a["recovered"]):
            db.execute(conn, "UPDATE attempts SET outcome=?, recovered=? WHERE id=?", (outcome, got, a["id"]))


def debtor_history(conn, debtor_id) -> dict:
    view = engine.load_view(conn, debtor_id)
    settled = [i for i in view.invoices if i.outstanding <= 0 and i.settled_on]
    late = [(i.settled_on - i.due_date).days for i in settled]
    pr = {r["status"]: r["n"] for r in db.rows(conn, "SELECT status, COUNT(*) n FROM promises WHERE debtor_id=? GROUP BY status", (debtor_id,))}
    last_p = db.row(conn, "SELECT * FROM promises WHERE debtor_id=? ORDER BY id DESC", (debtor_id,))
    attempts = {}
    for a in db.rows(conn, "SELECT * FROM attempts WHERE debtor_id=? ORDER BY id", (debtor_id,)):
        s = attempts.setdefault(a["action"], {"action": a["action"], "tried": 0, "worked": 0, "recovered_inr": 0})
        s["tried"] += 1
        if a["recovered"] > 0:
            s["worked"] += 1
            s["recovered_inr"] += a["recovered"]
    for s in attempts.values():
        s["recovered_inr"] = inr(s["recovered_inr"])
    out = {r["kind"]: r["n"] for r in db.rows(
        conn, "SELECT kind, COUNT(*) n FROM communications WHERE debtor_id=? AND direction='out' AND status='sent' GROUP BY kind", (debtor_id,))}
    last_out = db.row(conn, "SELECT MAX(sent_on) d FROM communications WHERE debtor_id=? AND direction='out' AND status='sent'", (debtor_id,))["d"]
    calls = db.row(conn, "SELECT COUNT(*) n FROM tasks WHERE debtor_id=? AND kind='call'", (debtor_id,))["n"]
    return {
        "payments": {"invoices_settled": len(settled),
                     "avg_days_late": round(sum(late) / len(late), 1) if late else None,
                     "on_time_pct": round(100 * sum(1 for x in late if x <= 0) / len(late)) if late else None},
        "promises": {"kept": pr.get("kept", 0), "broken": pr.get("broken", 0) + pr.get("partial", 0),
                     "pending": pr.get("pending", 0),
                     "last": ({"amount": inr(last_p["amount"]), "date": last_p["promised_date"], "status": last_p["status"]} if last_p else None)},
        "attempts": list(attempts.values()),
        "what_worked": [s["action"] for s in attempts.values() if s["worked"]],
        "outbound_sent": out, "last_outbound_on": last_out, "call_tasks": calls,
        "open_disputes": db.row(conn, "SELECT COUNT(*) n FROM disputes WHERE debtor_id=? AND status='open'", (debtor_id,))["n"],
        "unapplied_credit_inr": inr(view.unapplied_credit),
    }
