"""Refund policy as code. Pure functions: no model, no I/O. Facts come from our database.
The rules themselves are in rulecore.policy_decision; rules.py chooses the Python or the Rust version."""
from dataclasses import dataclass, field

from . import rules


@dataclass(frozen=True)
class OrderFacts:
    order_id: str
    currency: str
    paid_minor: int
    refunded_or_in_flight_minor: int


@dataclass(frozen=True)
class PolicyResult:
    decision: str                       # auto_approve | needs_human | reject
    reasons: list[str] = field(default_factory=list)
    refundable_minor: int = 0

    def as_dict(self) -> dict:
        return {"decision": self.decision, "reasons": self.reasons,
                "refundable_minor": self.refundable_minor}


def decide_refund(*, facts: OrderFacts, amount_minor: int, currency: str,
                  auto_approve_limit_minor: int, reviewer_approved: bool,
                  suspicious: bool, auto_approved_today_minor: int = 0,
                  daily_auto_approve_cap_minor: int | None = None,
                  evidence_problems: list[str] | tuple = ()) -> PolicyResult:
    """auto_approved_today_minor: refunds approved by this policy (not by a person) in the last
    24 hours for the same shop. Past daily_auto_approve_cap_minor, a person approves the rest.
    evidence_problems: what consistency.check found wrong with the proposal; any means a person approves."""
    return PolicyResult(**rules.policy_decision(
        facts.currency, facts.paid_minor, facts.refunded_or_in_flight_minor, amount_minor, currency,
        auto_approve_limit_minor, reviewer_approved, suspicious, auto_approved_today_minor,
        daily_auto_approve_cap_minor, list(evidence_problems)))
