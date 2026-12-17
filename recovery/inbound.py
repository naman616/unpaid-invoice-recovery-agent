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
from email.utils import getaddresses, parsedate_to_datetime, parseaddr

from . import alerts, config, db, payments, replies
from .channels import wa_number


RELEVANT = re.compile(r"invoice|inv[-/ ]?\d|payment|paid|pay\b|dues?\b|outstanding|cheque|neft|rtgs|upi|credit note|dispute", re.I)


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


def _tokenize(value: str):
    """Split an Authentication-Results value on ';' at the top level only. Follows RFC 8601: quoted strings and nested
    comments are honoured, comments are dropped. Returns None if quotes or parentheses do not balance."""
    segs, cur, depth, quoted, i = [], [], 0, False, 0
    while i < len(value):
        ch = value[i]
        if quoted:
            cur.append(ch)
            if ch == "\\" and i + 1 < len(value):
                i += 1; cur.append(value[i])
            elif ch == '"':
                quoted = False
        elif depth:
            if ch == "\\":
                i += 1
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
        elif ch == "(":
            depth = 1; cur.append(" ")
        elif ch == '"':
            quoted = True; cur.append(ch)
        elif ch == ";":
            segs.append("".join(cur)); cur = []
        else:
            cur.append(ch)
        i += 1
    if quoted or depth:
        return None
    segs.append("".join(cur))
    return [x.strip() for x in segs]


def parse_auth_results(value: str):
    """-> (authserv_id, [(method, result, {property: value})]) or None when the header does not parse cleanly."""
    segs = _tokenize(value)
    if not segs or not re.fullmatch(r"[A-Za-z0-9.\-]+(\s+\d+)?", segs[0]):
        return None
    out = []
    for seg in segs[1:]:
        if seg.lower() == "none":
            continue
        m = re.fullmatch(r"([A-Za-z0-9\-]+)\s*=\s*([A-Za-z]+)((?:\s+[A-Za-z0-9\-]+\.[A-Za-z0-9\-]+\s*=\s*(?:\"[^\"]*\"|[^\s\"]+))*)\s*(?:\s+reason=(?:\"[^\"]*\"|\S+))?", seg)
        if not m:
            return None                                     # anything we cannot read exactly = untrusted
        props = {k.lower(): v.strip('"').lower() for k, v in re.findall(r"([A-Za-z0-9\-]+\.[A-Za-z0-9\-]+)\s*=\s*(\"[^\"]*\"|[^\s\"]+)", m.group(3))}
        out.append((m.group(1).lower(), m.group(2).lower(), props))
    return segs[0].split()[0].lower(), out


def trusted_sender(msg) -> bool:
    """Fails closed. Trusted only if: exactly one From address; the TOPMOST Authentication-Results header parses cleanly and
    was written by one of IMAP_AUTHSERV_ID (your own mail server); it has no failures; and it has a dmarc=pass (header.from)
    or dkim=pass (header.d) for exactly the sender's domain. Anything else is shown to a person instead of acted on."""
    froms = msg.get_all("From") or []
    addrs = getaddresses(froms)
    if len(froms) != 1 or len(addrs) != 1 or "@" not in addrs[0][1]:
        return False
    dom = addrs[0][1].rsplit("@", 1)[1].strip().lower()
    top = (msg.get_all("Authentication-Results") or [None])[0]
    parsed = parse_auth_results(str(top)) if top else None
    if not parsed or parsed[0] not in config.IMAP_AUTHSERV_ID:
        return False
    results = parsed[1]
    if any(r in ("fail", "softfail", "permerror", "temperror") for m, r, _ in results if m in ("dkim", "dmarc", "spf")):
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
    dom = sender.rsplit("@", 1)[-1]
    if dom in config.PAYMENT_ALERT_DOMAINS:                      # bank / UPI app alerts: read as payments, not as debtor replies
        if not trusted_sender(msg):
            db.audit(conn, "payment_alert_untrusted", {"sender": sender}, actor="system")
            return {"skipped": "payment alert failed the sender check"}
        part = msg.get_body(preferencelist=("plain", "html"))
        text = re.sub(r"<[^>]+>", " ", part.get_content()) if part else ""
        try:
            sent = parsedate_to_datetime(msg["Date"]).date()
        except Exception:
            sent = db.today(conn)
        a = alerts.parse_alert(text, sent)
        return {"payment_alert": payments.ingest(conn, [a])} if a else {"skipped": "bank mail that is not a credit"}
    body = clean_email_body(msg)
    if not find_debtor(conn, "email", sender) and not RELEVANT.search(body):
        return {"skipped": "unrelated mail"}                       # the whole mailbox is scanned; only money-related mail is kept
    return handle_inbound(conn, "email", sender, body, llm, suspicious=not trusted_sender(msg))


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
            out.append("mail: " + str(r.get("classification") or ("payment alert " + str(r["payment_alert"]) if r.get("payment_alert") else r.get("skipped")) or "unknown sender"))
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
