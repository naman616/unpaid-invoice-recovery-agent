"""Accounting connectors. Each one returns the same tables the manual importer takes
({'debtors','invoices','receipts','credit_notes'} DataFrames), so everything downstream is unchanged.
  folder : any accounting tool that can export Excel/CSV (Busy, Vyapar, Marg...): drop files in data/inbox/
  tally  : Tally Prime / ERP 9 over its local HTTP XML gateway (enable it in Tally: F12 > Advanced > ODBC/XML port 9000)
  zoho   : Zoho Books API v3 with an OAuth refresh token
The Tally and Zoho parsers follow the vendors' documented formats but were tested only on sample data I wrote."""
from __future__ import annotations

import json
import re
import shutil
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import date, datetime
from pathlib import Path

import pandas as pd

from . import config, importer


def _concat(parts: list[dict]) -> dict:
    out: dict = {}
    for p in parts:
        for k, df in p.items():
            out[k] = pd.concat([out[k], df]) if k in out else df
    return out


# ------------------------------------------------------------------ folder
class FolderConnector:
    name = "folder"

    def __init__(self, path=None):
        self.path = Path(path or config.INBOX_DIR)
        self.done: list[Path] = []
        self.errors: list[str] = []

    def fetch(self) -> dict:
        self.path.mkdir(parents=True, exist_ok=True)
        parts = []
        for f in sorted(self.path.iterdir()):
            if f.is_file() and f.suffix.lower() in (".csv", ".xlsx", ".xlsm", ".xls"):
                try:
                    parts.append(importer.read_file(str(f), f.name)); self.done.append(f)
                except Exception as e:
                    self.errors.append(f"{f.name}: {e}")
        return _concat(parts)

    def finish(self):
        """Move imported files aside so they are not read twice."""
        dest = self.path / "processed"; dest.mkdir(exist_ok=True)
        for f in self.done:
            shutil.move(str(f), str(dest / f"{datetime.now():%Y%m%d-%H%M%S}-{f.name}"))
        self.done = []


# ------------------------------------------------------------------ tally
def fy_start(today: date) -> date:
    return date(today.year if today.month >= 4 else today.year - 1, 4, 1)


