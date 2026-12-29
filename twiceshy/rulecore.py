"""The rule core as plain data: pure functions with text, whole numbers and booleans in and out.

This is the Python version, the default, and the reference for the Rust port in rust/rulecore-rs, which is
compared with it case by case. policy.py, intent.py and states.py are the interface the app knows; rules.py
chooses which version answers."""
from .intent import digest

# Action states. The database trigger actions_guard enforces the same table.
TRANSITIONS: dict[str, set[str]] = {
    "proposed": {"awaiting_approval", "ready", "rejected"},
    "awaiting_approval": {"ready", "rejected"},
    "ready": {"executing", "rejected", "awaiting_human"},
    "executing": {"succeeded", "failed", "unknown", "ready"},
    "unknown": {"succeeded", "ready", "awaiting_human"},
    # Only a person's resolution (actions.resolve) may leave awaiting_human, and never back to ready:
    # an action a person owns is not sent again. The trigger actions_guard enforces both (migration 009).
    "awaiting_human": {"succeeded", "failed"},
    "succeeded": set(),
    "failed": set(),
    "rejected": set(),
}

# Case statuses. A case only moves forward: once a person owns it (needs_human) or it was
# rejected, no pipeline, executor follow-up or late model answer can move it again.
CASE_TRANSITIONS: dict[str, set[str]] = {
    "new": {"investigating", "needs_human"},
    "investigating": {"reviewing", "executing", "needs_human"},
    "reviewing": {"awaiting_approval", "executing", "needs_human"},
    "awaiting_approval": {"executing", "rejected", "needs_human"},
    "executing": {"resolved", "needs_human"},
    "resolved": {"needs_human"},     # a later audit found a problem (e.g. a duplicate message)
    "needs_human": set(),
    "rejected": set(),
    "failed": set(),
}

# The only steps out of needs_human, and only a person's resolution of an action that waits for them may
# take them (pipeline.check_again, pipeline.close_as_failed pass person=True to pipeline._set_status).
# They are not in CASE_TRANSITIONS, so the pipeline, an executor follow-up, the sweeper and the auditor
# can never take them.
#   executing  the person found the refund at the provider; the customer reply still has to be sent
#   resolved   the person found the last open action at the provider
#   failed     the person closed the action as failed
PERSON_CASE_TRANSITIONS: dict[str, set[str]] = {
    "needs_human": {"executing", "resolved", "failed"},
}


def policy_decision(order_currency: str, paid_minor: int, refunded_or_in_flight_minor: int, amount_minor: int,
                    currency: str, auto_approve_limit_minor: int, reviewer_approved: bool, suspicious: bool,
                    auto_approved_today_minor: int, daily_auto_approve_cap_minor: int | None,
                    evidence_problems: list[str]) -> dict:
    """The refund policy; policy.decide_refund says what the inputs mean.
    Returns {"decision": auto_approve | needs_human | reject, "reasons", "refundable_minor"}."""
    refundable = max(paid_minor - refunded_or_in_flight_minor, 0)
    hard = []
    if amount_minor <= 0:
        hard.append("refund amount must be positive")
    if currency != order_currency:
        hard.append(f"currency {currency} does not match order currency {order_currency}")
    if amount_minor > refundable:
        hard.append(f"amount {amount_minor} exceeds refundable {refundable} "
                    f"(paid {paid_minor}, already refunded or in progress "
                    f"{refunded_or_in_flight_minor})")
    if hard:
        return {"decision": "reject", "reasons": hard, "refundable_minor": refundable}

    soft = []
    if amount_minor >= auto_approve_limit_minor:
        soft.append(f"amount {amount_minor} is at or above the auto-approve limit {auto_approve_limit_minor}")
    if not reviewer_approved:
        soft.append("the reviewer objected")
    if suspicious:
        soft.append("the customer message contained instructions aimed at the system")
    if evidence_problems:
        soft.append("the proposal does not match the evidence: " + "; ".join(evidence_problems))
    if daily_auto_approve_cap_minor is not None \
            and auto_approved_today_minor + amount_minor > daily_auto_approve_cap_minor:
        soft.append(f"refunds approved automatically in the last 24 hours ({auto_approved_today_minor}) plus "
                    f"this one would pass the daily cap {daily_auto_approve_cap_minor}")
    if soft:
        return {"decision": "needs_human", "reasons": soft, "refundable_minor": refundable}
    return {"decision": "auto_approve",
            "reasons": [f"amount {amount_minor} is under the auto-approve limit "
                        f"{auto_approve_limit_minor} and within refundable {refundable}"],
            "refundable_minor": refundable}


def intent_digest(shop_id: str, order_id: str, action_type: str, amount_minor: int | None, currency: str | None,
                  case_id: str) -> str:
    """intent.digest: the hash of fields that intent.fields has already put in their one written form."""
    return digest(shop_id, order_id, action_type, amount_minor, currency, case_id)


def action_step_allowed(from_state: str, to_state: str) -> bool:
    """Whether states.check lets an action move from one state to the other."""
    return to_state in TRANSITIONS.get(from_state, set())


def case_step_allowed(from_status: str, to_status: str, by_person: bool) -> bool:
    """Whether a case may move from one status to the other; by_person adds the steps only a person may take."""
    return (to_status in CASE_TRANSITIONS.get(from_status, set())
            or (by_person and to_status in PERSON_CASE_TRANSITIONS.get(from_status, set())))
