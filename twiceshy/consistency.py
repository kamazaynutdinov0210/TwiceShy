"""Code-only checks of the investigator's proposal against the evidence it actually read.

The investigator's instructions say: only state facts that a tool returned, and look up the order,
its shipment and past refunds before proposing a refund. A model can ignore its instructions, so code
checks both against the raw tool results, without asking any model. A refund whose proposal fails
waits for a person's approval; a reply-only proposal that fails is not sent (see pipeline._run).

What this does not check: whether the text of a fact is true. It checks that the source a fact cites
was really read, not what the fact says about it."""
from .agents.schemas import Proposal

# Each source a fact may cite (schemas.SOURCES): the tool that reads it and its name in a problem.
SOURCES = {"order": ("get_order", "the order"), "payment": ("get_payment", "the payment"),
           "shipment": ("get_shipment", "the shipment"), "refunds": ("get_past_refunds", "the past refunds"),
           "policy": ("get_policy", "the policy")}
REFUND_NEEDS = ("order", "shipment", "refunds")    # "Look up the order, its shipment and past refunds"


def check(proposal: Proposal, evidence: list[dict]) -> list[str]:
    """One problem per source the proposal relies on that was never read without an error.
    Returns an empty list when there is none."""
    read = {e["tool"] for e in evidence if e.get("error") is None}
    needs: dict[str, list[str]] = {}
    if proposal.order_found:
        needs.setdefault("order", []).append("the proposal says the order was found")
    for fact in proposal.facts:
        why = needs.setdefault(fact.source, [])
        if "a fact cites it" not in why:
            why.append("a fact cites it")
    if proposal.proposed_action == "refund":
        for source in REFUND_NEEDS:
            needs.setdefault(source, []).append("a refund needs it")
    return [f"the investigator never read {name}, but {' and '.join(needs[source])}"
            for source, (tool, name) in SOURCES.items() if source in needs and tool not in read]
