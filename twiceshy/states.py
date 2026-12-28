"""Action state machine. The database trigger actions_guard enforces the same table."""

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
TERMINAL = {s for s, nxt in TRANSITIONS.items() if not nxt}

# Refund states that may already have moved money (or are about to). Counted against the ceiling.
MONEY_AT_RISK = ("executing", "succeeded", "unknown", "awaiting_human")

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


class IllegalTransition(RuntimeError):
    pass


def check(from_state: str, to_state: str) -> None:
    if to_state not in TRANSITIONS.get(from_state, set()):
        raise IllegalTransition(f"{from_state} -> {to_state}")
