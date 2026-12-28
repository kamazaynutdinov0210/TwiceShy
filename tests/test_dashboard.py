"""The visitor dashboard: case outcomes, actions, Break-it faults fired, and model calls with tokens and cost,
all from the visitor's own sandbox. Another visitor's data never shows, not even in a count."""
import re

import pytest
from fastapi.testclient import TestClient

from twiceshy import events, models, pipeline, switches
from twiceshy.db import connect
from twiceshy.executor import Executor
from twiceshy.providers.faults import FaultyProvider
from twiceshy.providers.outbox import OutboxProvider
from twiceshy.providers.sim import SimRefundProvider
from twiceshy.worker import process_one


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


def _new_case(web, c, csrf, **form) -> tuple[str, str]:
    r = c.post("/cases", data={"csrf": csrf, **form})
    assert r.status_code == 303
    case_id = r.headers["location"].rsplit("/", 1)[1]
    with connect(web.DB) as conn:
        sid = conn.execute("select sandbox_id from cases where id = %s", (case_id,)).fetchone()["sandbox_id"]
    return case_id, str(sid)


def _figures(html: str) -> dict:
    """The dashboard's figures, by their data-k names."""
    return {k: v.strip() for k, v in re.findall(r'data-k="([^"]+)">([^<]*)<', html)}


def _num(text: str) -> int:
    return int(text.replace(",", ""))


def _visitor_a_with_a_finished_case(web):
    """Visitor A arms 'lose the reply', sends the broken-mug sample, and a worker runs it to the end."""
    c, csrf = _visitor(web)
    assert c.post("/break", data={"csrf": csrf, "switch": "lose_reply"}).status_code == 303
    case_id, sid = _new_case(web, c, csrf, sample_id="broken-mug")
    live = switches.SandboxFaults(web.DB)
    ex = Executor(web.DB, {"refund": FaultyProvider(SimRefundProvider(web.DB), live),
                           "message": FaultyProvider(OutboxProvider(web.DB), live)},
                  worker_id="dash-w", lease_seconds=30, provider_timeout=5, settle_seconds=0, backoff_base=0)
    for _ in range(20):
        if not process_one(web.DB, "dash-w", ex, sandbox_id=sid, llm=models.ScriptedSamplesLLM(),
                           settings=pipeline.PipelineSettings()):
            break
    with connect(web.DB) as conn:
        assert conn.execute("select status from cases where id = %s", (case_id,)).fetchone()["status"] == "resolved"
    return c, case_id, sid


def _visitor_b_with_other_data(web):
    """Visitor B: one case nobody runs, one model call with numbers no one else has, one fault fired."""
    c, csrf = _visitor(web)
    case_id, sid = _new_case(web, c, csrf, message="Visitor B wants to know where order ORD-1003 is.")
    with connect(web.DB) as conn:
        conn.execute("update jobs set status = 'done' where case_id = %s", (case_id,))   # no worker runs it
        events.log(conn, sandbox_id=sid, case_id=case_id, kind="model", actor="agent:intake",
                   detail={"agent": "intake", "model": "b-model", "input_tokens": 424242, "output_tokens": 4242,
                           "cost_usd_micros": 4242424, "latency_ms": 42})
    switches.arm(web.DB, sid, "rate_limit")
    assert switches.fire_now(web.DB, sid, "rate_limit", case_id=case_id, effect="only in sandbox B")
    return c, case_id, sid


def test_nav_links_to_the_dashboard(web):
    c, _ = _visitor(web)
    assert 'href="/dashboard"' in c.get("/").text


def test_dashboard_shows_the_visitors_own_cases_actions_faults_and_model_calls(web):
    a, a_case, a_sid = _visitor_a_with_a_finished_case(web)
    _visitor_b_with_other_data(web)
    r = a.get("/dashboard")
    assert r.status_code == 200
    k = _figures(r.text)
    with connect(web.DB) as conn:
        m = conn.execute("""select count(*)::int n, sum((detail->>'input_tokens')::int)::int tin,
                                   sum((detail->>'output_tokens')::int)::int tout,
                                   sum((detail->>'cost_usd_micros')::int)::int cost
                            from events where sandbox_id = %s and kind = 'model'""", (a_sid,)).fetchone()
    assert _num(k["cases-total"]) == 1 and _num(k["cases-resolved"]) == 1
    assert _num(k["actions-refund-succeeded"]) == 1 and _num(k["actions-message-succeeded"]) == 1
    assert _num(k["provider-refunds"]) == 1 and _num(k["provider-messages"]) == 1
    assert k["provider-refunded"] == "RM 32.00"
    assert _num(k["fired-lose_reply"]) == 1
    assert m["n"] > 0
    assert _num(k["model-calls"]) == m["n"]
    assert _num(k["model-input-tokens"]) == m["tin"] and _num(k["model-output-tokens"]) == m["tout"]
    assert k["model-cost"] == f"${m['cost'] / 1_000_000:,.4f}"
    assert f"/cases/{a_case}" in r.text                       # the fault links to the visitor's own case


def test_dashboard_never_shows_another_visitors_data(web):
    a, a_case, _ = _visitor_a_with_a_finished_case(web)
    b, b_case, _ = _visitor_b_with_other_data(web)
    page_a, page_b = a.get("/dashboard").text, b.get("/dashboard").text
    for secret in ("424,242", "424242", "only in sandbox B", "b-model", b_case):
        assert secret not in page_a, secret
    for secret in (a_case, "lose_reply", switches._EFFECTS["lose_reply"]):
        assert secret not in page_b, secret
    kb = _figures(page_b)
    assert _num(kb["cases-total"]) == 1 and _num(kb["model-calls"]) == 1
    assert _num(kb["model-input-tokens"]) == 424242 and kb["model-cost"] == "$4.2424"
    assert _num(kb["fired-rate_limit"]) == 1 and "fired-lose_reply" not in kb
    assert "actions-refund-succeeded" not in kb and _num(kb["provider-refunds"]) == 0


def test_a_new_visitor_sees_an_empty_dashboard(web):
    _visitor_a_with_a_finished_case(web)
    c, _ = _visitor(web)
    r = c.get("/dashboard")
    k = _figures(r.text)
    assert r.status_code == 200
    assert _num(k["cases-total"]) == 0 and _num(k["model-calls"]) == 0 and _num(k["provider-refunds"]) == 0
    assert not any(name.startswith("fired-") for name in k)
