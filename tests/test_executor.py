"""Executor, state machine and reconciliation. No AI involved."""
import pytest

from twiceshy.db import connect
from twiceshy.executor import SimulatedCrash


def test_happy_path_refunds_exactly_once(world):
    action = world.refund_action(2500)
    out = world.executor().run(action["id"])
    assert out.status == "succeeded"
    final = world.action(action["id"])
    assert final["state"] == "succeeded"
    assert final["provider_ref"].startswith("sim_re_")
    assert world.refunds_made(action["intent_key"]) == 1
    assert world.states(action["id"]) == ["proposed", "ready", "executing", "succeeded"]


def test_executing_is_saved_before_provider_call(world):
    action = world.refund_action(2500)
    seen = {}

    def peek(_action):
        seen["state"] = world.action(action["id"])["state"]

    world.executor(hooks={"before_provider_call": peek}).run(action["id"])
    assert seen["state"] == "executing"


def test_idempotency_key_and_metadata_are_the_intent_key(world):
    action = world.refund_action(2500)
    world.executor().run(action["id"])
    assert [c.intent_key for c in world.refunds.calls if c.op == "execute"] == [action["intent_key"]]


# --- crashes ---------------------------------------------------------------

def test_crash_before_provider_call_then_recover(world):
    action = world.refund_action(2500)
    with pytest.raises(SimulatedCrash):
        world.executor(hooks={"before_provider_call": "crash"}).run(action["id"])
    assert world.action(action["id"])["state"] == "executing"
    assert world.refunds_made() == 0

    world.expire_lease(action["id"])  # the crashed worker never comes back
    out = world.executor(worker="w2").run(action["id"])
    assert out.status == "succeeded"
    assert world.refunds_made(action["intent_key"]) == 1
    assert world.states(action["id"]) == [
        "proposed", "ready", "executing", "unknown", "ready", "executing", "succeeded"]


def test_crash_after_provider_call_then_recover(world):
    action = world.refund_action(2500)
    with pytest.raises(SimulatedCrash):
        world.executor(hooks={"after_provider_call": "crash"}).run(action["id"])
    assert world.refunds_made() == 1  # money moved, but we never saved it

    world.expire_lease(action["id"])
    out = world.executor(worker="w2").run(action["id"])
    assert out.status == "succeeded"
    assert world.refunds_made(action["intent_key"]) == 1
    assert world.states(action["id"])[-2:] == ["unknown", "succeeded"]
    assert sum(1 for c in world.refunds.calls if c.op == "execute") == 1


def test_crash_before_saving_result_rolls_back_then_recover(world):
    action = world.refund_action(2500)
    with pytest.raises(SimulatedCrash):
        world.executor(hooks={"before_save_result": "crash"}).run(action["id"])
    assert world.action(action["id"])["state"] == "executing"  # the save was rolled back
    assert world.refunds_made() == 1

    world.expire_lease(action["id"])
    out = world.executor(worker="w2").run(action["id"])
    assert out.status == "succeeded"
    assert world.refunds_made(action["intent_key"]) == 1
    assert world.action(action["id"])["provider_ref"].startswith("sim_re_")


def test_live_lease_is_not_stolen(world):
    action = world.refund_action(2500)
    with pytest.raises(SimulatedCrash):
        world.executor(hooks={"before_provider_call": "crash"}).run(action["id"])
    out = world.executor(worker="w2").run(action["id"])  # lease still valid
    assert out.status == "busy"
    assert world.action(action["id"])["state"] == "executing"


def test_late_worker_result_is_discarded_not_doubled(world):
    action = world.refund_action(2500)
    w2 = world.executor(worker="w2")

    def stall_then_lose_lease(_action):
        # w1 stalls; its lease expires; w2 recovers and finishes the refund first.
        world.expire_lease(action["id"])
        assert w2.run(action["id"]).status == "succeeded"

    out = world.executor(worker="w1", hooks={"before_provider_call": stall_then_lose_lease}).run(
        action["id"])
    assert out.status == "stale"
    assert world.action(action["id"])["state"] == "succeeded"
    assert world.refunds_made(action["intent_key"]) == 1  # provider idempotency caught w1's call


# --- unknown results --------------------------------------------------------

def test_lost_reply_after_success_is_reconciled(world):
    action = world.refund_action(2500)
    world.faults["lose_reply"] = 1
    out = world.executor().run(action["id"])
    assert out.status == "succeeded"
    assert world.refunds_made(action["intent_key"]) == 1
    ops = [c.op for c in world.refunds.calls]
    assert ops == ["execute", "lookup"]  # asked before retrying; found it; no second execute


def test_unknown_and_provider_cannot_be_queried_goes_to_human(world):
    action = world.refund_action(2500)
    world.faults["lose_reply"] = 1
    world.faults["lookup_down"] = True
    out = world.executor().run(action["id"])
    assert out.status == "awaiting_human"
    assert world.action(action["id"])["state"] == "awaiting_human"
    assert sum(1 for c in world.refunds.calls if c.op == "execute") == 1  # never blindly retried


