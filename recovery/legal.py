"""Legal drafts. Pure templates filled from the deterministic engine. Always marked DRAFT for professional review."""
from __future__ import annotations

from . import db, engine
from .money import fmt_date, inr

BANNER = ("*** DRAFT - FOR REVIEW BY A QUALIFIED ADVOCATE / CA BEFORE USE. NOT LEGAL ADVICE. "
          "Rules and rates must be re-verified on the date of use. ***")


def _invoice_lines(invs):
    return "\n".join(f"  {i.invoice_no} | dated {fmt_date(i.invoice_date)} | due {fmt_date(i.due_date)} | "
                     f"outstanding {inr(i.outstanding)} | {i.days_overdue} days overdue" for i in invs)


def legal_notice_text(conn, debtor_id) -> tuple[str, str]:
    cred, deb = db.creditor(conn), db.row(conn, "SELECT * FROM debtors WHERE id=?", (debtor_id,))
    v = engine.load_view(conn, debtor_id)
    invs = v.undisputed()
    elig = [i for i in invs if i.msmed_status == "eligible"]
    sent = [fmt_date(r["sent_on"]) + f" ({r['kind']})" for r in db.rows(
        conn, "SELECT kind, sent_on FROM communications WHERE debtor_id=? AND direction='out' AND status='sent' ORDER BY id", (debtor_id,))]
    broken = db.rows(conn, "SELECT * FROM promises WHERE debtor_id=? AND status IN ('broken','partial')", (debtor_id,))
    lines = [BANNER, "", "LEGAL NOTICE - DEMAND FOR PAYMENT", f"Date: {fmt_date(db.today(conn))}", "",
             f"To: {deb['name']}", f"    {deb['address'] or '(address to be filled)'}", "",
             f"From: {cred['name']} (GSTIN {cred['gstin'] or 'n/a'}; Udyam {cred['udyam_no'] or 'n/a'})", "",
             f"Subject: Demand for payment of {inr(sum(i.outstanding for i in invs))} against unpaid invoices", "",
             "1. We supplied goods/services to you against the invoices below. The amounts remain unpaid:", "",
             _invoice_lines(invs), ""]
    n = 2
    if sent:
        lines += [f"{n}. We reminded you in writing on: {', '.join(sent)}."]; n += 1
    for b in broken:
        lines += [f"{n}. You promised to pay {inr(b['amount'])} by {fmt_date(b['promised_date'])}; this was not honoured."]; n += 1
    lines += [f"{n}. You are called upon to pay {inr(sum(i.outstanding for i in invs))} within 15 days of this notice."]; n += 1
    if elig:
        lines += [f"{n}. As a micro/small enterprise supplier registered under the MSMED Act, 2006, we are entitled to interest "
                  f"under Sections 15 and 16 at three times the RBI Bank Rate, compounded with monthly rests. Interest up to "
                  f"{fmt_date(db.today(conn))} on the eligible invoices ({', '.join(i.invoice_no for i in elig)}) is "
                  f"{inr(sum(i.interest for i in elig))}, and continues to accrue until payment."]; n += 1
    lines += [f"{n}. Failing payment, we will pursue remedies without further notice, including a reference to the "
              "Micro and Small Enterprises Facilitation Council under Section 18 of the MSMED Act, 2006 (where applicable) "
              "and civil recovery, at your cost and risk.", "", f"For {cred['name']}", "Authorised signatory", "", BANNER]
    return f"DRAFT Legal notice - {deb['name']}", "\n".join(lines)


