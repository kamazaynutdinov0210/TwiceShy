"""Jobs the queue gives up on, and the audit that counts provider records after success."""
import threading
import time

import pytest

from helpers import drain_until_idle, happy_script
from twiceshy import actions, audit, jobs, pipeline
from twiceshy.db import connect
from twiceshy.executor import Executor
from twiceshy.llm import ScriptedLLM
from twiceshy.providers.base import ProviderUnknown
from twiceshy.providers.faults import FaultyProvider
from twiceshy.providers.outbox import OutboxProvider
from twiceshy.providers.sim import SimRefundProvider
from twiceshy.worker import process_one


def _die_while_holding(db_url, sandbox_id, times):
    """Claim the sandbox's job `times` times and 'die' each time: its lease simply runs out."""
    job = None
    for _ in range(times):
        job = jobs.claim(db_url, "doomed-worker", lease_seconds=30, sandbox_id=sandbox_id)
        assert job is not None
        with connect(db_url) as conn:
            conn.execute("update jobs set lease_expires_at = now() - interval '1 second' where id = %s",
                         (job["id"],))
    return job


def _case_status(db_url, case_id):
    with connect(db_url) as conn:
        return conn.execute("select status from cases where id = %s", (case_id,)).fetchone()["status"]


@pytest.mark.parametrize("action_state", ["ready", "executing"])
def test_job_that_keeps_killing_its_worker_is_buried_and_handed_to_a_human(world, action_state):
    action = world.refund_action(3200, order_id="ORD-1006")
    if action_state == "executing":  # the worker died mid-call: its action lease has run out too
        with connect(world.db_url) as conn, conn.transaction():
            actions.transition(conn, action["id"], "executing", actor="test", from_states=("ready",),
                               fields={"lease_owner": "doomed-worker"}, lease_seconds=30)
        world.expire_lease(action["id"])
    with connect(world.db_url) as conn:
        jobs.enqueue(conn, world.sandbox_id, "execute_action", action_id=action["id"], case_id=action["case_id"])
    job = _die_while_holding(world.db_url, world.sandbox_id, 5)        # max_attempts is 5
    assert jobs.claim(world.db_url, "next-worker", lease_seconds=30, sandbox_id=world.sandbox_id) is None
    with connect(world.db_url) as conn:
        dead = jobs.bury_poison(conn, sandbox_id=world.sandbox_id)
    assert [d["id"] for d in dead] == [job["id"]]
    for d in dead:
        pipeline.handle_dead_job(world.db_url, d)
    assert world.action(action["id"])["state"] == "awaiting_human"   # nobody retries it blindly
    with connect(world.db_url) as conn:
        assert jobs.sweep(conn, sandbox_id=world.sandbox_id) == 0      # and it is not delivered again
    assert _case_status(world.db_url, action["case_id"]) == "needs_human"
    assert world.refunds_made() == 0


def test_dead_run_case_job_hands_the_case_to_a_human(flow, world):
    case = flow.case()
    with connect(world.db_url) as conn:
        jobs.enqueue(conn, world.sandbox_id, "run_case", case_id=case["id"])
    _die_while_holding(world.db_url, world.sandbox_id, 5)
    with connect(world.db_url) as conn:
        dead = jobs.bury_poison(conn, sandbox_id=world.sandbox_id)
    assert len(dead) == 1
    pipeline.handle_dead_job(world.db_url, dead[0])
    assert flow.status(case) == "needs_human"


def test_job_that_fails_until_dead_is_handed_to_a_human(world, monkeypatch):
    action = world.refund_action(3200, order_id="ORD-1006")
    with connect(world.db_url) as conn:
        job = jobs.enqueue(conn, world.sandbox_id, "execute_action", action_id=action["id"],
                           case_id=action["case_id"])
        conn.execute("update jobs set max_attempts = 1 where id = %s", (job["id"],))
    ex = world.executor()

    def broken(action_id):
        raise RuntimeError("a bug outside the executor's own error handling")
    monkeypatch.setattr(ex, "run", broken)
    assert process_one(world.db_url, "w1", ex, sandbox_id=world.sandbox_id)
    with connect(world.db_url) as conn:
        assert conn.execute("select status from jobs where id = %s", (job["id"],)).fetchone()["status"] == "dead"
    assert world.action(action["id"])["state"] == "awaiting_human"
    assert _case_status(world.db_url, action["case_id"]) == "needs_human"


# --- the duplicate audit -------------------------------------------------------------------

