"""Realistic fake data: 15 debtors, 50 invoices, with every edge case the engine must handle.
Dates are relative to `anchor` (today) so some invoices are always overdue."""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from . import db, importer

CREDITOR = dict(name="Shree Ganesh Precision Components Pvt Ltd", gstin="27AABCS1234F1Z5",
                address="Plot 14, MIDC Bhosari, Pune 411026", email="accounts@shreeganesh.example.com",
                udyam_no="UDYAM-MH-26-0012345", udyam_date="2025-06-01", enterprise_type="small", activity="manufacturing")

DEBTORS = [  # name, city
    ("Bharat Auto Components Pvt Ltd", "Pune"), ("Sunrise Textiles Ltd", "Surat"), ("Patel Traders", "Ahmedabad"),
    ("Kaveri Engineering Works", "Coimbatore"), ("Lotus Exports Pvt Ltd", "Mumbai"), ("Mehta Packaging Industries", "Vapi"),
    ("Orient Steel Corporation", "Jamshedpur"), ("Deccan Polymers Pvt Ltd", "Hyderabad"), ("Greenfield Agro Foods", "Nashik"),
    ("Ganga Fabricators", "Kanpur"), ("Himalaya Foods Pvt Ltd", "Dehradun"), ("Konark Chemicals Ltd", "Bhubaneswar"),
    ("Rajputana Marble House", "Jaipur"), ("Konkan Seafoods Pvt Ltd", "Mangaluru"), ("Vindhya Cements Ltd", "Satna"),
]


