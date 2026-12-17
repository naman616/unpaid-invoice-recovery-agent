"""Incoming replies from email (IMAP) and WhatsApp. Both end in replies.process_reply, which already treats the text as untrusted.
Known limitation: a sender address or phone number can be forged. A forged reply can at worst log a promise, raise a dispute
(which freezes follow-up and asks a human) or add a verify task. It can never change a balance or send anything."""
from __future__ import annotations

import email
import email.policy
import hashlib
import imaplib
import re
from datetime import datetime
from email.utils import getaddresses, parseaddr

from . import config, db, replies
from .channels import wa_number


def _seen(conn, msg_id: str) -> bool:
    """True if already processed; otherwise records it."""
    try:
        db.execute(conn, "INSERT INTO inbound_seen VALUES(?,?)", (msg_id, datetime.now().isoformat(timespec="seconds")))
        return False
    except Exception:
        return True


def find_debtor(conn, channel: str, sender: str):
    if channel == "email":
        return db.row(conn, "SELECT * FROM debtors WHERE lower(email)=lower(?)", (parseaddr(sender)[1].strip(),))
    n = wa_number(sender)
    if not n:
        return None
    for d in db.rows(conn, "SELECT * FROM debtors WHERE phone IS NOT NULL AND phone!=''"):
        if wa_number(d["phone"]) == n:
            return d
    return None


def handle_inbound(conn, channel: str, sender: str, text: str, llm=None, suspicious=False) -> dict:
    text = (text or "").strip()
    d = None if suspicious else find_debtor(conn, channel, sender)
    if not d or not text:
        if text:
            db.execute(conn, "INSERT INTO unmatched_inbox(ts,channel,sender,body) VALUES(?,?,?,?)",
                       (datetime.now().isoformat(timespec="seconds"), channel, sender[:200], text[:2000]))
            db.audit(conn, "inbound_unmatched", {"channel": channel, "sender": sender[:100], "suspicious": suspicious}, actor="system")
        return {"matched": False}
    r = replies.process_reply(conn, d["id"], text, channel, llm)
    return {"matched": True, "debtor": d["name"], **r}


def clean_email_body(msg) -> str:
    part = msg.get_body(preferencelist=("plain",))
    text = part.get_content() if part else ""
    lines = []
    for ln in text.splitlines():
        if ln.startswith(">") or re.match(r"^On .{5,120} wrote:\s*$", ln) or ln.startswith("-----Original Message"):
            break
        lines.append(ln)
    return "\n".join(lines).strip()[:4000]


def parse_auth_results(value: str) -> tuple[str, list[tuple[str, str, dict]]]:
    """'mx.example; dkim=pass header.d=a.com; dmarc=pass header.from=a.com' -> ('mx.example', [(method, result, props), ...])"""
    parts = [p.strip() for p in re.sub(r"\([^)]*\)", " ", value).split(";")]
    authserv = (parts[0].split() or [""])[0].lower() if parts else ""
    out = []
    for p in parts[1:]:
        m = re.match(r"^(dkim|dmarc|spf)\s*=\s*([a-z]+)\b(.*)$", p, re.I | re.S)
        if m:
            props = {k.lower(): v.strip('"').lower() for k, v in re.findall(r"(?:^|\s)(header\.[a-z]+)=([^\s;]+)", m.group(3), re.I)}
            out.append((m.group(1).lower(), m.group(2).lower(), props))
    return authserv, out


def trusted_sender(msg) -> bool:
    """One unambiguous From address and, when IMAP_REQUIRE_AUTH=1, a positive result for that exact domain.
    Only the TOPMOST Authentication-Results header counts, and only if its server id is one of IMAP_AUTHSERV_ID (your own
    mail server): anything below it, or added by the sender, is ignored. Parent domains do not count. A fail means untrusted.
    No pass / unknown server = treated as suspicious and shown to a person."""
    froms = msg.get_all("From") or []
    addrs = getaddresses(froms)
    if len(froms) != 1 or len(addrs) != 1 or "@" not in addrs[0][1]:
        return False
    dom = addrs[0][1].rsplit("@", 1)[1].strip().lower()
    top = (msg.get_all("Authentication-Results") or [None])[0]
    authserv, results = parse_auth_results(top) if top else ("", [])
    trusted_server = authserv in config.IMAP_AUTHSERV_ID
    if not config.IMAP_REQUIRE_AUTH:
        return not (trusted_server and any(r == "fail" for _, r, _ in results))
    if not trusted_server:
        return False
    if any(r == "fail" for _, r, _ in results):
        return False
    return any(r == "pass" and ((m == "dmarc" and pr.get("header.from") == dom) or (m == "dkim" and pr.get("header.d") == dom))
               for m, r, pr in results)


def process_email_bytes(conn, raw: bytes, llm=None) -> dict:
    msg = email.message_from_bytes(raw, policy=email.policy.default)
    mid = (msg["Message-ID"] or hashlib.md5(raw).hexdigest()).strip()
    sender = parseaddr(msg["From"] or "")[1].lower()
    if _seen(conn, "mail:" + mid):
        return {"skipped": "already processed"}
    own = {(config.IMAP_USER or "").lower(), (db.creditor(conn)["email"] or "").lower()} - {""}
    if sender in own or (msg["Auto-Submitted"] or "no").lower() != "no" or (msg["Precedence"] or "").lower() in ("bulk", "auto_reply", "junk"):
        return {"skipped": "auto-generated or own mail"}
    return handle_inbound(conn, "email", sender, clean_email_body(msg), llm, suspicious=not trusted_sender(msg))


def poll_imap(conn, llm=None, client=None) -> list[str]:
    """Read unseen mail. `client` is injectable for tests."""
    M = client
    if M is None:
        if not config.IMAP_HOST:
            return []
        M = imaplib.IMAP4_SSL(config.IMAP_HOST)
        M.login(config.IMAP_USER, config.IMAP_PASSWORD)
    out = []
    try:
        M.select(config.IMAP_FOLDER)
        _, data = M.search(None, "UNSEEN")
        for num in data[0].split():
            _, parts = M.fetch(num, "(BODY.PEEK[])")
            r = process_email_bytes(conn, parts[0][1], llm)
            M.store(num, "+FLAGS", "\\Seen")
            out.append(f"mail: {r.get('classification') or r.get('skipped') or ('unknown sender' if not r.get('matched') else '')}")
    finally:
        try:
            M.logout()
        except Exception:
            pass
    return out


def process_whatsapp_payload(conn, payload: dict, llm=None) -> list[dict]:
    """Meta webhook JSON -> replies. Text messages only; media is ignored."""
    out = []
    for entry in payload.get("entry", []):
        for ch in entry.get("changes", []):
            for m in ch.get("value", {}).get("messages", []):
                if m.get("type") != "text" or _seen(conn, "wa:" + m.get("id", "")):
                    continue
                out.append(handle_inbound(conn, "whatsapp", m.get("from", ""), m["text"].get("body", ""), llm))
    return out
