"""Human approval of drafted messages. This is the only path from draft to sent."""
from __future__ import annotations

from datetime import timedelta

from . import actions, db, mailer
from .engine import D

GAP_DAYS = {"legal_notice": 15}


def pending(conn):
    return db.rows(conn, "SELECT c.*, d.name debtor FROM communications c JOIN debtors d ON d.id=c.debtor_id "
                         "WHERE c.direction='out' AND c.status='pending_approval' ORDER BY c.id")


def approve(conn, comm_id, user="human", subject=None, body=None, mailer_obj=None):
    c = db.row(conn, "SELECT * FROM communications WHERE id=?", (comm_id,))
    if not c or c["status"] != "pending_approval":
        raise ValueError("message is not waiting for approval")
    now = db.today(conn)
    edited = (body is not None and body != c["body"]) or (subject is not None and subject != c["subject"])
    db.execute(conn, "UPDATE communications SET status='approved', approved_by=?, decided_on=?, subject=?, body=? WHERE id=?",
               (user, now.isoformat(), subject or c["subject"], body if body is not None else c["body"], comm_id))
    db.audit(conn, "message_approved", {"comm_id": comm_id, "edited": edited}, c["case_id"], c["debtor_id"], "human")
    mailer.send_approved(conn, comm_id, mailer_obj)
    case = db.row(conn, "SELECT * FROM cases WHERE id=?", (c["case_id"],))
    if case and case["status"] not in ("closed", "frozen"):
        gap = GAP_DAYS.get(c["kind"], 7)
        cur = D(case["next_action_date"]) or now
        if case["status"] != "promised":  # a promise date keeps its own follow-up
            db.update_case(conn, case["id"], next_action_date=max(cur, now + timedelta(days=gap)))


def reject(conn, comm_id, reason="", user="human"):
    c = db.row(conn, "SELECT * FROM communications WHERE id=?", (comm_id,))
    if not c or c["status"] != "pending_approval":
        raise ValueError("message is not waiting for approval")
    db.execute(conn, "UPDATE communications SET status='rejected', decided_on=?, approved_by=NULL, flags=? WHERE id=?",
               (db.today(conn).isoformat(), f"rejected: {reason}"[:300], comm_id))
    db.audit(conn, "message_rejected", {"comm_id": comm_id, "reason": reason}, c["case_id"], c["debtor_id"], "human")
    if c["case_id"]:
        actions.escalate_to_human(conn, c["case_id"], f"Draft {c['kind']} rejected: {reason or 'no reason given'}", "human")
