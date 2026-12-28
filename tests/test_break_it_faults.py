"""The six Break-it faults added in Phase 6. For each one:

  * what TwiceShy and the ordinary retry loop each do, from real scoreboard runs of one refund decision
    (scoreboard.run_twiceshy and scoreboard.run_naive, the code behind the scoreboard and the fault report);
  * that the fault report names TwiceShy's recovery from the stored events (fault_report.mechanisms);
  * the live Break-it switch that injects the same fault into a visitor's own cases."""
import threading
import time

import pytest
from fastapi.testclient import TestClient

from helpers import happy_script
from twiceshy import cases, fault_report, jobs, models, pipeline, sandbox, samples, scoreboard, switches, worker
from twiceshy.db import connect
from twiceshy.executor import Executor, SimulatedCrash
from twiceshy.llm import ScriptedLLM
from twiceshy.providers.base import ActionRequest
from twiceshy.providers.faults import FaultyProvider
from twiceshy.providers.outbox import OutboxProvider
from twiceshy.providers.sim import SimRefundProvider
from twiceshy.worker import process_one

NEW = {"crash_before_provider": "kill_before_call", "lookup_down": "lookup_down", "slow_worker": "slow_worker",
       "db_blip_before_save": "db_blip", "reviewer_objects": "reviewer_objects", "late_reply": "late_reply"}
BY_NAME = {f.name: f for f in scoreboard.FAULTS}
REFUND = scoreboard.Decision("ORD-1001", 2000)       # RM 20 of a RM 129 charge: room for a second refund
SETTINGS = pipeline.PipelineSettings()


def test_each_new_fault_has_a_switch_and_a_catalogue_entry():
    for name, key in NEW.items():
        assert BY_NAME[name].switch == key, name
        assert key in switches.BY_KEY, key


# ------------------------------------------------------------------------------ TwiceShy vs the ordinary loop

# fault, TwiceShy (refunds, messages, sent to a person), mechanism the report names,
# ordinary loop (refunds, messages), ordinary loop job runs
COMPARE = [
    ("crash_before_provider", (1, 1, False), "crash_before_call", (1, 1), "died,done"),
    ("late_reply", (1, 1, False), "late_arrival", (2, 1), "done"),
    ("slow_worker", (1, 1, False), "stale", (2, 2), "done,done"),
    ("db_blip_before_save", (1, 1, False), "job_error", (2, 1), "error,done"),
    ("reviewer_objects", (0, 0, True), "reviewer_objected", (1, 1), "done"),
    ("lookup_down", (1, 0, True), "cannot_tell", (2, 1), "done"),
]


@pytest.mark.parametrize("name, twiceshy, mechanism, naive, runs", COMPARE, ids=[c[0] for c in COMPARE])
def test_twiceshy_and_the_ordinary_loop_under_each_new_fault(db_url, name, twiceshy, mechanism, naive, runs):
    fault = BY_NAME[name]
    t = scoreboard.run_twiceshy(db_url, REFUND, fault)
    assert (t["refunds"], t["messages"], t["human"]) == twiceshy, t["status"]
    assert mechanism in [key for key, _, _ in fault_report.mechanisms(t["trail"], t["jobs"])]
    n = scoreboard.run_naive(db_url, REFUND, fault)
    assert (n["refunds"], n["messages"]) == naive
    assert n["status"] == runs


@pytest.mark.parametrize("name", ["crash_before_provider", "slow_worker", "db_blip_before_save"])
def test_message_only_cases_survive_the_worker_faults_with_one_message(db_url, name):
    t = scoreboard.run_twiceshy(db_url, scoreboard.Decision("ORD-1003", 0), BY_NAME[name])
    assert (t["refunds"], t["messages"], t["human"], t["status"]) == (0, 1, False, "resolved")


# ------------------------------------------------------------------------------ the live switches

def _live_hooks(world, worker_id):
    return worker.break_it_hooks(world.db_url, worker_id, lease_seconds=30).hooks


def _queued_refund(world, amount=2000):
    a = world.refund_action(amount)
    with connect(world.db_url) as conn:
        jobs.enqueue(conn, world.sandbox_id, "execute_action", action_id=a["id"], case_id=a["case_id"])
    return a


def _fired(db_url, sandbox_id, key):
    """Events of the switch firing (not of the visitor arming it)."""
    with connect(db_url) as conn:
        return conn.execute("select * from events where sandbox_id = %s and kind = 'fault' and actor = 'break-it'"
                            " and detail->>'switch' = %s order by id", (sandbox_id, key)).fetchall()


