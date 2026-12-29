"""The resolve panel: a person settles an action that waits for them (awaiting_human).

Two buttons on the case page. "Check provider again" asks the provider once more by the intent key; if it
holds the change, the action is marked succeeded and the case goes on. "Close as failed" closes the action
without calling the provider. Only a person's resolution may move an action out of awaiting_human (a
database guard) or a case out of needs_human (states.PERSON_CASE_TRANSITIONS), and a visitor can only act
on their own sandbox."""
import psycopg
import pytest
from fastapi.testclient import TestClient

from helpers import happy_script, intake, investigate
from twiceshy import actions, pipeline, states
from twiceshy.db import connect
from twiceshy.llm import ScriptedLLM
from twiceshy.providers.base import ActionRequest
from twiceshy.providers.sim import SimRefundProvider

BY = "person (test)"


def _providers(world):
    return {"refund": world.refunds, "message": world.messages}


def _waiting_refund(flow, world, faults):
    """A refund case whose refund ends in awaiting_human because of `faults`."""
    case = flow.case()
    assert flow.run(case, ScriptedLLM(happy_script("ORD-1006", 3200))) == "executing"
    world.faults.update(faults)
    flow.drain()
    refund = flow.actions(case)[0]
    assert refund["state"] == "awaiting_human"
    assert flow.status(case) == "needs_human"
    return case, refund


def _ops(provider):
    return [c.op for c in provider.calls]


# ------------------------------------------------------------------------------ check provider again

def test_check_again_finds_the_refund_and_finishes_the_case(flow, world):
    case, refund = _waiting_refund(flow, world, {"lose_reply": 1, "lookup_down": True})
    assert world.refunds_made() == 1                       # it happened; nobody could tell
    world.faults["lookup_down"] = False                    # the provider answers again
    assert pipeline.check_again(world.db_url, refund["id"], _providers(world), by=BY, timeout=5) == "found"
    got = world.action(refund["id"])
    assert got["state"] == "succeeded" and got["provider_ref"].startswith("sim_re_")
    assert flow.status(case) == "executing"                # the customer reply is on its way
    flow.drain()
    assert flow.status(case) == "resolved"
    assert world.refunds_made() == 1                       # still one refund
    message = [a for a in flow.actions(case) if a["type"] == "message"]
    assert len(message) == 1 and world.messages_sent(message[0]["intent_key"]) == 1
    moved = [e for e in flow.events(case, kind="state") if e["action_id"] == refund["id"]][-1]
    assert (moved["from_state"], moved["to_state"], moved["actor"]) == ("awaiting_human", "succeeded", BY)
    assert moved["detail"]["resolved"] == "found_at_provider"


def test_check_again_does_not_accept_a_refund_of_another_amount(flow, world):
    case, refund = _waiting_refund(flow, world, {"lose_reply": 1, "lookup_down": True})
    world.faults["lookup_down"] = False
    with connect(world.db_url) as conn:
        conn.execute("update sim.refunds set amount_minor = 100 where sandbox_id = %s", (world.sandbox_id,))
    assert pipeline.check_again(world.db_url, refund["id"], _providers(world), by=BY, timeout=5) == "cannot_tell"
    assert world.action(refund["id"])["state"] == "awaiting_human"
    assert "does not match" in flow.events(case, kind="resolve")[-1]["detail"]["reason"]


def test_check_again_when_the_provider_has_nothing_leaves_it_with_the_person(flow, world):
    case, refund = _waiting_refund(flow, world, {"timeout_before_send": 1, "lookup_down": True})
    assert world.refunds_made() == 0
    world.faults["lookup_down"] = False
    before = _ops(world.refunds)
    assert pipeline.check_again(world.db_url, refund["id"], _providers(world), by=BY, timeout=5) == "absent"
    assert _ops(world.refunds)[len(before):] == ["lookup"]  # asked once; nothing was sent again
    assert world.action(refund["id"])["state"] == "awaiting_human"
    assert flow.status(case) == "needs_human"
    checks = flow.events(case, kind="resolve")
    assert checks[-1]["detail"]["result"] == "absent" and checks[-1]["actor"] == BY


def test_check_again_while_the_provider_still_cannot_tell(flow, world):
    case, refund = _waiting_refund(flow, world, {"lose_reply": 1, "lookup_down": True})
    assert pipeline.check_again(world.db_url, refund["id"], _providers(world), by=BY, timeout=5) == "cannot_tell"
    assert world.action(refund["id"])["state"] == "awaiting_human"
    assert flow.status(case) == "needs_human"
    last = flow.events(case, kind="resolve")[-1]["detail"]
    assert last["result"] == "cannot_tell" and "ProviderUnavailable" in last["error"]


