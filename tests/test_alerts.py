"""UPI / bank payment alerts: parsing, matching, learning payer ids, phone webhook."""
import json
from datetime import date

from conftest import debtor_id
from recovery import alerts, config, db, engine, inbound, payments
import test_automation as ta

import pytest

D = date(2026, 12, 10)


@pytest.fixture(autouse=True)
def trusted_authserv(monkeypatch):
    monkeypatch.setattr(config, "IMAP_AUTHSERV_ID", ["mx.example"])


def test_parse_real_looking_alerts():
    a = alerts.parse_alert("Rs 2,40,000.00 credited to a/c XX1234 on 10-12-26 by UPI Ref No 634512345678 from BHARAT AUTO COMPONENTS", D)
    assert (a["amount"], a["ref"], a["date"]) == (24000000, "634512345678", date(2026, 12, 10))
    assert alerts.parse_alert("You received ₹500 from RAMESH K via PhonePe. UTR: 987654321012", D)["amount"] == 50000
    assert alerts.parse_alert("INR 5,000.50 received from ABC TRADERS via UPI", D)["amount"] == 500050


def test_non_credits_are_ignored():
    for t in ("Rs 500 debited from a/c XX1234 UPI to SWIGGY", "Your OTP is 123456. Rs 5000 will be credited", "Rs 100 refunded to you",
              "Flat 50% off, get Rs 500 cashback", "Payment of Rs 700 failed", ""):
        assert alerts.parse_alert(t, D) is None


def test_alert_matches_debtor_and_applies(loaded):
    did = debtor_id(loaded, "Bharat"); start = engine.load_view(loaded, did).total_outstanding
    a = alerts.parse_alert("Rs 2,40,000.00 credited to a/c XX1234 by UPI Ref 634512345678 from BHARAT AUTO COMPONENTS PVT LTD", db.today(loaded))
    assert payments.ingest(loaded, [a])["auto"] == 1 and engine.load_view(loaded, did).total_outstanding == start - 24000000
    assert payments.ingest(loaded, [a])["duplicate"] == 1                       # same alert twice
    st = alerts.parse_alert("INR 2,40,000.00 received. UTR 634512345678 BHARAT AUTO", db.today(loaded))
    assert payments.ingest(loaded, [st])["duplicate"] == 1                      # same UPI ref later in a statement


def test_payer_alias_is_learned_after_a_person_confirms(loaded):
    did = debtor_id(loaded, "Bharat")
    a = alerts.parse_alert("You received Rs 12,345.00 from rajesh.k@okhdfc via UPI Ref 111122223333", db.today(loaded))
    assert payments.ingest(loaded, [a])["unmatched"] == 1
    t = db.row(loaded, "SELECT id FROM bank_txns ORDER BY id DESC")
    payments.apply_match(loaded, t["id"], did, None, "human")
    b = alerts.parse_alert("You received Rs 777.00 from rajesh.k@okhdfc via UPI Ref 444455556666", db.today(loaded))
    payments.ingest(loaded, [b])
    r = db.row(loaded, "SELECT debtor_id, status FROM bank_txns WHERE ref='444455556666'")
    assert (r["debtor_id"], r["status"]) == (did, "suggested")                                  # alias alone never auto-applies


def test_alias_rules(loaded):
    a, b = debtor_id(loaded, "Bharat"), debtor_id(loaded, "Vindhya")
    payments.learn_aliases(loaded, a, "Rs 5 from joe@okhdfc to shop@okaxis. remark: from evil@okhdfc")
    assert [r["alias"] for r in db.rows(loaded, "SELECT alias FROM payer_aliases")] == ["joe@okhdfc"]   # first payer id only, not 'to' or remarks
    payments.learn_aliases(loaded, b, "from joe@okhdfc")                                                 # taken by another debtor: not reassigned
    assert db.row(loaded, "SELECT debtor_id FROM payer_aliases")["debtor_id"] == a
    assert db.row(loaded, "SELECT COUNT(*) n FROM audit_log WHERE action='payer_alias_conflict'")["n"] == 1
    assert payments.alias_debtor(loaded, "credited. note joe@okhdfc.fake") is None                       # substring in a remark is not a match


def test_bank_alert_email_is_read_as_a_payment_not_a_reply(loaded, llm, monkeypatch):
    monkeypatch.setattr(config, "PAYMENT_ALERT_DOMAINS", ["hdfcbank.example"])
    raw = ta.make_mail("alerts@hdfcbank.example", "Rs 2,40,000.00 credited to a/c XX1234 UPI Ref 100200300400 from BHARAT AUTO COMPONENTS PVT LTD")
    r = inbound.process_email_bytes(loaded, raw, llm)
    assert r["payment_alert"]["auto"] == 1
    spoof = ta.make_mail("alerts@hdfcbank.example", "Rs 9,99,999.00 credited UPI Ref 999999999999 from BHARAT AUTO", Authentication_Results="evil.example; none")
    assert "failed the sender check" in inbound.process_email_bytes(loaded, spoof, llm)["skipped"]


def test_unrelated_mail_in_the_mailbox_is_skipped(loaded, llm):
    assert inbound.process_email_bytes(loaded, ta.make_mail("newsletter@shop.example", "Big sale this weekend!"), llm)["skipped"] == "unrelated mail"
    assert db.row(loaded, "SELECT COUNT(*) n FROM unmatched_inbox")["n"] == 0


def test_phone_forwarder_endpoint(loaded, monkeypatch):
    import threading, urllib.request, urllib.error
    from recovery import webhook
    monkeypatch.setattr(config, "ALERT_WEBHOOK_TOKEN", "s3cret")
    srv = webhook.start_in_thread(0)
    port = srv.server_address[1]
    monkeypatch.setattr(db, "connect", lambda *a, **k: loaded)
    def post(tok, text):
        req = urllib.request.Request(f"http://127.0.0.1:{port}/alert", json.dumps({"text": text}).encode(), {"X-Alert-Token": tok})
        try:
            return urllib.request.urlopen(req, timeout=5).status
        except urllib.error.HTTPError as e:
            return e.code
    try:
        assert post("wrong", "Rs 500 credited") == 403
        assert post("s3cret", "Rs 2,40,000.00 credited by UPI Ref 555566667777 from BHARAT AUTO COMPONENTS PVT LTD") == 200
    finally:
        srv.shutdown()
    assert db.row(loaded, "SELECT COUNT(*) n FROM receipts WHERE source='bank'")["n"] == 0      # forwarder never applies money itself
    assert db.row(loaded, "SELECT status FROM bank_txns")["status"] == "suggested"