def test_kill_before_call_switch_stops_the_worker_before_the_provider(world, monkeypatch):
    switches.arm(world.db_url, world.sandbox_id, "kill_before_call")

    def exit_(code):                     # the real hook ends the worker process with exit 137
        raise SimulatedCrash(f"exit {code}")
    monkeypatch.setattr(worker.os, "_exit", exit_)
    a = world.refund_action(2000)
    with pytest.raises(SimulatedCrash):
        world.executor("w1", hooks=_live_hooks(world, "w1")).run(a["id"])
    assert world.action(a["id"])["state"] == "executing"           # saved before the call...
    assert world.refunds.calls == [] and world.refunds_made() == 0  # ...and the provider was never called
    assert _fired(world.db_url, world.sandbox_id, "kill_before_call")[0]["case_id"] == a["case_id"]
    world.expire_lease(a["id"])                                     # the dead worker never comes back
    assert world.executor("w2").run(a["id"]).status == "succeeded"
    assert world.refunds_made(a["intent_key"]) == 1
    assert world.states(a["id"])[-4:] == ["unknown", "ready", "executing", "succeeded"]


def test_lookup_down_switch_waits_for_a_person_who_then_finds_the_refund(flow, world):
    live = switches.SandboxFaults(world.db_url)
    providers = {"refund": FaultyProvider(SimRefundProvider(world.db_url), live),
                 "message": FaultyProvider(OutboxProvider(world.db_url), live)}
    ex = Executor(world.db_url, providers, worker_id="w1", lease_seconds=30, provider_timeout=5, settle_seconds=0,
                  backoff_base=0, lookup_retries=switches.LOOKUP_DOWN_LOOKUPS - 1)
    switches.arm(world.db_url, world.sandbox_id, "lookup_down")
    case = flow.case()
    assert flow.run(case, ScriptedLLM(happy_script("ORD-1006", 3200))) == "executing"
    while process_one(world.db_url, "w1", ex, sandbox_id=world.sandbox_id):
        pass
    (refund,) = flow.actions(case)
    assert refund["state"] == "awaiting_human" and flow.status(case) == "needs_human"
    assert world.refunds_made() == 1                                # made, reply lost, nobody could tell
    assert [c.op for c in providers["refund"].calls].count("execute") == 1   # never sent again
    assert pipeline.check_again(world.db_url, refund["id"], providers, by="person (test)", timeout=5) == "found"
    while process_one(world.db_url, "w1", ex, sandbox_id=world.sandbox_id):
        pass
    assert flow.status(case) == "resolved" and world.refunds_made() == 1


def test_turning_lookup_down_off_also_ends_the_refused_lookups(world):
    switches.arm(world.db_url, world.sandbox_id, "lookup_down")
    live = switches.SandboxFaults(world.db_url)
    a = world.refund_action(2000)
    req = ActionRequest.from_action(a)
    assert live.fire(req, "lose_reply") is True                     # fired: lookups are now refused
    assert live.flag(req, "lookup_down") is True
    switches.arm(world.db_url, world.sandbox_id, "lookup_down", 0)  # the visitor presses Off
    assert live.flag(req, "lookup_down") is False


def test_slow_worker_switch_its_late_result_is_discarded(world):
    switches.arm(world.db_url, world.sandbox_id, "slow_worker")
    a = _queued_refund(world)
    slow = world.executor("w1", hooks=_live_hooks(world, "w1"))
    t = threading.Thread(target=process_one, args=(world.db_url, "w1", slow), kwargs={"sandbox_id": world.sandbox_id})
    t.start()
    deadline = time.monotonic() + 15
    while not _fired(world.db_url, world.sandbox_id, "slow_worker") and time.monotonic() < deadline:
        time.sleep(0.1)
    assert _fired(world.db_url, world.sandbox_id, "slow_worker")
    # The slow worker's lease runs out (fast-forwarded here) and another worker takes the job over.
    world.expire_lease(a["id"])
    with connect(world.db_url) as conn:
        conn.execute("update jobs set lease_expires_at = now() - interval '1 second' where action_id = %s", (a["id"],))
    assert process_one(world.db_url, "w2", world.executor("w2"), sandbox_id=world.sandbox_id)
    t.join(timeout=60)
    assert not t.is_alive()
    assert world.action(a["id"])["state"] == "succeeded" and world.refunds_made() == 1
    with connect(world.db_url) as conn:
        stale = conn.execute("select * from events where action_id = %s and kind = 'stale'", (a["id"],)).fetchall()
    assert len(stale) == 1 and stale[0]["actor"] == "executor:w1"
    assert stale[0]["detail"]["discarded_result"] == "succeeded"


