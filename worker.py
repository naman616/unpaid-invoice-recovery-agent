"""Background worker.  python worker.py          (loops forever)
                       python worker.py --once   (one pass, for testing)
Each pass: pull accounting data -> import bank statements -> read email -> run the scheduler (agent) -> email the owner a digest.
It never sends debtor messages by itself: drafts wait for your approval in the dashboard.
Paused automatically while the dashboard's simulated clock is on."""
import sys
import time
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from recovery import config, db, inbound, notify, scheduler, sync, webhook  # noqa: E402
from recovery.llm import get_llm  # noqa: E402


def step(conn, name, fn):
    try:
        res = fn()
        if res:
            sync.log(conn, name, True, res if isinstance(res, str) else "; ".join(map(str, res)))
        return res
    except Exception as e:
        sync.log(conn, name, False, e)
        return None


def cycle(conn, llm=None, connectors=None) -> dict:
    if db.get_setting(conn, "today"):
        db.execute(conn, "INSERT INTO settings VALUES('worker_last','paused: simulated clock is on') ON CONFLICT(key) DO UPDATE SET value=excluded.value")
        return {"paused": True}
    llm = llm or get_llm()
    out = {
        "sync": step(conn, "sync", lambda: sync.run_sync(conn, connectors)),
        "bank": step(conn, "bank", lambda: sync.run_bank_folder(conn)),
        "email": step(conn, "email-in", lambda: inbound.poll_imap(conn, llm)),
        "agent": step(conn, "agent", lambda: scheduler.tick(conn, db.today(conn), llm)),
        "notify": step(conn, "notify", lambda: notify.owner_digest(conn)),
    }
    stamp = datetime.now().isoformat(timespec="seconds")
    for k, v in (("worker_heartbeat", stamp), ("worker_last", "ok")):
        db.execute(conn, "INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", (k, v))
    return out


def main():
    conn = db.connect()
    if config.WHATSAPP_BACKEND == "cloud" or config.ALERT_WEBHOOK_TOKEN:
        webhook.start_in_thread()
        print(f"Webhook listening on {config.WEBHOOK_HOST}:{config.WHATSAPP_PORT} (/ for WhatsApp, /alert for phone payment alerts)")
    print(f"Worker started. Pass every {config.WORKER_INTERVAL_MIN:g} min. Connectors: {config.CONNECTORS or 'none'}")
    while True:
        print(datetime.now().strftime("%H:%M:%S"), cycle(conn))
        if "--once" in sys.argv:
            return
        time.sleep(config.WORKER_INTERVAL_MIN * 60)


if __name__ == "__main__":
    main()