def build(anchor: date) -> dict[str, pd.DataFrame]:
    ago = lambda n: anchor - timedelta(days=n)
    inv, rec, cn = [], [], []
    counter = [0]
    nums: dict[str, list[str]] = {}

    def add(di, days_ago, amount, credit_days=30, **kw):
        counter[0] += 1
        no = f"INV-26-{counter[0]:03d}"
        name = DEBTORS[di][0]
        nums.setdefault(name, []).append(no)
        row = dict(invoice_no=no, debtor=name, invoice_date=ago(days_ago).isoformat(), amount=amount, credit_days=credit_days,
                   supply_type="manufacturing")
        row.update({k: (v.isoformat() if isinstance(v, date) else v) for k, v in kw.items()})
        inv.append(row)
        return no

    def pay(di, days_ago, amount, ref, invoice_nos="", mode="NEFT"):
        rec.append(dict(ref=ref, debtor=DEBTORS[di][0], date=ago(days_ago).isoformat(), amount=amount, mode=mode, invoice_nos=invoice_nos))

    # 0 Bharat Auto: the demo debtor. Four overdue invoices, no payments, no disputes.
    for d, a in [(120, 240000), (95, 185000), (70, 310000), (50, 125000)]:
        add(0, d, a)
    # 1 Sunrise Textiles: good payer, one current invoice
    for k, (d, a) in enumerate([(200, 80000), (160, 95000), (120, 110000), (80, 130000)]):
        no = add(1, d, a); pay(1, d - 26, a, f"SUN-UTR-{k}", no)
    add(1, 20, 150000)
    # 2 Patel Traders: one trading-supply invoice (excluded from MSMED), rest overdue
    add(2, 110, 90000, supply_type="trading"); add(2, 75, 140000); add(2, 40, 60000); add(2, 10, 70000)
    # 3 Kaveri: part payment
    n = add(3, 130, 400000); pay(3, 90, 150000, "KAV-UTR-1", n); add(3, 60, 220000); add(3, 15, 100000)
    # 4 Lotus Exports: advance received before the first invoice
    pay(4, 150, 200000, "LOT-ADV-1"); add(4, 140, 160000); add(4, 70, 250000); add(4, 25, 90000)
    # 5 Mehta Packaging: credit note on an invoice and one on account
    a1 = add(5, 100, 300000); add(5, 55, 180000); add(5, 20, 75000)
    cn += [dict(cn_no="CN-26-01", debtor=DEBTORS[5][0], invoice_no=a1, date=ago(80).isoformat(), amount=40000, reason="Rate difference"),
           dict(cn_no="CN-26-02", debtor=DEBTORS[5][0], invoice_no="", date=ago(30).isoformat(), amount=15000, reason="Returned goods, on account")]
    # 6 Orient Steel: one payment against three invoices
    o = [add(6, 150, 100000), add(6, 130, 150000), add(6, 110, 120000)]; add(6, 45, 200000)
    pay(6, 100, 370000, "ORI-UTR-1", ";".join(f"{x}:{a}" for x, a in zip(o, (100000, 150000, 120000))), "RTGS")
    # 7 Deccan Polymers: 90-day terms, above the 45-day statutory cap
    add(7, 100, 200000, credit_days=90); add(7, 60, 120000, credit_days=90); add(7, 10, 85000, credit_days=90)
    # 8 Greenfield Agro: no agreed credit terms at all (15-day rule)
    for d, a in [(40, 85000), (30, 110000), (12, 60000)]:
        add(8, d, a, credit_days="")
    # 9 Ganga Fabricators: one supply before the Udyam registration date
    add(9, 600, 150000); add(9, 90, 220000); add(9, 35, 95000)
    # 10 Himalaya Foods: two part payments settle the first invoice (late)
    n1 = add(10, 140, 500000); pay(10, 110, 200000, "HIM-UTR-1", n1); pay(10, 70, 300000, "HIM-UTR-2", n1)
    n2 = add(10, 90, 100000); pay(10, 60, 100000, "HIM-UTR-3", n2); add(10, 30, 200000)
    # 11 Konark Chemicals: pays more than the invoice; the extra covers later invoices
    k1 = add(11, 80, 150000); pay(11, 50, 210000, "KON-UTR-1", k1); add(11, 20, 30000); add(11, 8, 90000)
    # 12 Rajputana Marble: acceptance came 25 days after invoice (objection removed)
    ar = ago(100) + timedelta(days=25)
    add(12, 100, 260000, credit_days=60, acceptance_date=ar); add(12, 50, 130000); add(12, 18, 80000)
    # 13 Konkan Seafoods: explicit due dates, one beyond the 45-day cap
    add(13, 120, 340000, due_date=ago(120) - timedelta(days=-75)); add(13, 70, 190000, due_date=ago(70) + timedelta(days=40)); add(13, 20, 95000)
    # 14 Vindhya Cements: the one who will dispute / refuse in the demo
    add(14, 85, 275000); add(14, 45, 160000); add(14, 5, 50000)

    deb = [dict(debtor=n, email=f"accounts@{n.split()[0].lower()}.example.com", phone=f"+91 98{i:02d}0 1{i:04d}",
                contact="Accounts Manager", gstin=f"27AAAC{i:04d}F1Z{i % 9 + 1}", address=f"{c}, India")
           for i, (n, c) in enumerate(DEBTORS)]
    return {"debtors": pd.DataFrame(deb), "invoices": pd.DataFrame(inv), "receipts": pd.DataFrame(rec), "credit_notes": pd.DataFrame(cn)}


def write_files(anchor: date, out: Path) -> list[Path]:
    out.mkdir(parents=True, exist_ok=True)
    t = build(anchor)
    paths = []
    for k, df in t.items():
        p = out / f"{k}.csv"; df.to_csv(p, index=False); paths.append(p)
    with pd.ExcelWriter(out / "sample_workbook.xlsx") as w:
        for k, df in t.items():
            df.to_excel(w, sheet_name=k, index=False)
    return paths


def load_sample(conn):
    """Set the supplier profile and import the generated data."""
    db.execute(conn, "UPDATE creditor SET name=?,gstin=?,address=?,email=?,udyam_no=?,udyam_date=?,enterprise_type=?,activity=? WHERE id=1",
               tuple(CREDITOR[k] for k in ("name", "gstin", "address", "email", "udyam_no", "udyam_date", "enterprise_type", "activity")))
    return importer.import_tables(conn, build(db.today(conn)))
