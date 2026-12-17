"""Daily scheduler: open cases, check promises, revisit cases that are due."""
from __future__ import annotations

from datetime import date, timedelta

from . import actions, agent, db, engine, memory
from .llm import get_llm
from .money import inr


def ensure_cases(conn, today):
    for d in db.rows(conn, "SELECT id FROM debtors"):
        if db.get_case(conn, d["id"]):
            continue
        v = engine.load_view(conn, d["id"], today)
        if v.undisputed_overdue > 0:
            db.open_case(conn, d["id"], today)


def check_promises(conn, today) -> list:
    """A promise made for date D is judged on D+1: did enough money arrive between logging and D?"""
    broken = []
    for p in db.rows(conn, "SELECT * FROM promises WHERE status='pending'"):
        due = engine.D(p["promised_date"])
        if today <= due:
            continue
        got = db.row(conn, "SELECT COALESCE(SUM(amount),0) s FROM receipts WHERE debtor_id=? AND date>=? AND date<=?",
                     (p["debtor_id"], p["created_on"], due.isoformat()))["s"]
        status = "kept" if got >= p["amount"] else ("partial" if got > 0 else "broken")
        db.execute(conn, "UPDATE promises SET status=?, resolved_on=?, received=? WHERE id=?", (status, today.isoformat(), got, p["id"]))
        db.audit(conn, "promise_checked", {"promise_id": p["id"], "promised": inr(p["amount"]), "received": inr(got), "result": status},
                 p["case_id"], p["debtor_id"], "scheduler")
        c = db.get_case(conn, p["debtor_id"])
        if c and c["status"] == "promised":
            db.update_case(conn, c["id"], status="open", next_action_date=today)
        if status == "kept":
            actions.set_attempt_outcome(conn, p["debtor_id"], "promise_kept", got)
        else:
            broken.append(p["case_id"] or (c["id"] if c else None))
    return [b for b in broken if b]


def close_paid_cases(conn, today):
    for c in db.rows(conn, "SELECT * FROM cases WHERE status!='closed'"):
        v = engine.load_view(conn, c["debtor_id"], today)
        if v.total_outstanding == 0:
            db.update_case(conn, c["id"], status="closed", closed_on=today.isoformat())
            db.audit(conn, "case_closed", {"reason": "nothing outstanding"}, c["id"], c["debtor_id"], "scheduler")


def tick(conn, today: date, llm=None) -> list[str]:
    """One day's work. Returns a short log of what happened."""
    llm = llm or get_llm()
    log = []
    ensure_cases(conn, today)
    broken_cases = check_promises(conn, today)
    memory.update_attempt_outcomes(conn, today)
    close_paid_cases(conn, today)
    for cid in dict.fromkeys(broken_cases):
        r = agent.run_case(conn, cid, "promise_broken", llm, today)
        log.append(f"case {cid}: promise broken -> {r.get('action', r.get('skipped'))}")
    for c in db.rows(conn, "SELECT * FROM cases WHERE status IN ('open','escalated') AND next_action_date<=? ORDER BY id", (today.isoformat(),)):
        if c["id"] in broken_cases:
            continue
        r = agent.run_case(conn, c["id"], "scheduled", llm, today)
        if "action" in r:
            log.append(f"case {c['id']}: {r['action']}")
    return log


def advance_to(conn, target: date, llm=None) -> list[str]:
    """Fast-forward the simulated clock one day at a time so nothing is skipped."""
    llm = llm or get_llm()
    out = []
    now = db.today(conn)
    while now < target:
        now += timedelta(days=1)
        db.set_today(conn, now)
        out += [f"{now:%d %b %Y} - {x}" for x in tick(conn, now, llm)]
    return out
