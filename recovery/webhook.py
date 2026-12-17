"""Tiny HTTP server that receives WhatsApp messages from Meta. Meta needs a public HTTPS address, so expose this port
with a tunnel (e.g. cloudflared or ngrok) or a reverse proxy. Requests without a valid signature are rejected."""
from __future__ import annotations

import hashlib
import hmac
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import alerts, config, db, inbound, payments
from .llm import get_llm


def valid_signature(body: bytes, header: str | None, secret: str) -> bool:
    if not secret or not header or not header.startswith("sha256="):
        return False
    return hmac.compare_digest(hmac.new(secret.encode(), body, hashlib.sha256).hexdigest(), header[7:])


class Handler(BaseHTTPRequestHandler):
    def _reply(self, code, text=""):
        self.send_response(code); self.send_header("Content-Type", "text/plain"); self.end_headers(); self.wfile.write(text.encode())

    def do_GET(self):  # Meta's one-time webhook verification
        q = parse_qs(urlparse(self.path).query)
        if q.get("hub.mode") == ["subscribe"] and config.WHATSAPP_VERIFY_TOKEN and q.get("hub.verify_token") == [config.WHATSAPP_VERIFY_TOKEN]:
            return self._reply(200, q.get("hub.challenge", [""])[0])
        self._reply(403, "forbidden")

    def _alert(self, body: bytes):
        """Phone SMS / notification forwarder: POST {"text": "..."} with header X-Alert-Token. The text is parsed as a payment alert."""
        tok = self.headers.get("X-Alert-Token") or ""
        if not config.ALERT_WEBHOOK_TOKEN or not hmac.compare_digest(tok, config.ALERT_WEBHOOK_TOKEN):
            return self._reply(403, "bad token")
        try:
            conn = db.connect()
            a = alerts.parse_alert(str(json.loads(body).get("text", "")), db.today(conn))
            # a text message can be forged by anyone who gets the token, so a person always confirms these
            res = payments.ingest(conn, [a], allow_auto=False) if a else "not a credit alert"
        except Exception as e:
            db.audit(db.connect(), "webhook_error", {"error": str(e)[:300]}, actor="system")
            return self._reply(400, "bad request")
        self._reply(200, json.dumps(res))

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(min(n, 1_000_000))
        if urlparse(self.path).path == "/alert":
            return self._alert(body)
        if not valid_signature(body, self.headers.get("X-Hub-Signature-256"), config.WHATSAPP_APP_SECRET):
            return self._reply(403, "bad signature")
        try:
            conn = db.connect()
            inbound.process_whatsapp_payload(conn, json.loads(body), get_llm())
        except Exception as e:  # always 200 so Meta does not retry forever; the failure is in the audit log
            db.audit(db.connect(), "webhook_error", {"error": str(e)[:300]}, actor="system")
        self._reply(200, "ok")

    def log_message(self, *a):
        pass


def start_in_thread(port: int | None = None) -> ThreadingHTTPServer:
    srv = ThreadingHTTPServer((config.WEBHOOK_HOST, port or config.WHATSAPP_PORT), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv
