from datetime import date, timedelta
from decimal import Decimal

import pytest

from recovery import engine
from recovery.engine import D
from recovery.money import inr, to_paise

RATES = [(date(2025, 1, 1), Decimal("5.5"))]
CRED = {"udyam_no": "UDYAM-MH-18-0012345", "udyam_date": "2025-01-01", "enterprise_type": "micro",
        "activity": "manufacturing", "trader_eligible": 0}


def inv(i, dt, amt):
    return {"id": i, "date": D(dt), "amount": amt}


def ev(key, kind, dt, amt, alloc=()):
    return {"key": key, "kind": kind, "date": D(dt), "amount": amt, "ref": key, "alloc": list(alloc)}


def left(apps, iid, amount):
    return amount - sum(a["amount"] for a in apps[iid])


def test_indian_format():
    assert inr(42000000) == "₹4,20,000"
    assert inr(10000000000) == "₹10,00,00,000"
    assert inr(12345) == "₹123.45"
    assert inr(-500000) == "-₹5,000"
    assert to_paise("₹4,20,000") == 42000000


def test_part_payment():
    apps, un = engine.allocate([inv(1, "2026-01-01", 100000)], [ev("r1", "receipt", "2026-02-01", 40000, [(1, 40000)])], D("2026-03-01"))
    assert left(apps, 1, 100000) == 60000 and un == 0


def test_advance_applies_oldest_first_and_only_from_invoice_date():
    invs = [inv(1, "2026-03-01", 100000), inv(2, "2026-04-01", 100000)]
    apps, un = engine.allocate(invs, [ev("r1", "receipt", "2026-01-01", 130000)], D("2026-05-01"))
    assert left(apps, 1, 100000) == 0 and left(apps, 2, 100000) == 70000 and un == 0
    assert apps[1][0]["date"] == D("2026-03-01")  # advance counts from the day the invoice exists


def test_advance_before_invoice_exists_not_applied_yet():
    apps, un = engine.allocate([inv(1, "2026-03-01", 100000)], [ev("r1", "receipt", "2026-01-01", 50000)], D("2026-02-01"))
    assert apps == {} and un == 50000


def test_credit_note_on_invoice_and_on_account():
    invs = [inv(1, "2026-01-01", 100000), inv(2, "2026-01-10", 80000)]
    evs = [ev("c1", "credit", "2026-02-01", 10000, [(2, 10000)]), ev("c2", "credit", "2026-02-02", 5000)]
    apps, _ = engine.allocate(invs, evs, D("2026-03-01"))
    assert left(apps, 2, 80000) == 70000       # direct credit note
    assert left(apps, 1, 100000) == 95000      # on-account credit goes to the oldest


def test_one_payment_against_many_invoices():
    invs = [inv(1, "2026-01-01", 100000), inv(2, "2026-01-05", 150000), inv(3, "2026-01-09", 120000)]
    pay = ev("r1", "receipt", "2026-02-01", 370000, [(1, 100000), (2, 150000), (3, 120000)])
    apps, un = engine.allocate(invs, [pay], D("2026-03-01"))
    assert all(left(apps, i, a) == 0 for i, a in [(1, 100000), (2, 150000), (3, 120000)]) and un == 0


def test_explicit_allocation_beats_fifo():
    invs = [inv(1, "2026-01-01", 100000), inv(2, "2026-01-05", 100000)]
    apps, _ = engine.allocate(invs, [ev("r1", "receipt", "2026-02-01", 100000, [(2, 100000)])], D("2026-03-01"))
    assert left(apps, 1, 100000) == 100000 and left(apps, 2, 100000) == 0


def test_overpayment_is_unapplied_credit():
    apps, un = engine.allocate([inv(1, "2026-01-01", 100000)], [ev("r1", "receipt", "2026-02-01", 130000)], D("2026-03-01"))
    assert left(apps, 1, 100000) == 0 and un == 30000


def test_future_events_ignored():
    apps, _ = engine.allocate([inv(1, "2026-01-01", 100000)], [ev("r1", "receipt", "2026-06-01", 100000)], D("2026-03-01"))
    assert left(apps, 1, 100000) == 100000


# ---- due dates ----
def test_due_date_agreed_within_cap():
    d, _ = engine.statutory_due({"invoice_date": "2026-01-01", "credit_days": 30})
    assert d == date(2026, 1, 31)


def test_due_date_capped_at_45_days():
    d, why = engine.statutory_due({"invoice_date": "2026-01-01", "credit_days": 90})
    assert d == date(2026, 2, 15) and "capped" in why


def test_due_date_no_agreement_is_15_days():
    d, _ = engine.statutory_due({"invoice_date": "2026-01-01"})
    assert d == date(2026, 1, 16)


def test_due_date_counts_from_acceptance():
    d, _ = engine.statutory_due({"invoice_date": "2026-01-01", "acceptance_date": "2026-01-21", "credit_days": 90})
    assert d == date(2026, 3, 7)  # 21 Jan + 45


def test_explicit_due_date_also_capped():
    d, _ = engine.statutory_due({"invoice_date": "2026-01-01", "due_date": "2026-04-01"})
    assert d == date(2026, 2, 15)


# ---- eligibility ----
def test_eligible_micro_manufacturer():
    assert engine.msmed_eligibility(CRED, {"invoice_date": "2026-01-01"})[0] == "eligible"


def test_trader_excluded_by_default():
    assert engine.msmed_eligibility({**CRED, "activity": "trading"}, {"invoice_date": "2026-01-01"})[0] == "ineligible"
    assert engine.msmed_eligibility(CRED, {"invoice_date": "2026-01-01", "supply_type": "trading"})[0] == "ineligible"


def test_medium_enterprise_and_bad_udyam_ineligible():
    assert engine.msmed_eligibility({**CRED, "enterprise_type": "medium"}, {"invoice_date": "2026-01-01"})[0] == "ineligible"
    assert engine.msmed_eligibility({**CRED, "udyam_no": "12345"}, {"invoice_date": "2026-01-01"})[0] == "ineligible"


def test_udyam_after_supply_ineligible_and_unknowns_go_to_review():
    assert engine.msmed_eligibility(CRED, {"invoice_date": "2024-06-01"})[0] == "ineligible"
    assert engine.msmed_eligibility({**CRED, "activity": "unknown"}, {"invoice_date": "2026-01-01"})[0] == "review"
    assert engine.msmed_eligibility({**CRED, "udyam_date": None}, {"invoice_date": "2026-01-01"})[0] == "review"


# ---- interest ----
def paise(x): return int(Decimal(x).quantize(Decimal(1), "ROUND_HALF_UP"))


def test_interest_first_month_simple():
    due = date(2026, 1, 1)
    # first interest day 2 Jan; as_of 1 Feb = 31 days, before the first rest (2 Feb)
    got = engine.msmed_interest(10000000, [], due, date(2026, 2, 1), RATES)
    assert got["days"] == 31
    assert got["interest"] == paise(Decimal(10000000) * Decimal("0.165") * 31 / 365)


def test_interest_compounds_monthly():
    due = date(2026, 1, 1)
    P, r = Decimal(10000000), Decimal("0.165") / 365
    cap1 = Decimal(paise(P * r * 31))            # 2 Jan..1 Feb, capitalised on 2 Feb
    cap2 = Decimal(paise((P + cap1) * r * 28))   # 2 Feb..1 Mar, capitalised on 2 Mar
    expected = paise(cap1 + cap2 + (P + cap1 + cap2) * r)  # 2 Mar itself
    assert engine.msmed_interest(10000000, [], due, date(2026, 3, 2), RATES)["interest"] == expected
    simple = paise(P * r * 60)
    assert engine.msmed_interest(10000000, [], due, date(2026, 3, 2), RATES)["interest"] > simple


def test_interest_zero_when_not_overdue():
    assert engine.msmed_interest(100000, [], date(2026, 1, 1), date(2026, 1, 1), RATES)["interest"] == 0


def test_interest_follows_rate_change_and_part_payment():
    rates = [(date(2025, 1, 1), Decimal("5")), (date(2026, 1, 16), Decimal("6"))]
    due = date(2026, 1, 1)
    got = engine.msmed_interest(1000000, [(date(2026, 1, 11), 400000)], due, date(2026, 1, 20), rates)["interest"]
    exp = (Decimal(1000000) * Decimal("0.15") * 9 + Decimal(600000) * Decimal("0.15") * 5 + Decimal(600000) * Decimal("0.18") * 5) / 365
    assert got == paise(exp)  # 2-10 Jan on full, 11-15 Jan on 6,00,000 at 15%, 16-20 Jan at 18%


def test_missing_rate_is_an_error_not_a_default():
    with pytest.raises(engine.RateMissing):
        engine.msmed_interest(100000, [], date(2020, 1, 1), date(2020, 2, 1), RATES)
