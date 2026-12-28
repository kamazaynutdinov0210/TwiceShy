"""Refund policy as code. Pure functions: no model, no I/O. Facts come from our database."""
from dataclasses import dataclass, field


@dataclass(frozen=True)
class OrderFacts:
    order_id: str
    currency: str
    paid_minor: int
    refunded_or_in_flight_minor: int

    @property
    def refundable_minor(self) -> int:
        return max(self.paid_minor - self.refunded_or_in_flight_minor, 0)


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
    refundable = facts.refundable_minor
    hard = []
    if amount_minor <= 0:
        hard.append("refund amount must be positive")
    if currency != facts.currency:
        hard.append(f"currency {currency} does not match order currency {facts.currency}")
    if amount_minor > refundable:
        hard.append(f"amount {amount_minor} exceeds refundable {refundable} "
                    f"(paid {facts.paid_minor}, already refunded or in progress "
                    f"{facts.refunded_or_in_flight_minor})")
    if hard:
        return PolicyResult("reject", hard, refundable)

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
        return PolicyResult("needs_human", soft, refundable)
    return PolicyResult("auto_approve", [f"amount {amount_minor} is under the auto-approve limit "
                                         f"{auto_approve_limit_minor} and within refundable {refundable}"],
                        refundable)
