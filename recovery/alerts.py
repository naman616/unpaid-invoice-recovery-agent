"""Read UPI / bank credit alerts (email, SMS, app notification text) into payment rows.
The regexes cover the common Indian wording ("Rs 5,000.00 credited to a/c XX1234 ... UPI Ref No 6123...", "You received
₹500 from NAME", "INR 5,000 received from NAME via UPI"). They were written from typical wording, not from every bank's
real template, so check the first few alerts in the review list. Alert text is only used to FIND the debtor; it never
reaches the AI model."""
from __future__ import annotations

import re
from datetime import date

from . import importer

CREDIT = re.compile(r"\b(credited|received|deposited|paid you|has paid|sent you|payment received|money received)\b", re.I)
DEBIT = re.compile(r"\b(debited|withdrawn|withdrawal|paid to|sent to|spent|purchase|failed|declined|reversed|refund(?:ed)?|otp)\b", re.I)
AMOUNT = re.compile(r"(?:₹|rs\.?|inr)\s*([\d,]+(?:\.\d{1,2})?)", re.I)
REF = re.compile(r"(?:upi\s*)?(?:ref(?:erence)?\.?\s*(?:no\.?|number|id)?|utr|rrn|txn\s*id|transaction\s*id)\s*[:\-#]?\s*([A-Z0-9]{8,22})", re.I)
PAYER = re.compile(r"\bfrom\s+(?:vpa\s+)?([A-Za-z0-9._\-@ ]{3,60}?)(?=\s*(?:\(|\[|,|\.\s|\s+(?:on|via|using|ref|upi|utr|to|a/c|acct|in|at)\b|$))", re.I)
VPA = re.compile(r"\b[a-z0-9._\-]{2,}@[a-z][a-z0-9]{1,}\b", re.I)
DATE_RES = [
    (re.compile(r"\b(\d{1,2})[-/](\d{1,2})[-/](\d{2,4})\b"), "dmy"),
    (re.compile(r"\b(\d{1,2})[- ](jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*[- ,]*(\d{2,4})\b", re.I), "dMy"),
]
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def _date(text: str, default: date) -> date:
    for rx, kind in DATE_RES:
        m = rx.search(text)
        if m:
            try:
                d, mo, y = int(m[1]), (MONTHS[m[2][:3].lower()] if kind == "dMy" else int(m[2])), int(m[3])
                return date(y + 2000 if y < 100 else y, mo, d)
            except (ValueError, KeyError):
                pass
    return default


def payer_of(text: str) -> str | None:
    m = PAYER.search(text)
    return m.group(1).strip() if m else None


PAYER_VPA = re.compile(r"\b(?:from|by)\s+(?:vpa\s+)?([a-z0-9._\-]{2,}@[a-z][a-z0-9]+)\b", re.I)


def payer_vpas(text: str) -> set[str]:
    """Only the UPI id that follows 'from' / 'by' (the payer). Never ids after 'to' or in remarks."""
    m = PAYER_VPA.search(text or "")          # first only: later 'from x' can sit in a payer-written remark
    return {m.group(1).lower()} if m else set()


def parse_alert(text: str, received: date) -> dict | None:
    """-> {date, amount (paise), narration, ref} for a money-in alert; None for debits, OTPs, offers and anything unclear."""
    t = re.sub(r"\s+", " ", text or "").strip()[:1500]
    if not CREDIT.search(t) or DEBIT.search(t.replace("credited", "")):
        return None
    m = AMOUNT.search(t)
    if not m:
        return None
    amount = round(float(m.group(1).replace(",", "")) * 100)
    if amount <= 0:
        return None
    ref = REF.search(t)
    return {"date": _date(t, received), "amount": amount, "narration": importer.clean_text(t, 300), "ref": ref.group(1) if ref else ""}
