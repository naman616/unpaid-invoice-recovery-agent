"""Deterministic state changes shared by the agent tools, reply handling, scheduler and dashboard."""
from __future__ import annotations

from datetime import date, timedelta

from . import db


def create_task(conn, case_id, debtor_id, kind, note, due: date | None = None, actor="agent"):
    tid = db.execute(conn, "INSERT INTO tasks(case_id,debtor_id,kind,note,due_date,created_on) VALUES(?,?,?,?,?,?)",
                     (case_id, debtor_id, kind, note[:1500], due.isoformat() if due else None, db.today(conn).isoformat()))
    db.audit(conn, "task_created", {"task_id": tid, "kind": kind, "note": note[:300]}, case_id, debtor_id, actor)
    return tid


def escalate_to_human(conn, case_id, reason, actor="agent"):
    c = db.row(conn, "SELECT * FROM cases WHERE id=?", (case_id,))
    if db.row(conn, "SELECT 1 FROM tasks WHERE case_id=? AND kind='human_review' AND status='open' AND note=?", (case_id, reason[:1500])):
        return None
    tid = create_task(conn, case_id, c["debtor_id"], "human_review", reason, db.today(conn), actor)
    if c["status"] in ("open", "promised"):
        db.update_case(conn, case_id, status="needs_human")
    return tid


def judge_promise(conn, p, today: date) -> tuple[str, int]:
    """Kept / partial / broken for a promise whose date has passed: money received from logging until the promised date."""
    got = db.row(conn, "SELECT COALESCE(SUM(amount),0) s FROM receipts WHERE debtor_id=? AND date>=? AND date<=?",
                 (p["debtor_id"], p["created_on"], p["promised_date"]))["s"]
    status = "kept" if got >= p["amount"] else ("partial" if got > 0 else "broken")
    db.execute(conn, "UPDATE promises SET status=?, resolved_on=?, received=? WHERE id=?", (status, today.isoformat(), got, p["id"]))
    return status, got


def log_promise(conn, case_id, debtor_id, amount: int, when: date, source_comm_id=None, note="", actor="agent"):
    now = db.today(conn)
    if when < now:
        raise ValueError("promise date is in the past")
    if db.row(conn, "SELECT COUNT(*) n FROM promises WHERE debtor_id=? AND status='superseded'", (debtor_id,))["n"] >= 2:
        raise ValueError("debtor has already revised a promise twice; a human must decide")
    # a replaced promise whose date has already passed is judged on the money received, not erased
    for old in db.rows(conn, "SELECT * FROM promises WHERE debtor_id=? AND status='pending' AND promised_date<?", (debtor_id, now.isoformat())):
        status, got = judge_promise(conn, old, now)
        db.audit(conn, "promise_checked", {"promise_id": old["id"], "result": status, "received": got, "when": "on replacement"}, case_id, debtor_id, actor)
    db.execute(conn, "UPDATE promises SET status='superseded', resolved_on=? WHERE debtor_id=? AND status='pending'",
               (now.isoformat(), debtor_id))
    pid = db.execute(conn, "INSERT INTO promises(case_id,debtor_id,amount,promised_date,created_on,source_comm_id,note) VALUES(?,?,?,?,?,?,?)",
                     (case_id, debtor_id, amount, when.isoformat(), now.isoformat(), source_comm_id, note[:300]))
    db.update_case(conn, case_id, status="promised", next_action_date=when + timedelta(days=1))
    db.audit(conn, "promise_logged", {"promise_id": pid, "amount": amount, "date": when}, case_id, debtor_id, actor)
    return pid


def flag_dispute(conn, case_id, debtor_id, reason, invoice_ids=None, actor="agent"):
    """Freezes automated follow-up for the case until a human resolves the dispute."""
    now = db.today(conn).isoformat()
    ids = list(invoice_ids) if invoice_ids else [None]
    for iid in ids:
        db.execute(conn, "INSERT INTO disputes(case_id,debtor_id,invoice_id,reason,created_on) VALUES(?,?,?,?,?)",
                   (case_id, debtor_id, iid, reason[:1000], now))
    n = db.execute(conn, "UPDATE communications SET status='withdrawn' WHERE case_id=? AND direction='out' AND status='pending_approval'", (case_id,))
    db.update_case(conn, case_id, status="frozen")
    db.execute(conn, "UPDATE promises SET status='superseded', resolved_on=? WHERE debtor_id=? AND status='pending'", (now, debtor_id))
    create_task(conn, case_id, debtor_id, "dispute_review", f"Dispute raised: {reason[:300]}", db.today(conn), actor)
    db.audit(conn, "dispute_flagged", {"invoice_ids": invoice_ids, "reason": reason[:300]}, case_id, debtor_id, actor)


def resolve_disputes(conn, case_id, note="resolved by human"):
    c = db.row(conn, "SELECT * FROM cases WHERE id=?", (case_id,))
    now = db.today(conn)
    db.execute(conn, "UPDATE disputes SET status='resolved', resolved_on=? WHERE case_id=? AND status='open'", (now.isoformat(), case_id))
    db.execute(conn, "UPDATE tasks SET status='done', done_on=? WHERE case_id=? AND kind='dispute_review' AND status='open'", (now.isoformat(), case_id))
    db.update_case(conn, case_id, status="open", next_action_date=now)
    db.audit(conn, "dispute_resolved", {"note": note}, case_id, c["debtor_id"], "human")


def complete_task(conn, task_id, actor="human"):
    t = db.row(conn, "SELECT * FROM tasks WHERE id=?", (task_id,))
    db.execute(conn, "UPDATE tasks SET status='done', done_on=? WHERE id=?", (db.today(conn).isoformat(), task_id))
    if t["kind"] == "human_review":
        c = db.row(conn, "SELECT * FROM cases WHERE id=?", (t["case_id"],))
        if c and c["status"] == "needs_human":
            db.update_case(conn, c["id"], status="open", next_action_date=db.today(conn))
    db.audit(conn, "task_done", {"task_id": task_id, "kind": t["kind"]}, t["case_id"], t["debtor_id"], actor)


def record_attempt(conn, case_id, debtor_id, action, detail=""):
    return db.execute(conn, "INSERT INTO attempts(case_id,debtor_id,action,on_date,detail) VALUES(?,?,?,?,?)",
                      (case_id, debtor_id, action, db.today(conn).isoformat(), detail[:500]))


def set_attempt_outcome(conn, debtor_id, outcome, recovered=0):
    """Mark the latest attempt that has no outcome yet."""
    r = db.row(conn, "SELECT id FROM attempts WHERE debtor_id=? AND outcome IS NULL ORDER BY id DESC", (debtor_id,))
    if r:
        db.execute(conn, "UPDATE attempts SET outcome=?, recovered=? WHERE id=?", (outcome, recovered, r["id"]))