def test_a_message_found_on_check_again_resolves_the_case(flow, world):
    case = flow.case("Where is my parcel? Order ORD-1003.")
    script = {"intake": [intake("ORD-1003", None)],
              "investigator": investigate("ORD-1003", 0, action="message_only")}
    assert flow.run(case, ScriptedLLM(script)) == "executing"
    world.faults.update({"lose_reply": 1, "lookup_down": True})
    flow.drain()
    (message,) = flow.actions(case)
    assert message["state"] == "awaiting_human" and flow.status(case) == "needs_human"
    world.faults["lookup_down"] = False
    assert pipeline.check_again(world.db_url, message["id"], _providers(world), by=BY, timeout=5) == "found"
    assert world.action(message["id"])["state"] == "succeeded"
    assert flow.status(case) == "resolved"
    assert world.messages_sent(message["intent_key"]) == 1


# ------------------------------------------------------------------------------ close as failed

def test_close_as_failed_never_calls_the_provider_and_closes_the_case(flow, world):
    case, refund = _waiting_refund(flow, world, {"timeout_before_send": 1, "lookup_down": True})
    before = list(world.refunds.calls)
    assert pipeline.close_as_failed(world.db_url, refund["id"], by=BY) is True
    assert world.refunds.calls == before
    assert world.action(refund["id"])["state"] == "failed"
    assert flow.status(case) == "failed"
    assert world.refunds_made() == 0
    flow.drain()                                           # nothing is left to run
    assert flow.status(case) == "failed" and world.refunds_made() == 0


def test_second_press_and_check_after_close_change_nothing(flow, world):
    case, refund = _waiting_refund(flow, world, {"timeout_before_send": 1, "lookup_down": True})
    world.faults["lookup_down"] = False
    assert pipeline.close_as_failed(world.db_url, refund["id"], by=BY) is True
    assert pipeline.close_as_failed(world.db_url, refund["id"], by=BY) is False
    before = list(world.refunds.calls)
    assert pipeline.check_again(world.db_url, refund["id"], _providers(world), by=BY, timeout=5) == "moved_on"
    assert world.refunds.calls == before                   # not even a lookup
    assert world.action(refund["id"])["state"] == "failed" and flow.status(case) == "failed"


# ------------------------------------------------------------------------------ only a person, only narrow steps

def test_only_a_persons_resolution_can_move_an_action_that_waits_for_one(flow, world):
    _, refund = _waiting_refund(flow, world, {"lose_reply": 1, "lookup_down": True})
    for to in ("failed", "succeeded", "ready"):            # a worker, sweeper or janitor: no flag set
        with pytest.raises(psycopg.errors.RaiseException, match="waits for a person"):
            with connect(world.db_url) as conn:
                conn.execute("update actions set state = %s where id = %s", (to, refund["id"]))
    with pytest.raises(psycopg.errors.RaiseException, match="provider's reference"):
        with connect(world.db_url) as conn, conn.transaction():
            conn.execute("select set_config('twiceshy.resolved_by', 'someone', true)")
            conn.execute("update actions set state = 'succeeded' where id = %s", (refund["id"],))
    with pytest.raises(psycopg.errors.RaiseException, match="illegal action transition"):
        with connect(world.db_url) as conn, conn.transaction():
            conn.execute("select set_config('twiceshy.resolved_by', 'someone', true)")
            conn.execute("update actions set state = 'ready' where id = %s", (refund["id"],))
    with pytest.raises(states.IllegalTransition):           # never sent again automatically
        states.check("awaiting_human", "ready")
    assert world.action(refund["id"])["state"] == "awaiting_human"


def test_a_case_with_a_person_leaves_needs_human_only_through_their_resolution(flow, world):
    assert states.CASE_TRANSITIONS["needs_human"] == set()
    case = flow.case()
    with connect(world.db_url) as conn, conn.transaction():
        assert pipeline._set_status(conn, case, "needs_human", "test")
        for status in ("executing", "resolved", "failed"):
            assert not pipeline._set_status(conn, case, status, "pipeline")
        assert pipeline._set_status(conn, case, "failed", BY, {"reason": "closed"}, person=True)
    assert flow.status(case) == "failed"


def test_person_case_steps_name_only_real_statuses(db_url):
    with connect(db_url) as conn:
        check = conn.execute("""select pg_get_constraintdef(oid) as d from pg_constraint
                                where conrelid = 'cases'::regclass and conname like '%status%'""").fetchone()["d"]
    for status, targets in states.PERSON_CASE_TRANSITIONS.items():
        for s in {status, *targets}:
            assert f"'{s}'" in check, s


# ------------------------------------------------------------------------------ the case page

