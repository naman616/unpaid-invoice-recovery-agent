"""WhatsApp Business Cloud API (Meta). Mock backend by default: writes to data/outbox.log.
Real use needs a verified WhatsApp Business account. Free-form text only reaches a customer inside 24 hours of THEIR last
message; otherwise Meta requires a pre-approved template (set WHATSAPP_TEMPLATE, one body variable)."""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

from . import config

GRAPH = "https://graph.facebook.com/v21.0/{pid}/messages"


def wa_number(phone: str) -> str | None:
    """'+91 98765 43210' / '9876543210' -> '919876543210'."""
    d = re.sub(r"\D", "", phone or "")
    if len(d) == 10:
        d = "91" + d
    return d if 11 <= len(d) <= 15 else None


class WhatsAppMock:
    def send(self, to, subject, body):
        with open(config.OUTBOX_PATH, "a", encoding="utf-8") as f:
            f.write(f"--- WHATSAPP TO: {to}\n{subject}\n{body}\n\n")
        return "mock-wa-" + str(abs(hash((to, body))) % 10**8)


class WhatsAppCloud:
    def _post(self, payload: dict) -> dict:
        req = urllib.request.Request(GRAPH.format(pid=config.WHATSAPP_PHONE_NUMBER_ID), data=json.dumps(payload).encode(),
                                     headers={"Authorization": f"Bearer {config.WHATSAPP_TOKEN}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"WhatsApp error {e.code}: {e.read().decode(errors='replace')[:300]}")

    def send(self, to, subject, body):
        text = f"*{subject}*\n\n{body}"[:4000]
        base = {"messaging_product": "whatsapp", "to": to}
        try:
            r = self._post({**base, "type": "text", "text": {"body": text}})
        except RuntimeError as e:
            if config.WHATSAPP_TEMPLATE and "131047" in str(e):  # outside the 24-hour window
                flat = re.sub(r"\s*\n+\s*", " | ", f"{subject}: {body}")[:1000]
                r = self._post({**base, "type": "template", "template": {"name": config.WHATSAPP_TEMPLATE, "language": {"code": "en"},
                                "components": [{"type": "body", "parameters": [{"type": "text", "text": flat}]}]}})
            else:
                raise
        return r["messages"][0]["id"]


def get_whatsapp():
    return WhatsAppCloud() if config.WHATSAPP_BACKEND == "cloud" else WhatsAppMock()
