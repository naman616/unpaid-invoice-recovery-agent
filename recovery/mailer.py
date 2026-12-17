"""Sending. Only `send_approved` may send, and only a message a human has approved."""
from __future__ import annotations

import smtplib
from email.message import EmailMessage
from typing import Protocol

from . import config, db


class Mailer(Protocol):
    def send(self, to: str, subject: str, body: str) -> str: ...


class MockMailer:
    """v1: writes to data/outbox.log instead of sending."""
    def send(self, to, subject, body):
        with open(config.OUTBOX_PATH, "a", encoding="utf-8") as f:
            f.write(f"--- TO: {to}\nSUBJECT: {subject}\n{body}\n\n")
        return "mock-" + str(abs(hash((to, subject, body))) % 10**8)


class SMTPMailer:
    """Set EMAIL_BACKEND=smtp and SMTP_* in .env to use."""
    def send(self, to, subject, body):
        import os
        m = EmailMessage()
        m["From"], m["To"], m["Subject"] = os.environ["SMTP_FROM"], to, subject
        m.set_content(body)
        with smtplib.SMTP(os.environ["SMTP_HOST"], int(os.getenv("SMTP_PORT", "587"))) as s:
            s.starttls()
            s.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
            s.send_message(m)
        return m["Message-ID"] or "smtp-sent"


def get_mailer() -> Mailer:
    return SMTPMailer() if config.EMAIL_BACKEND == "smtp" else MockMailer()


def send_approved(conn, comm_id, mailer: Mailer | None = None):
    c = db.row(conn, "SELECT * FROM communications WHERE id=?", (comm_id,))
    if not c or c["direction"] != "out" or c["status"] != "approved" or not c["approved_by"]:
        raise PermissionError("refusing to send: message is not approved by a human")
    d = db.row(conn, "SELECT * FROM debtors WHERE id=?", (c["debtor_id"],))
    ref = (mailer or get_mailer()).send(d["email"] or "(no email on file)", c["subject"], c["body"])
    db.execute(conn, "UPDATE communications SET status='sent', sent_on=? WHERE id=?", (db.today(conn).isoformat(), comm_id))
    db.audit(conn, "message_sent", {"comm_id": comm_id, "ref": ref, "to": d["email"]}, c["case_id"], c["debtor_id"], "system")