def test_confirmed_absent_retries_with_same_key(world):
    action = world.refund_action(2500)
    world.faults["timeout_before_send"] = 1  # request never reached the provider
    out = world.executor().run(action["id"])
    assert out.status == "succeeded"
    execute_keys = [c.intent_key for c in world.refunds.calls if c.op == "execute"]
    assert execute_keys == [action["intent_key"], action["intent_key"]]
    assert world.refunds_made(action["intent_key"]) == 1


def test_a_found_refund_of_another_amount_is_not_taken_as_success(world):
    """The provider holds a refund for our intent key, but not the one we asked for: a person decides."""
    a = world.refund_action(3000)
    world.faults["lose_reply"] = 1
    assert world.executor(max_steps=1).run(a["id"]).status == "step_limit"
    with connect(world.db_url) as conn:
        conn.execute("update sim.refunds set amount_minor = 2000 where sandbox_id = %s", (world.sandbox_id,))
    assert world.executor().run(a["id"]).status == "awaiting_human"
    row = world.action(a["id"])
    assert row["provider_ref"] is None and "2000" in row["last_error"]
    assert world.refunds_made() == 1


def test_unexpected_exception_is_treated_as_unknown(world):
    action = world.refund_action(2500)
    world.faults["unexpected_error"] = 1
    out = world.executor().run(action["id"])
    assert out.status == "succeeded"
    assert "unknown" in world.states(action["id"])
    assert world.refunds_made(action["intent_key"]) == 1


# --- provider says no / slow down --------------------------------------------

def test_rate_limited_then_retried_with_same_key(world):
    action = world.refund_action(2500)
    world.faults["rate_limit"] = 1
    ex = world.executor()
    first = ex.run(action["id"])
    assert first.status == "retry_later"
    assert world.action(action["id"])["state"] == "ready"
    second = ex.run(action["id"])
    assert second.status == "succeeded"
    assert {c.intent_key for c in world.refunds.calls} == {action["intent_key"]}
    assert world.refunds_made(action["intent_key"]) == 1


def test_retry_budget_exhausted_goes_to_human(world):
    action = world.refund_action(2500)
    world.faults["rate_limit"] = 99
    ex = world.executor(max_attempts=3)
    outcomes = [ex.run(action["id"]).status for _ in range(4)]
    assert outcomes == ["retry_later", "retry_later", "retry_later", "awaiting_human"]
    assert world.refunds_made() == 0


def test_provider_rejection_is_final(world):
    action = world.refund_action(2500)
    world.faults["reject"] = 1
    out = world.executor().run(action["id"])
    assert out.status == "failed"
    assert world.refunds_made() == 0


# --- money ceilings ------------------------------------------------------------

def test_amount_above_order_total_is_rejected_by_executor(world):
    action = world.refund_action(99_999_99)  # far above ORD-1001's total
    out = world.executor().run(action["id"])
    assert out.status == "rejected"
    assert world.refunds_made() == 0
    assert sum(1 for c in world.refunds.calls if c.op == "execute") == 0


def test_two_cases_for_one_order_cannot_refund_more_than_paid(world):
    from twiceshy.sandbox import SEED_ORDERS
    total = next(o["total_minor"] for o in SEED_ORDERS if o["id"] == "ORD-1001")
    a = world.refund_action(total)  # case A: full refund
    b = world.refund_action(total)  # case B: same order, another full refund
    assert a["intent_key"] != b["intent_key"]  # different cases, so the unique key alone can't stop this
    assert world.executor().run(a["id"]).status == "succeeded"
    assert world.executor().run(b["id"]).status == "rejected"
    assert world.refunds_made() == 1


def test_awaiting_approval_is_never_executed(world):
    from twiceshy import actions
    from twiceshy.db import connect
    case = world.new_case()
    with connect(world.db_url) as conn:
        action, _ = actions.propose_refund(conn, case, 2500, actor="test")
        actions.require_approval(conn, action["id"], actor="policy", reason="test")
    assert world.executor().run(action["id"]).status == "awaiting_approval"
    assert world.refunds_made() == 0
    with connect(world.db_url) as conn:
        actions.approve(conn, action["id"], by="human:tester")
    assert world.executor().run(action["id"]).status == "succeeded"
    assert world.refunds_made() == 1


# --- message tool (no idempotency on the provider side) -----------------------------

def test_outbox_has_no_idempotency_by_design(world):
    from twiceshy.providers.base import ActionRequest
    from twiceshy.providers.outbox import OutboxProvider
    p = OutboxProvider(world.db_url)
    req = ActionRequest(action_id="x", sandbox_id=world.sandbox_id, type="message",
                        intent_key="same-key", amount_minor=None, currency=None,
                        payload={"to": "a@example.com", "subject": "s", "body": "b"})
    p.execute(req, timeout=5)
    p.execute(req, timeout=5)
    assert world.messages_sent("same-key") == 2


def test_lost_message_reply_is_reconciled_without_duplicate(world):
    action = world.message_action()
    world.faults["lose_reply"] = 1
    out = world.executor().run(action["id"])
    assert out.status == "succeeded"
    assert world.messages_sent(action["intent_key"]) == 1
