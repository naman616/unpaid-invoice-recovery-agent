"""Tell the owner when something needs them. Counts only: no debtor text is ever put in these emails."""
from __future__ import annotations

from datetime import datetime

from . import config, db, mailer


def owner_digest(conn, mailer_obj=None) -> str | None:
    if not config.NOTIFY_OWNER:
        return None
    to = db.creditor(conn)["email"]
    pending = db.row(conn, "SELECT COUNT(*) n FROM communications WHERE direction='out' AND status='pending_approval'")["n"]
    tasks = db.row(conn, "SELECT COUNT(*) n FROM tasks WHERE status='open'")["n"]
    if not to or not (pending or tasks):
        return None
    key = f"{db.today(conn)}:{pending}:{tasks}"  # once per day per distinct situation
    if db.row(conn, "SELECT 1 FROM notified WHERE key=?", (key,)):
        return None
    body = (f"Invoice Recovery needs you:\n\n  {pending} message(s) waiting for your approval\n  {tasks} open task(s)\n\n"
            f"Open the dashboard: {config.DASHBOARD_URL}\n")
    ref = (mailer_obj or mailer.get_mailer()).send(to, f"Invoice Recovery: {pending} approval(s), {tasks} task(s)", body)
    db.execute(conn, "INSERT INTO notified VALUES(?,?)", (key, datetime.now().isoformat(timespec="seconds")))
    db.audit(conn, "owner_notified", {"pending": pending, "tasks": tasks, "ref": ref}, actor="system")
    return key
