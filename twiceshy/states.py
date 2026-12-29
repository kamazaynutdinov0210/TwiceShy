"""Action and case state machines. The tables are in rulecore.py, next to the other rules that have a Rust
version. The database trigger actions_guard enforces the same action table."""
from .rulecore import CASE_TRANSITIONS, PERSON_CASE_TRANSITIONS, TRANSITIONS  # noqa: F401 (part of this interface)

TERMINAL = {s for s, nxt in TRANSITIONS.items() if not nxt}

# Refund states that may already have moved money (or are about to). Counted against the ceiling.
MONEY_AT_RISK = ("executing", "succeeded", "unknown", "awaiting_human")


class IllegalTransition(RuntimeError):
    pass


def check(from_state: str, to_state: str) -> None:
    if to_state not in TRANSITIONS.get(from_state, set()):
        raise IllegalTransition(f"{from_state} -> {to_state}")