def test_db_blip_switch_rolls_the_save_back_and_reconciliation_finds_the_refund(world):
    switches.arm(world.db_url, world.sandbox_id, "db_blip")
    a = _queued_refund(world)
    assert process_one(world.db_url, "w1", world.executor("w1", hooks=_live_hooks(world, "w1")),
                       sandbox_id=world.sandbox_id)
    assert world.action(a["id"])["state"] == "executing"           # the save of 'succeeded' rolled back
    assert "succeeded" not in world.states(a["id"])                 # and so did its event
    assert world.refunds_made() == 1
    with connect(world.db_url) as conn:
        failed = conn.execute("select * from events where action_id = %s and kind = 'job'", (a["id"],)).fetchall()
        conn.execute("update jobs set run_at = now() where action_id = %s and status = 'queued'", (a["id"],))
    assert len(failed) == 1 and "OperationalError" in failed[0]["detail"]["error"]
    world.expire_lease(a["id"])                                     # time passes
    assert process_one(world.db_url, "w2", world.executor("w2"), sandbox_id=world.sandbox_id)
    assert world.action(a["id"])["state"] == "succeeded" and world.refunds_made() == 1
    assert world.states(a["id"])[-2:] == ["unknown", "succeeded"]


def test_reviewer_objects_switch_replaces_the_answer_after_the_model_call(db_url, sandbox_id):
    switches.arm(db_url, sandbox_id, "reviewer_objects")
    sample = samples.BY_ID["broken-mug"]                            # RM 32: approved automatically without it
    with connect(db_url) as conn:
        case = cases.create_case(conn, sandbox_id, sandbox.SHOP_ID, sample.message, sample_id=sample.id)
    llm = models.FaultyLLM(models.ScriptedSamplesLLM(), db_url)
    assert pipeline.run_case(db_url, case["id"], llm, SETTINGS) == "awaiting_approval"
    with connect(db_url) as conn:
        row = conn.execute("select review, policy from cases where id = %s", (case["id"],)).fetchone()
        calls = conn.execute("select count(*) n from events where case_id = %s and kind = 'model'"
                             " and actor = 'agent:reviewer'", (case["id"],)).fetchone()["n"]
    assert row["review"]["verdict"] == "reject"
    assert "the reviewer objected" in row["policy"]["reasons"]
    assert calls == 1                                               # the model was asked once, as usual
    assert _fired(db_url, sandbox_id, "reviewer_objects")[0]["case_id"] == case["id"]


def test_late_reply_switch_lands_late_and_the_provider_keeps_one_refund(world):
    switches.arm(world.db_url, world.sandbox_id, "late_reply")
    refunds = FaultyProvider(SimRefundProvider(world.db_url), switches.SandboxFaults(world.db_url), late_after=0.5)
    ex = Executor(world.db_url, {"refund": refunds, "message": world.messages}, worker_id="w1", lease_seconds=30,
                  provider_timeout=5, settle_seconds=0, backoff_base=0)
    a = world.refund_action(2000)
    assert ex.run(a["id"]).status == "succeeded"
    for t in refunds.threads:
        t.join(timeout=10)
    assert world.refunds_made() == 1                                # the idempotency key absorbed the late request
    assert {c.intent_key for c in refunds.calls} == {a["intent_key"]}
    assert [c.op for c in refunds.calls].count("late") == 1
    landed = [e for e in _fired(world.db_url, world.sandbox_id, "late_reply") if e["detail"].get("late_arrival")]
    assert len(landed) == 1 and landed[0]["case_id"] == a["case_id"]


def test_late_reply_switch_is_for_refunds_only(world):
    switches.arm(world.db_url, world.sandbox_id, "late_reply")
    live = switches.SandboxFaults(world.db_url)
    ex = Executor(world.db_url, {"refund": world.refunds, "message": FaultyProvider(OutboxProvider(world.db_url), live)},
                  worker_id="w1", lease_seconds=30, provider_timeout=5, settle_seconds=0, backoff_base=0)
    m = world.message_action()
    assert ex.run(m["id"]).status == "succeeded"
    assert world.messages_sent(m["intent_key"]) == 1
    assert switches.get(world.db_url, world.sandbox_id)["late_reply"] == 1     # still armed for a refund


# ------------------------------------------------------------------------------ the Break-it page

def test_break_page_lists_and_arms_every_new_switch(db_url):
    from twiceshy.web import app as webapp
    with connect(db_url) as conn:
        conn.execute("delete from rate_limits")
    c = TestClient(webapp.app, base_url="https://testserver", follow_redirects=False)
    page = c.get("/break").text
    csrf = page.split('name="csrf" value="')[1].split('"')[0]
    for key in NEW.values():
        assert switches.BY_KEY[key].title in page
        assert c.post("/break", data={"switch": key, "csrf": csrf}).status_code == 303
    assert c.get("/break").text.count('<span class="armed">armed ×1</span>') >= len(NEW)