class TallyConnector:
    name = "tally"

    def __init__(self, url=None, company=None, today: date | None = None):
        self.url, self.company = url or config.TALLY_URL, company if company is not None else config.TALLY_COMPANY
        self.today = today or date.today()

    def request_xml(self) -> str:
        co = f"<SVCURRENTCOMPANY>{self.company}</SVCURRENTCOMPANY>" if self.company else ""
        return ("<ENVELOPE><HEADER><VERSION>1</VERSION><TALLYREQUEST>Export</TALLYREQUEST><TYPE>Collection</TYPE><ID>RecoveryVouchers</ID></HEADER>"
                "<BODY><DESC><STATICVARIABLES><SVEXPORTFORMAT>$$SysName:XML</SVEXPORTFORMAT>"
                f"<SVFROMDATE>{fy_start(self.today):%Y%m%d}</SVFROMDATE><SVTODATE>{self.today:%Y%m%d}</SVTODATE>{co}</STATICVARIABLES>"
                '<TDL><TDLMESSAGE><COLLECTION NAME="RecoveryVouchers" ISMODIFY="No"><TYPE>Voucher</TYPE>'
                "<FETCH>DATE,VOUCHERTYPENAME,VOUCHERNUMBER,PARTYLEDGERNAME,REFERENCE,NARRATION,ISCANCELLED,ALLLEDGERENTRIES.LIST</FETCH>"
                "</COLLECTION></TDLMESSAGE></TDL></DESC></BODY></ENVELOPE>")

    def _post(self, xml: str) -> str:
        req = urllib.request.Request(self.url, data=xml.encode("utf-8"), headers={"Content-Type": "text/xml"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read().decode("utf-8", errors="replace")

    def fetch(self) -> dict:
        return parse_tally(self._post(self.request_xml()))


def parse_tally(xml_text: str) -> dict:
    """Tally voucher XML -> invoices (Sales), receipts (Receipt), credit notes (Credit Note). Cancelled vouchers are skipped."""
    if re.search(r"<!(DOCTYPE|ENTITY)", xml_text, re.I):  # no DTDs: blocks entity-expansion attacks
        raise ValueError("Tally reply contains a DTD/entity declaration; refusing to parse")
    xml_text = re.sub(r"&#(?:[0-9]|1[0-9]|2[0-9]|3[01]);", "", xml_text)  # Tally emits illegal control-char entities
    root = ET.fromstring(xml_text)
    inv, rec, cn = [], [], []

    def num(s):
        try:
            return abs(float(re.sub(r"[^\d.\-]", "", s or "")))
        except ValueError:
            return 0.0

    for v in root.iter("VOUCHER"):
        vtype = (v.findtext("VOUCHERTYPENAME") or v.get("VCHTYPE") or "").strip().lower()
        if (v.findtext("ISCANCELLED") or "").strip().lower() == "yes":
            continue
        party, number = (v.findtext("PARTYLEDGERNAME") or "").strip(), (v.findtext("VOUCHERNUMBER") or "").strip()
        d = (v.findtext("DATE") or "").strip()
        if not (party and number and re.fullmatch(r"\d{8}", d)):
            continue
        iso = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        entries = [e for tag in ("ALLLEDGERENTRIES.LIST", "LEDGERENTRIES.LIST") for e in v.findall(tag)]
        mine = next((e for e in entries if (e.findtext("LEDGERNAME") or "").strip() == party), None)
        amount = num(mine.findtext("AMOUNT")) if mine is not None else 0.0
        allocs = [(a.findtext("NAME") or "", num(a.findtext("AMOUNT")), (a.findtext("BILLTYPE") or "").strip().lower(), a.findtext("BILLCREDITPERIOD") or "")
                  for a in (mine.findall("BILLALLOCATIONS.LIST") if mine is not None else [])]
        if amount <= 0:
            continue
        agst = [(n.strip(), a) for n, a, t, _ in allocs if t.startswith("agst") and n.strip()]
        if vtype in config.TALLY_SALES_TYPES:
            days = next((int(m.group(1)) for *_, cp in allocs if (m := re.search(r"(\d+)", cp))), None)
            inv.append({"invoice_no": number, "debtor": party, "invoice_date": iso, "amount": amount, "credit_days": days})
        elif vtype in config.TALLY_RECEIPT_TYPES:
            rec.append({"ref": number, "debtor": party, "date": iso, "amount": amount, "mode": "tally",
                        "invoice_nos": ";".join(f"{n}:{a}" for n, a in agst)})
        elif vtype in config.TALLY_CREDIT_NOTE_TYPES:
            cn.append({"cn_no": number, "debtor": party, "invoice_no": agst[0][0] if len(agst) == 1 else "", "date": iso, "amount": amount,
                       "reason": (v.findtext("NARRATION") or "")[:200]})
    return {k: pd.DataFrame(x) for k, x in (("invoices", inv), ("receipts", rec), ("credit_notes", cn)) if x}


# ------------------------------------------------------------------ zoho
class ZohoConnector:
    name = "zoho"

    def __init__(self):
        self.dc = config.ZOHO_DC
        self._token = None

    def _json(self, url: str, headers=None, data=None) -> dict:
        req = urllib.request.Request(url, headers=headers or {}, data=data)
        with urllib.request.urlopen(req, timeout=60) as r:
            return json.loads(r.read())

    def token(self) -> str:
        if not self._token:
            q = urllib.parse.urlencode({"refresh_token": config.ZOHO_REFRESH_TOKEN, "client_id": config.ZOHO_CLIENT_ID,
                                        "client_secret": config.ZOHO_CLIENT_SECRET, "grant_type": "refresh_token"})
            self._token = self._json(f"https://accounts.zoho.{self.dc}/oauth/v2/token?{q}", data=b"")["access_token"]
        return self._token

    def _pages(self, path: str, key: str, **params):
        page = 1
        while True:
            q = urllib.parse.urlencode({"organization_id": config.ZOHO_ORG_ID, "page": page, "per_page": 200, **params})
            data = self._json(f"https://www.zohoapis.{self.dc}/books/v3/{path}?{q}", {"Authorization": f"Zoho-oauthtoken {self.token()}"})
            yield from data.get(key, [])
            if not data.get("page_context", {}).get("has_more_page"):
                return
            page += 1

    def fetch(self) -> dict:
        contacts = [{"debtor": c["contact_name"], "email": c.get("email", ""), "phone": c.get("mobile") or c.get("phone", "")}
                    for c in self._pages("contacts", "contacts", contact_type="customer")]
        invoices = [{"invoice_no": i["invoice_number"], "debtor": i["customer_name"], "invoice_date": i["date"], "amount": i["total"],
                     "due_date": i.get("due_date") or None}
                    for i in self._pages("invoices", "invoices") if i.get("status") not in ("draft", "void")]
        receipts = [{"ref": p.get("reference_number") or p["payment_number"], "debtor": p["customer_name"], "date": p["date"],
                     "amount": p["amount"], "mode": p.get("payment_mode", "zoho"),
                     "invoice_nos": ";".join(f"{x['invoice_number']}:{x['amount_applied']}" for x in p.get("invoices", []))}
                    for p in self._pages("customerpayments", "customerpayments")]
        credit = [{"cn_no": c["creditnote_number"], "debtor": c["customer_name"], "date": c["date"], "amount": c["total"], "reason": "zoho"}
                  for c in self._pages("creditnotes", "creditnotes") if c.get("status") != "void"]
        return {k: pd.DataFrame(x) for k, x in (("debtors", contacts), ("invoices", invoices), ("receipts", receipts), ("credit_notes", credit)) if x}


def configured() -> list:
    makers = {"folder": FolderConnector, "tally": TallyConnector, "zoho": ZohoConnector}
    return [makers[n]() for n in config.CONNECTORS if n in makers]