def msme_case_file(conn, debtor_id) -> str:
    """Section 18 reference pack for the Facilitation Council / MSME ODR portal. Draft."""
    cred, deb = db.creditor(conn), db.row(conn, "SELECT * FROM debtors WHERE id=?", (debtor_id,))
    v = engine.load_view(conn, debtor_id)
    rates = db.load_rates(conn)
    open_ = v.open()
    elig = [i for i in open_ if i.msmed_status == "eligible"]
    rest = [i for i in open_ if i.msmed_status != "eligible"]
    L = [BANNER, "", f"# MSME Facilitation Council case file (Section 18) - DRAFT", f"Prepared: {fmt_date(db.today(conn))}", "",
         "## A. Supplier (claimant)", f"- Name: {cred['name']}", f"- Udyam registration: {cred['udyam_no'] or 'MISSING'} (registered {cred['udyam_date'] or 'date missing'})",
         f"- Enterprise type / activity: {cred['enterprise_type']} / {cred['activity']}", f"- GSTIN: {cred['gstin'] or 'n/a'}", "",
         "## B. Buyer (respondent)", f"- Name: {deb['name']}", f"- Address: {deb['address'] or '(to be filled)'}", f"- GSTIN: {deb['gstin'] or 'n/a'}",
         f"- Contact: {deb['contact'] or ''} {deb['email'] or ''} {deb['phone'] or ''}", "",
         "## C. Claim on eligible invoices (principal and interest to date)", "",
         "| Invoice | Invoice date | Acceptance | Due date (Sec 15) | Basis | Principal outstanding | Interest (Sec 16) | Disputed |",
         "|---|---|---|---|---|---|---|---|"]
    for i in elig:
        a = engine.acceptance_date({"invoice_date": i.invoice_date.isoformat(), **_inv_dates(conn, i.id)})
        L.append(f"| {i.invoice_no} | {fmt_date(i.invoice_date)} | {fmt_date(a)} | {fmt_date(i.due_date)} | {i.due_basis} | "
                 f"{inr(i.outstanding)} | {inr(i.interest)} | {'YES' if i.disputed else 'no'} |")
    L += ["", f"**Total principal:** {inr(sum(i.outstanding for i in elig))}  ",
          f"**Total interest to {fmt_date(db.today(conn))}:** {inr(sum(i.interest for i in elig))}", "",
          "## D. Interest method", "- Section 16: compound interest with monthly rests at three times the RBI Bank Rate in force for each period.",
          "- Daily accrual on principal plus interest capitalised at each monthly rest; payments reduce principal from their date.",
          "- Bank Rate table used (verify each against RBI notifications):", "", "| Effective from | Bank rate | x3 |", "|---|---|---|"]
    for d, r in rates:
        L.append(f"| {fmt_date(d)} | {r}% | {r * 3}% |")
    unv = db.row(conn, "SELECT COUNT(*) n FROM bank_rates WHERE verified=0")["n"]
    if unv:
        L.append(f"\n> WARNING: {unv} rate rows are marked unverified. Confirm before filing.")
    L += ["", "## E. Invoices NOT included (ineligible or needs review)"]
    L += [f"- {i.invoice_no}: {i.msmed_status} - {'; '.join(i.msmed_reasons)}" for i in rest] or ["- none"]
    L += ["", "## F. Recovery chronology"]
    for r in db.rows(conn, "SELECT * FROM communications WHERE debtor_id=? AND status IN ('sent','received') ORDER BY id", (debtor_id,)):
        L.append(f"- {fmt_date(r['sent_on'] or r['created_on'])}: {r['direction']} {r['kind'] or 'message'} - {(r['subject'] or '')[:80]}")
    for p in db.rows(conn, "SELECT * FROM promises WHERE debtor_id=? ORDER BY id", (debtor_id,)):
        L.append(f"- Promise of {inr(p['amount'])} by {fmt_date(p['promised_date'])}: {p['status']}")
    L += ["", "## G. Documents to attach", "- Tax invoices, purchase orders / contract, delivery challans / proof of delivery / acceptance",
          "- Udyam registration certificate; ledger statement; GST returns showing the invoices",
          "- Correspondence above; proof that no written objection was raised within 15 days of delivery",
          "- Written agreement on credit period, if any (Sec 15)", "",
          "## H. Procedure notes (verify with an advocate)",
          "- Sec 18(1): either party may refer a dispute to the Facilitation Council; the claim can be filed through the MSME Samadhaan / ODR portal.",
          "- Sec 18(2)-(3): the Council conciliates, then arbitrates if conciliation fails. Sec 18(5): aim to decide within 90 days of reference.",
          "- Sec 19: a buyer appealing an award must deposit 75% of the awarded amount.", "- Sec 23: interest paid is not deductible for the buyer under the Income-tax Act.", "", BANNER]
    return "\n".join(L)


def _inv_dates(conn, invoice_id):
    r = db.row(conn, "SELECT acceptance_date, delivery_date FROM invoices WHERE id=?", (invoice_id,))
    return {"acceptance_date": r["acceptance_date"], "delivery_date": r["delivery_date"]}
