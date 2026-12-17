"""Pull data from the configured accounting connectors and bank folder."""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from . import config, connectors, db, importer, payments


def log(conn, source, ok, detail):
    db.execute(conn, "INSERT INTO sync_log(ts,source,ok,detail) VALUES(?,?,?,?)",
               (datetime.now().isoformat(timespec="seconds"), source, int(ok), str(detail)[:500]))


def run_sync(conn, conns=None) -> list[str]:
    out = []
    for c in conns if conns is not None else connectors.configured():
        try:
            tables = c.fetch()
            rep = importer.import_tables(conn, tables, source=c.name) if tables else None
            if hasattr(c, "finish"):
                c.finish()
            errs = getattr(c, "errors", []) + (rep.errors if rep else [])
            detail = (str(rep) if rep else "nothing new") + (f"; problems: {'; '.join(errs[:3])}" if errs else "")
            log(conn, c.name, not errs, detail); out.append(f"{c.name}: {detail}")
        except Exception as e:
            log(conn, c.name, False, e); out.append(f"{c.name}: FAILED {e}")
    dropped = payments.reconcile_with_books(conn)
    if dropped:
        out.append(f"removed {dropped} bank receipt(s) now present in your accounts")
    return out


def run_bank_folder(conn, folder=None) -> list[str]:
    res = payments.import_bank_folder(conn, folder or Path(config.INBOX_DIR) / "bank")
    for r in res:
        log(conn, "bank", "FAILED" not in r, r)
    return res
