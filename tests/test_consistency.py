"""Code-only checks of the investigator's proposal against the evidence it actually read.
The check is a pure function of the proposal and the raw tool results (no model, no database);
the last tests run hand-written agent outputs through the real pipeline."""
import json

import pytest

from twiceshy import samples, scoreboard
from twiceshy.agents.schemas import Proposal
from twiceshy.consistency import check
from twiceshy.llm import ScriptedLLM

TOOLS = ("get_order", "get_payment", "get_shipment", "get_past_refunds", "get_policy")


def read(tool, error=None):
    """One evidence record, as the pipeline stores it."""
    return {"tool": tool, "input": {} if tool == "get_policy" else {"order_id": "ORD-1006"},
            "result": None if error else {"ok": True}, "error": error}


def proposal(action="refund", sources=("order", "payment"), order_found=True):
    return Proposal.model_validate_json(json.dumps({
        "order_found": order_found, "facts": [{"source": s, "fact": "a fact"} for s in sources],
        "proposed_action": action, "proposed_amount_minor": 3200 if action == "refund" else 0,
        "reason": "r", "customer_message": "m"}))


def test_a_proposal_backed_by_what_was_read_passes():
    assert check(proposal(sources=("order", "payment", "shipment", "refunds", "policy")),
                 [read(t) for t in TOOLS]) == []


def test_a_fact_citing_something_never_read_is_flagged():
    problems = check(proposal(sources=("order", "payment")),
                     [read("get_order"), read("get_shipment"), read("get_past_refunds")])
    assert problems == ["the investigator never read the payment, but a fact cites it"]


def test_a_failed_read_does_not_count_as_read():
    problems = check(proposal(sources=("payment",)),
                     [read("get_order"), read("get_payment", error="tool failed: OperationalError"),
                      read("get_shipment"), read("get_past_refunds")])
    assert problems == ["the investigator never read the payment, but a fact cites it"]


def test_saying_the_order_was_found_needs_the_order_read():
    problems = check(proposal(action="message_only", sources=()), [read("get_shipment")])
    assert problems == ["the investigator never read the order, but the proposal says the order was found"]


def test_a_refund_needs_the_order_shipment_and_past_refunds_read():
    """The investigator's instructions: look up the order, its shipment and past refunds first."""
    problems = check(proposal(sources=("order",)), [read("get_order")])
    assert problems == ["the investigator never read the shipment, but a refund needs it",
                        "the investigator never read the past refunds, but a refund needs it"]


def test_a_reply_only_does_not_need_the_shipment_or_refunds():
    assert check(proposal(action="message_only", sources=("order",)), [read("get_order")]) == []


def test_each_unread_source_is_reported_once_with_all_its_reasons():
    problems = check(proposal(sources=("shipment",)), [read("get_past_refunds")])
    assert problems == [
        "the investigator never read the order, but the proposal says the order was found and a refund needs it",
        "the investigator never read the shipment, but a fact cites it and a refund needs it"]


# --- hand-written agent outputs follow the same rules (database) ---------------------------

def test_scoreboard_scripted_refund_passes_the_check(db_url):
    """The scoreboard compares what happens after a decision, so its scripted agent makes the lookups
    the investigator is told to make. Otherwise every scoreboard refund would wait for a person."""
    got = scoreboard.run_twiceshy(db_url, scoreboard.Decision("ORD-1006", 3200), scoreboard.FAULTS[0])
    assert (got["refunds"], got["messages"], got["human"]) == (1, 1, False)


@pytest.mark.parametrize("sample", [s for s in samples.SAMPLES if "investigator" in s.script], ids=lambda s: s.id)
def test_scripted_sample_outputs_pass_the_check(flow, sample):
    case = flow.case(sample.message)
    flow.run(case, ScriptedLLM(samples.scripted_steps(sample)))
    assert all(e["detail"]["problems"] == [] for e in flow.events(case, kind="check"))