@pytest.fixture
def web(db_url):
    from twiceshy.web import app as webapp
    with connect(db_url) as conn:
        conn.execute("delete from rate_limits")
    return webapp


def _visitor(web):
    c = TestClient(web.app, base_url="https://testserver", follow_redirects=False)
    r = c.get("/")
    assert r.status_code == 200
    return c, r.text.split('name="csrf" value="')[1].split('"')[0]


def _waiting_on_screen(web, c, csrf):
    """A visitor's case whose RM 32 refund waits for a person, as the executor would leave it."""
    case_id = c.post("/cases", data={"sample_id": "broken-mug", "csrf": csrf}).headers["location"].rsplit("/", 1)[1]
    with connect(web.DB) as conn:
        conn.execute("update jobs set status = 'done' where case_id = %s", (case_id,))  # no worker runs it
        case = conn.execute("update cases set order_id = 'ORD-1006' where id = %s returning *", (case_id,)).fetchone()
        refund, _ = actions.propose_refund(conn, case, 3200, actor="test")
        actions.mark_ready(conn, refund["id"], actor="test")
        with conn.transaction():
            actions.transition(conn, refund["id"], "awaiting_human", actor="test", from_states=("ready",),
                               fields={"last_error": "provider could not say whether it happened"})
            assert pipeline._set_status(conn, case, "needs_human", "test")
    return case_id, refund


def _state(web, action_id):
    with connect(web.DB) as conn:
        return conn.execute("select state from actions where id = %s", (action_id,)).fetchone()["state"]


def test_case_page_offers_the_two_resolve_buttons(web):
    c, csrf = _visitor(web)
    case_id, refund = _waiting_on_screen(web, c, csrf)
    page = c.get(f"/cases/{case_id}").text
    assert f'action="/actions/{refund["id"]}/check-again"' in page and "Check provider again" in page
    assert f'action="/actions/{refund["id"]}/close"' in page and "Close as failed" in page


def test_check_again_from_the_page_uses_the_real_provider(web):
    c, csrf = _visitor(web)
    case_id, refund = _waiting_on_screen(web, c, csrf)
    SimRefundProvider(web.DB).execute(ActionRequest.from_action(refund), 5)   # the refund did happen
    r = c.post(f"/actions/{refund['id']}/check-again", data={"csrf": csrf})
    assert r.status_code == 303 and r.headers["location"] == f"/cases/{case_id}"
    assert _state(web, refund["id"]) == "succeeded"
    with connect(web.DB) as conn:
        status = conn.execute("select status from cases where id = %s", (case_id,)).fetchone()["status"]
        queued = conn.execute("""select count(*) n from jobs j join actions a on a.id = j.action_id
                                 where a.case_id = %s and a.type = 'message' and j.status = 'queued'""",
                              (case_id,)).fetchone()["n"]
    assert status == "executing" and queued == 1


def test_close_from_the_page_needs_the_csrf_token(web):
    c, csrf = _visitor(web)
    case_id, refund = _waiting_on_screen(web, c, csrf)
    assert c.post(f"/actions/{refund['id']}/close", data={}).status_code == 403
    assert c.post(f"/actions/{refund['id']}/check-again", data={"csrf": "wrong"}).status_code == 403
    assert _state(web, refund["id"]) == "awaiting_human"
    assert c.post(f"/actions/{refund['id']}/close", data={"csrf": csrf}).status_code == 303
    assert _state(web, refund["id"]) == "failed"
    assert "Close as failed" not in c.get(f"/cases/{case_id}").text


def test_visitors_cannot_resolve_each_others_actions(web):
    a, csrf_a = _visitor(web)
    b, csrf_b = _visitor(web)
    case_id, refund = _waiting_on_screen(web, a, csrf_a)
    SimRefundProvider(web.DB).execute(ActionRequest.from_action(refund), 5)
    assert b.post(f"/actions/{refund['id']}/check-again", data={"csrf": csrf_b}).status_code == 404
    assert b.post(f"/actions/{refund['id']}/close", data={"csrf": csrf_b}).status_code == 404
    assert b.get(f"/cases/{case_id}").status_code == 404
    assert _state(web, refund["id"]) == "awaiting_human"


def test_resolve_buttons_are_rate_limited(web, monkeypatch):
    from twiceshy.web import visitor
    monkeypatch.setitem(visitor.LIMITS, "resolve_sandbox", (2, 60))
    c, csrf = _visitor(web)
    _, refund = _waiting_on_screen(web, c, csrf)
    codes = [c.post(f"/actions/{refund['id']}/close", data={"csrf": csrf}).status_code for _ in range(3)]
    assert codes == [303, 303, 429]
