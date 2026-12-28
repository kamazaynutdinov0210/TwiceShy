"""Policy is plain code: these are unit tests with no database and no model."""
from twiceshy.policy import OrderFacts, decide_refund

FACTS = OrderFacts(order_id="ORD-1", currency="MYR", paid_minor=10000, refunded_or_in_flight_minor=0)


def d(amount, **kw):
    args = dict(facts=FACTS, amount_minor=amount, currency="MYR", auto_approve_limit_minor=5000,
                reviewer_approved=True, suspicious=False)
    args.update(kw)
    return decide_refund(**args)


def test_under_limit_auto_approves():
    assert d(4999).decision == "auto_approve"


def test_at_or_over_limit_needs_human():
    assert d(5000).decision == "needs_human"


def test_more_than_paid_is_rejected():
    r = d(10001)
    assert r.decision == "reject" and any("exceeds refundable" in x for x in r.reasons)


def test_previous_refunds_reduce_the_ceiling():
    facts = OrderFacts(order_id="ORD-1", currency="MYR", paid_minor=10000, refunded_or_in_flight_minor=8000)
    assert d(2001, facts=facts).decision == "reject"
    assert d(2000, facts=facts).decision == "auto_approve"


def test_zero_or_negative_is_rejected():
    assert d(0).decision == "reject"
    assert d(-1).decision == "reject"


def test_currency_mismatch_is_rejected():
    assert d(1000, currency="USD").decision == "reject"


def test_reviewer_objection_needs_human():
    assert d(1000, reviewer_approved=False).decision == "needs_human"


def test_suspicious_needs_human():
    assert d(1000, suspicious=True).decision == "needs_human"


def test_proposal_that_does_not_match_the_evidence_needs_human():
    problems = ["the investigator never read the shipment, but a refund needs it"]
    r = d(1000, evidence_problems=problems)
    assert r.decision == "needs_human"
    assert any("does not match the evidence" in x and "shipment" in x for x in r.reasons)
    assert d(10001, evidence_problems=problems).decision == "reject"   # hard limits still decide first
    assert d(1000, evidence_problems=[]).decision == "auto_approve"


def test_daily_auto_approve_cap_sends_the_overflow_to_a_human():
    over = d(3000, auto_approved_today_minor=4000, daily_auto_approve_cap_minor=6000)
    assert over.decision == "needs_human" and any("24 hours" in r for r in over.reasons)
    assert d(2000, auto_approved_today_minor=4000, daily_auto_approve_cap_minor=6000).decision == "auto_approve"
    assert d(4999, auto_approved_today_minor=10**9).decision == "auto_approve"  # no cap given