class InFlight:
    """First execute: the caller times out, but the request is still travelling and lands `delay`
    seconds later, after the executor's settle wait and search. For a refund the provider's
    idempotency key absorbs the late request; the outbox has none, so a message goes out twice."""

    def __init__(self, inner, delay):
        self.inner, self.name, self.delay, self.first, self.threads = inner, inner.name, delay, True, []

    def execute(self, req, timeout):
        if self.first:
            self.first = False

            def land():
                time.sleep(self.delay)
                self.inner.execute(req, timeout)
            t = threading.Thread(target=land)
            t.start()
            self.threads.append(t)
            raise ProviderUnknown("client timed out; the request is still in flight")
        return self.inner.execute(req, timeout)

    def lookup(self, req, timeout):
        return self.inner.lookup(req, timeout)

    def records(self, req, timeout):
        return self.inner.records(req, timeout)


def _outbox_count(db_url, sandbox_id):
    with connect(db_url) as conn:
        return conn.execute("select count(*) as n from outbox.messages where sandbox_id = %s",
                            (sandbox_id,)).fetchone()["n"]


def test_a_message_that_lands_after_the_settle_wait_is_caught_by_the_audit(flow, world):
    case = flow.case()
    llm = ScriptedLLM(happy_script("ORD-1006", 3200, message="Your refund of RM 32.00 has been made."))
    assert flow.run(case, llm) == "executing"
    refunds = InFlight(SimRefundProvider(world.db_url), delay=2.5)
    messages = InFlight(OutboxProvider(world.db_url), delay=2.5)
    ex = Executor(world.db_url, {"refund": refunds, "message": messages}, worker_id="w-late",
                  lease_seconds=12, provider_timeout=5, settle_seconds=1, lookup_retries=0, backoff_base=0)
    drain_until_idle(world.db_url, world.sandbox_id, ex)
    for t in refunds.threads + messages.threads:
        t.join()
    assert world.refunds_made() == 1                          # the idempotency key absorbed the late request
    assert _outbox_count(world.db_url, world.sandbox_id) == 2  # the outbox has no such key
    assert flow.status(case) == "resolved"                    # nothing has noticed yet

    audited = audit.audit_due(world.db_url, ex.providers, timeout=5, min_age_seconds=0,
                              sandbox_id=world.sandbox_id)
    assert {a["type"]: a["provider_records"] for a in audited} == {"refund": 1, "message": 2}
    assert flow.status(case) == "needs_human"
    assert "2 records" in flow.events(case, kind="case")[-1]["detail"]["reason"]
    dup = [e["detail"] for e in flow.events(case, kind="audit") if e["detail"]["duplicate"]]
    assert len(dup) == 1 and dup[0]["provider_records"] == 2
    # each action is audited once
    assert audit.audit_due(world.db_url, ex.providers, timeout=5, min_age_seconds=0,
                           sandbox_id=world.sandbox_id) == []


def test_audit_of_a_normal_case_finds_one_record_per_action(flow, world):
    case = flow.case()
    flow.run(case, ScriptedLLM(happy_script("ORD-1006", 3200)))
    flow.drain()
    assert flow.status(case) == "resolved"
    ex = world.executor()
    assert audit.audit_due(world.db_url, ex.providers, timeout=5, min_age_seconds=3600,
                           sandbox_id=world.sandbox_id) == []   # too recent: not audited yet
    audited = audit.audit_due(world.db_url, ex.providers, timeout=5, min_age_seconds=0,
                              sandbox_id=world.sandbox_id)
    assert sorted(a["provider_records"] for a in audited) == [1, 1]
    assert flow.status(case) == "resolved"
    assert not any(e["detail"]["duplicate"] for e in flow.events(case, kind="audit"))


def test_audit_waits_while_the_provider_cannot_be_searched(flow, world):
    case = flow.case()
    flow.run(case, ScriptedLLM(happy_script("ORD-1006", 3200)))
    flow.drain()
    down = {t: FaultyProvider(p, {"lookup_down": True}) for t, p in world.executor().providers.items()}
    assert audit.audit_due(world.db_url, down, timeout=5, min_age_seconds=0, sandbox_id=world.sandbox_id) == []
    with connect(world.db_url) as conn:
        left = conn.execute("select count(*) as n from actions where case_id = %s and audited_at is null",
                            (case["id"],)).fetchone()["n"]
    assert left == 2                              # released, so a later sweep audits them
    audited = audit.audit_due(world.db_url, world.executor().providers, timeout=5, min_age_seconds=0,
                              sandbox_id=world.sandbox_id)
    assert len(audited) == 2
