# Legal assumptions (MSMED Act, 2006)

**Everything the system produces on this topic is a DRAFT for review by a qualified advocate or CA. This is not legal advice.**

## Verification status (read this first)
Checked on 16 Dec 2026 against RBI pages (rbi.org.in):
- **Verified:** Bank Rate raised from 5.75% to 6.25% with immediate effect on **4 Dec 2026** (RBI/2026-27/324; Monetary Policy Statement of 4 Dec 2026). The RBI home page "Current Rates" also shows 6.25%.
- **Level confirmed, date not:** 5.50% (MPC minutes of Feb and Apr 2026) and 5.75% (the rate before 4 Dec 2026, per the notification). The seeded effective dates 5 Dec 2025 and 7 Oct 2026 are my estimates. A circular dated 7 Oct 2026 (Id=13728) may be the 5.75% change; not opened.
- **Not verified:** every Bank Rate row before Dec 2025 (2022-2025) is a seed value from memory.
- The dashboard keeps warning until each row is ticked "verified" on the Import page. Interest figures for periods before 4 Dec 2026 depend on the unconfirmed rows.
- The statute summary below is from my own knowledge; I could not open the Act text.

## What the code does
| Rule | Implementation |
|---|---|
| s.15 due date | Agreed date, capped at 45 days from acceptance. No agreement: 15 days from acceptance. |
| Acceptance | `acceptance_date` if given; else day of delivery (`delivery_date`); else invoice date (deemed acceptance when no objection). |
| s.16 interest | 3 x RBI Bank Rate in force on each day, compounded with monthly rests (capitalised on each monthly anniversary of the first interest day). Daily accrual, 365-day year. |
| Rate source | `bank_rates` table, date-effective, editable on the Import page. No rate on/before a date = error, never a default. |
| s.18 | `legal.msme_case_file` builds a reference pack (parties, invoice-wise claim, rates, chronology, documents, procedure notes). |

## Eligibility (conservative; unsure = "review", which switches interest off)
Enabled for an invoice only if all hold:
1. Supplier has a Udyam number in the format `UDYAM-XX-00-0000000`.
2. Enterprise type is micro or small (medium/large excluded; unknown = review).
3. Supply is manufacturing or services. Traders are excluded by default (setting available but not recommended). Per-invoice `supply_type` overrides the business default.
4. Udyam registration date is on or before the date of acceptance (supplies before registration excluded, following my understanding of the Supreme Court's reading in *Silpi Industries v. Kerala SRTC* (2021) - verify).
   Missing registration date = review.

## Other assumptions (decisions I made; change them if your adviser disagrees)
- Payments reduce principal from the day they are applied; interest accrued earlier is kept. Once principal is nil, accrual stops (interest is not charged on interest alone).
- Interest is computed and pursued only on invoices with outstanding principal. Interest on invoices already paid late is not pursued automatically.
- A payment is applied at the start of its day (no interest that day on the amount paid).
- Receipts with no stated invoice apply to the oldest invoice first; an advance counts from the day the invoice exists. Credit notes reduce the invoice they name, otherwise the oldest.
- For eligible invoices the statutory due date is used for ageing and messages; otherwise the commercial due date (agreed date, or credit days, or 30 days).
- Buyer-side facts (e.g. whether the buyer disputed in writing within 15 days) are not known to the system; the case file lists them as documents to attach.
- Section 19 (75% pre-deposit for buyer appeals), s.23 (interest not deductible) and the "90 days" conciliation/arbitration target in s.18 are mentioned as notes only. Verify before relying on them.
- The system does not assess limitation periods, enforceability, GST/TDS effects, or jurisdiction.
