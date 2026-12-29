"""Break-it switches, the outbox over HTTP, the Stripe adapter (mocked), the web app's safety
features, the worker supervisor, and log redaction."""
import asyncio
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid

import httpx
import pytest
from fastapi.testclient import TestClient

from twiceshy import cases, events, jobs, logs, models, pipeline, sandbox, samples, switches
from twiceshy.config import ConfigError, load_settings
from twiceshy.db import connect
from twiceshy.executor import Executor, Hooks
from twiceshy.llm import ScriptedLLM
from twiceshy.outbox_service import create_app
from twiceshy.providers.base import (ActionRequest, ProviderMismatch, ProviderRateLimited, ProviderRejected,
                                     ProviderUnavailable, ProviderUnknown)
from twiceshy.providers.faults import FaultyProvider
from twiceshy.providers.outbox import HttpOutboxProvider, OutboxProvider
from twiceshy.providers.sim import SimRefundProvider
from twiceshy.providers.stripe import StripeRefundProvider
from twiceshy.supervisor import kill_pid, pid_alive
from twiceshy.web import visitor
from twiceshy.worker import process_one

SETTINGS = pipeline.PipelineSettings()


def _executor(db_url, refunds, messages, **kw):
    return Executor(db_url, {"refund": refunds, "message": messages}, worker_id=kw.pop("worker", "w"),
                    lease_seconds=30, provider_timeout=5, settle_seconds=0, backoff_base=0, **kw)


# ------------------------------------------------------------------------------------ switches

def test_switch_fires_once_and_only_in_its_own_sandbox(db_url):
    a, b = sandbox.create_sandbox(db_url, "test"), sandbox.create_sandbox(db_url, "test")
    try:
        switches.arm(db_url, a, "lose_reply")
        assert switches.fire_now(db_url, b, "lose_reply") is False     # other visitor: nothing
        assert switches.fire_now(db_url, a, "lose_reply") is True
        assert switches.fire_now(db_url, a, "lose_reply") is False     # single shot used up
        assert switches.get(db_url, a)["lose_reply"] == 0
    finally:
        sandbox.purge_sandbox(db_url, a)
        sandbox.purge_sandbox(db_url, b)


def test_lose_reply_switch_through_the_executor_gives_one_refund(world):
    switches.arm(world.db_url, world.sandbox_id, "lose_reply")
    db_faults = switches.SandboxFaults(world.db_url)
    ex = _executor(world.db_url, FaultyProvider(SimRefundProvider(world.db_url), db_faults),
                   FaultyProvider(OutboxProvider(world.db_url), db_faults))
    a = world.refund_action(3000)
    assert ex.run(a["id"]).status == "succeeded"
    assert world.refunds_made() == 1
    assert world.states(a["id"])[-2:] == ["unknown", "succeeded"]


def test_duplicate_job_switch_enqueues_twice_and_still_refunds_once(world):
    switches.arm(world.db_url, world.sandbox_id, "duplicate_job")
    a = world.refund_action(3000)
    with connect(world.db_url) as conn:
        jobs.enqueue(conn, world.sandbox_id, "execute_action", action_id=a["id"])
        n = conn.execute("select count(*) n from jobs where action_id = %s", (a["id"],)).fetchone()["n"]
    assert n == 2
    ex = world.executor()
    while process_one(world.db_url, "w", ex, sandbox_id=world.sandbox_id):
        pass
    assert world.refunds_made() == 1


@pytest.mark.parametrize("shots, expected", [(1, "executing"), (2, "needs_human")])
def test_model_rubbish_switch(db_url, sandbox_id, shots, expected):
    switches.arm(db_url, sandbox_id, "model_rubbish", shots)
    sample = samples.BY_ID["in-transit"]
    with connect(db_url) as conn:
        case = cases.create_case(conn, sandbox_id, sandbox.SHOP_ID, sample.message, sample_id=sample.id)
    llm = models.FaultyLLM(models.ScriptedSamplesLLM(), db_url)
    assert pipeline.run_case(db_url, case["id"], llm, SETTINGS) == expected


def test_rate_limit_switch_backs_off_then_succeeds(world):
    switches.arm(world.db_url, world.sandbox_id, "rate_limit")
    f = switches.SandboxFaults(world.db_url)
    ex = _executor(world.db_url, FaultyProvider(SimRefundProvider(world.db_url), f), world.messages)
    a = world.refund_action(1000)
    outcomes = [ex.run(a["id"]).status for _ in range(3)]
    assert outcomes == ["retry_later", "retry_later", "succeeded"]
    assert world.refunds_made() == 1


# ------------------------------------------------------------------------------------ outbox over HTTP

@pytest.fixture
def outbox_http(db_url, monkeypatch):
    monkeypatch.setenv("OUTBOX_TOKEN", "test-token")
    return TestClient(create_app(db_url))


def test_outbox_needs_the_token_and_has_no_idempotency(outbox_http, sandbox_id):
    body = {"sandbox_id": sandbox_id, "to": "a@example.com", "subject": "s", "body": "b",
            "metadata": {"intent_key": "k1"}}
    assert outbox_http.post("/messages", json=body).status_code == 401
    h = {"Authorization": "Bearer test-token"}
    assert outbox_http.post("/messages", json=body, headers=h).status_code == 201
    assert outbox_http.post("/messages", json=body, headers=h).status_code == 201    # sent twice!
    found = outbox_http.get("/messages", params={"sandbox_id": sandbox_id, "intent_key": "k1"}, headers=h).json()
    assert len(found["data"]) == 2


def test_executor_over_http_outbox_with_lost_reply_sends_one_message(world, outbox_http):
    provider = FaultyProvider(HttpOutboxProvider(token="test-token", client=outbox_http), {"lose_reply": 1})
    ex = _executor(world.db_url, world.refunds, provider)
    a = world.message_action()
    assert ex.run(a["id"]).status == "succeeded"
    assert world.messages_sent(a["intent_key"]) == 1


def test_http_outbox_errors_map_to_unknown_and_unavailable():
    def boom(request):
        raise httpx.ConnectTimeout("down")
    p = HttpOutboxProvider(token="t", client=httpx.Client(base_url="http://x", transport=httpx.MockTransport(boom)))
    req = ActionRequest("a", "00000000-0000-0000-0000-000000000000", "message", "k", None, None,
                        {"to": "x", "subject": "s", "body": "b"})
    with pytest.raises(ProviderUnknown):
        p.execute(req, 1)
    with pytest.raises(ProviderUnavailable):
        p.lookup(req, 1)


# ------------------------------------------------------------------------------------ stripe (mocked)

REQ = ActionRequest("act-1", "sb", "refund", "intent-abc", 3200, "MYR", {"payment_ref": "ch_123"})


class FakeStripe:
    """Mocked Stripe refunds API with idempotency keys, used through httpx.MockTransport."""

    def __init__(self):
        self.refunds, self.by_key, self.seen, self.script = [], {}, [], []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        if self.script:
            action = self.script.pop(0)
            if isinstance(action, Exception):
                raise action
            if isinstance(action, httpx.Response):
                return action
        if request.method == "POST":
            form = dict(urllib.parse.parse_qsl(request.content.decode()))
            key = request.headers["Idempotency-Key"]
            if key in self.by_key:
                return httpx.Response(200, json=self.by_key[key])
            r = {"id": f"re_{len(self.refunds) + 1}", "object": "refund", "amount": int(form["amount"]), "currency": "myr",
                 "charge": form["charge"], "status": "succeeded", "metadata": {"intent_key": form["metadata[intent_key]"]}}
            self.refunds.insert(0, r)
            self.by_key[key] = r
            return httpx.Response(200, json=r)
        after = request.url.params.get("starting_after")
        data = self.refunds
        if after:
            data = data[[x["id"] for x in data].index(after) + 1:]
        return httpx.Response(200, json={"object": "list", "data": data[:2], "has_more": len(data) > 2})


def _stripe(fake):
    return StripeRefundProvider("sk_test_mock", transport=httpx.MockTransport(fake))


def test_stripe_refuses_live_and_missing_keys():
    for key in (None, "", "sk_live_abc", "pk_test_abc"):
        with pytest.raises(ConfigError):
            StripeRefundProvider(key)


def test_stripe_sends_idempotency_key_metadata_and_auth():
    fake = FakeStripe()
    assert _stripe(fake).execute(REQ, 5) == "re_1"
    req = fake.seen[0]
    form = dict(urllib.parse.parse_qsl(req.content.decode()))
    assert req.url.path == "/v1/refunds" and req.headers["Idempotency-Key"] == "intent-abc"
    assert form == {"charge": "ch_123", "amount": "3200", "reason": "requested_by_customer",
                    "metadata[intent_key]": "intent-abc", "metadata[action_id]": "act-1"}
    assert req.headers["Authorization"].startswith("Basic ")


@pytest.mark.parametrize("response, exc", [
    (httpx.Response(429, json={"error": {"type": "invalid_request_error", "message": "slow down"}}), ProviderRateLimited),
    (httpx.Response(409, json={"error": {"type": "idempotency_error"}}), ProviderRateLimited),
    (httpx.Response(500, json={"error": {"type": "api_error"}}), ProviderUnknown),
    (httpx.Response(400, json={"error": {"type": "invalid_request_error", "code": "charge_already_refunded"}}), ProviderRejected),
    (httpx.Response(402, json={"error": {"type": "card_error"}}), ProviderRejected),
    (httpx.ReadTimeout("slow"), ProviderUnknown),
    (httpx.ConnectError("down"), ProviderUnknown),
])
def test_stripe_error_mapping(response, exc):
    fake = FakeStripe()
    fake.script = [response]
    with pytest.raises(exc):
        _stripe(fake).execute(REQ, 5)


def test_stripe_lookup_pages_through_refunds_by_metadata():
    fake = FakeStripe()
    s = _stripe(fake)
    target = s.execute(REQ, 5)
    for i in range(4):
        s.execute(ActionRequest(f"a{i}", "sb", "refund", f"other-{i}", 100, "MYR", {"payment_ref": "ch_123"}), 5)
    assert s.lookup(REQ, 5) == target
    assert s.lookup(ActionRequest("x", "sb", "refund", "never", 1, "MYR", {"payment_ref": "ch_123"}), 5) is None
    fake.script = [httpx.Response(503)]
    with pytest.raises(ProviderUnavailable):
        s.lookup(REQ, 5)


def test_stripe_records_lists_every_refund_for_the_intent_key_across_pages():
    """For the duplicate audit: e.g. a retry after Stripe forgot the idempotency key (kept >= 24 h)."""
    fake = FakeStripe()
    s = _stripe(fake)
    first = s.execute(REQ, 5)
    for i in range(3):
        s.execute(ActionRequest(f"a{i}", "sb", "refund", f"other-{i}", 100, "MYR", {"payment_ref": "ch_123"}), 5)
    fake.by_key.clear()                      # the provider no longer remembers the key
    second = s.execute(REQ, 5)
    assert sorted(s.records(REQ, 5)) == sorted([first, second])
    assert s.records(ActionRequest("x", "sb", "refund", "never", 1, "MYR", {"payment_ref": "ch_123"}), 5) == []


@pytest.mark.parametrize("wrong", [{"amount": 3100}, {"currency": "usd"}, {"status": "failed"}, {"status": "canceled"}])
def test_stripe_lookup_refuses_a_refund_that_does_not_match_the_action(wrong):
    """The intent key alone is not proof: the amount, the currency and the refund's status count too."""
    fake = FakeStripe()
    s = _stripe(fake)
    s.execute(REQ, 5)
    fake.refunds[0].update(wrong)
    with pytest.raises(ProviderMismatch, match="re_1"):
        s.lookup(REQ, 5)


@pytest.mark.parametrize("status", ["pending", "requires_action", "succeeded"])
def test_stripe_lookup_accepts_a_refund_stripe_has_taken_on(status):
    fake = FakeStripe()
    s = _stripe(fake)
    s.execute(REQ, 5)
    fake.refunds[0]["status"] = status
    assert s.lookup(REQ, 5) == "re_1"


def test_stripe_lookup_finds_the_good_refund_behind_a_failed_one():
    fake = FakeStripe()
    s = _stripe(fake)
    good = s.execute(REQ, 5)
    fake.by_key.clear()
    s.execute(REQ, 5)
    fake.refunds[0]["status"] = "failed"        # the newest comes first in the list
    assert s.lookup(REQ, 5) == good


def test_stripe_records_leave_out_refunds_that_did_not_stand():
    """The audit then counts 0 for a refund that failed after Stripe accepted it, and a person looks."""
    fake = FakeStripe()
    s = _stripe(fake)
    s.execute(REQ, 5)
    fake.refunds[0]["status"] = "failed"
    assert s.records(REQ, 5) == []


@pytest.mark.parametrize("body, exc", [
    ({"id": "re_9", "amount": 3200, "currency": "myr", "status": "failed"}, ProviderRejected),    # no money moved
    ({"id": "re_9", "amount": 3200, "currency": "myr", "status": "canceled"}, ProviderRejected),
    ({"id": "re_9", "amount": 9900, "currency": "myr", "status": "succeeded"}, ProviderUnknown),  # never taken as done
])
def test_stripe_execute_checks_the_refund_it_gets_back(body, exc):
    fake = FakeStripe()
    fake.script = [httpx.Response(200, json=body)]
    with pytest.raises(exc, match="re_9"):
        _stripe(fake).execute(REQ, 5)


def test_a_stripe_refund_of_another_amount_goes_to_a_person_and_is_never_sent_again(world):
    fake = FakeStripe()
    with connect(world.db_url) as conn:
        conn.execute("update payments set provider_payment_id = 'ch_123' where sandbox_id = %s and order_id = 'ORD-1001'",
                     (world.sandbox_id,))
    provider = FaultyProvider(_stripe(fake), {"lose_reply": 1})
    a = world.refund_action(3000)
    crashing = _executor(world.db_url, provider, world.messages, max_steps=1)
    assert crashing.run(a["id"]).status == "step_limit"      # reply lost: the action is unknown
    fake.refunds[0]["amount"] = 2000
    assert _executor(world.db_url, provider, world.messages).run(a["id"]).status == "awaiting_human"
    assert "re_1" in world.action(a["id"])["last_error"]
    assert [c.op for c in provider.calls] == ["execute", "lookup"]       # asked once, sent once
    assert len(fake.refunds) == 1


def test_stripe_lost_reply_is_reconciled_with_one_refund(world):
    """End to end with the real executor: Stripe makes the refund, the reply is lost, reconciliation
    finds it by metadata. (Mocked Stripe; not run against the real API.)"""
    fake = FakeStripe()
    with connect(world.db_url) as conn:
        conn.execute("update payments set provider_payment_id = 'ch_123' where sandbox_id = %s and order_id = 'ORD-1001'",
                     (world.sandbox_id,))
    ex = _executor(world.db_url, FaultyProvider(_stripe(fake), {"lose_reply": 1}), world.messages)
    a = world.refund_action(3000)
    assert ex.run(a["id"]).status == "succeeded"
    assert len(fake.refunds) == 1 and world.action(a["id"])["provider_ref"] == "re_1"


# ------------------------------------------------------------------------------------ web app

@pytest.fixture
def web(db_url):
    from twiceshy.web import app as webapp
    with connect(db_url) as conn:
        conn.execute("delete from rate_limits")
    return webapp


def _visitor(web, ip=None):
    headers = {"X-Forwarded-For": ip} if ip else {}
    c = TestClient(web.app, base_url="https://testserver", follow_redirects=False, headers=headers)
    r = c.get("/")
    assert r.status_code == 200
    csrf = r.text.split('name="csrf" value="')[1].split('"')[0]
    return c, csrf


def test_new_case_needs_csrf(web):
    c, csrf = _visitor(web)
    assert c.post("/cases", data={"sample_id": "broken-mug"}).status_code == 403
    assert c.post("/cases", data={"sample_id": "broken-mug", "csrf": "wrong"}).status_code == 403
    r = c.post("/cases", data={"sample_id": "broken-mug", "csrf": csrf})
    assert r.status_code == 303 and r.headers["location"].startswith("/cases/")


def test_visitors_cannot_see_or_approve_each_others_cases(web):
    a, csrf_a = _visitor(web)
    b, csrf_b = _visitor(web)
    loc = a.post("/cases", data={"sample_id": "broken-mug", "csrf": csrf_a}).headers["location"]
    assert a.get(loc).status_code == 200
    assert b.get(loc).status_code == 404
    case_id = loc.rsplit("/", 1)[1]
    with connect(web.DB) as conn:
        case = conn.execute("update cases set order_id = 'ORD-1006' where id = %s returning *", (case_id,)).fetchone()
        from twiceshy import actions
        act, _ = actions.propose_refund(conn, case, 3200, actor="test")
        actions.require_approval(conn, act["id"], actor="test", reason="test")
    assert b.post(f"/actions/{act['id']}/approve", data={"csrf": csrf_b}).status_code == 404
    with connect(web.DB) as conn:
        assert conn.execute("select state from actions where id = %s", (act["id"],)).fetchone()["state"] == "awaiting_approval"


def test_switches_are_saved_per_visitor(web):
    a, csrf_a = _visitor(web)
    b, _ = _visitor(web)
    assert a.post("/break", data={"switch": "kill_worker", "csrf": csrf_a}).status_code == 303
    assert "armed ×1" in a.get("/break").text
    assert "armed ×1" not in b.get("/break").text


def test_rate_limit_on_new_cases(web):
    c, csrf = _visitor(web)
    codes = [c.post("/cases", data={"sample_id": "in-transit", "csrf": csrf}).status_code for _ in range(9)]
    assert codes[:8] == [303] * 8 and codes[8] == 429


def test_input_size_limits(web):
    c, csrf = _visitor(web)
    assert c.post("/cases", data={"message": "x" * 20_000, "csrf": csrf}).status_code == 413
    r = c.post("/cases", data={"message": "y" * 2001, "csrf": csrf})
    assert r.status_code == 400 and "2000 characters" in r.text


def test_friendly_error_pages_and_no_stack_traces(web):
    c, _ = _visitor(web)
    r = c.get("/cases/not-a-uuid")
    assert r.status_code == 404 and "does not exist" in r.text and "Traceback" not in r.text
    assert c.get("/nope").status_code == 404


@pytest.mark.parametrize("path, fields, status", [
    ("/cases", {"message": "The mug\x00 from ORD-1006 broke."}, 303),       # Postgres text cannot hold a NUL
    ("/cases", {"csrf": "\u00e9"}, 403),
    ("/cases", {f"f{i}": "x" for i in range(30)}, 400),
    ("/break", {"switch": "lose_reply", "shots": "\u00b2"}, 303),           # a digit to str.isdigit(), not to int()
    ("/break", {"switch": "lose_reply", "shots": "9" * 5000}, 303),
])
def test_odd_form_input_is_never_a_server_error(web, path, fields, status):
    c, csrf = _visitor(web)
    r = c.post(path, data={"csrf": csrf, **fields})
    assert r.status_code == status
    if status == 303 and path == "/cases":
        assert "The mug\ufffd from ORD-1006 broke." in c.get(r.headers["location"]).text


def test_a_cookie_with_odd_bytes_is_a_new_visitor_not_an_error(web):
    c = TestClient(web.app, base_url="https://testserver")
    r = c.get("/", headers={"cookie": b"ts_sb=abc.\xe9\xe9"})
    assert r.status_code == 200 and "ts_sb=" in r.headers["set-cookie"]


def test_a_body_without_a_length_is_cut_off_at_the_limit():
    """A chunked body does not say how long it is. Reading stops at the limit instead of holding all of it."""
    read = []

    async def receive():
        read.append(1)
        return {"type": "http.request", "body": b"x" * 10_000, "more_body": len(read) < 1000}

    request = visitor.Request({"type": "http", "method": "POST", "headers": []}, receive)
    with pytest.raises(visitor.HTTPException) as e:
        asyncio.run(visitor.read_form(request))
    assert e.value.status_code == 413 and len(read) == 2


def test_reset_gives_a_fresh_sandbox(web):
    c, csrf = _visitor(web)
    first = c.cookies["ts_sb"]
    c.post("/cases", data={"sample_id": "in-transit", "csrf": csrf})
    assert c.post("/reset", data={"csrf": csrf}).status_code == 303
    assert c.cookies["ts_sb"] != first
    assert "No cases yet" in c.get("/").text


def test_health_reports_db_and_workers(web):
    c = TestClient(web.app)
    r = c.get("/healthz")
    body = r.json()
    assert body["db"] == "ok" and "workers_alive" in body
    assert r.status_code == (200 if body["worker_alive"] else 503)


def test_screens_render_and_label_the_model(web):
    c, _ = _visitor(web)
    for path in ("/", "/break", "/scoreboard"):
        r = c.get(path)
        assert r.status_code == 200 and "Scripted test model · not AI" in r.text and "Simulated payments" in r.text
    assert "default-src 'self'" in r.headers["content-security-policy"]


# ------------------------------------------------------------------------------------ client address, global caps

@pytest.mark.parametrize("value, hops", [(None, 0), ("", 0), ("0", 0), ("1", 1), (" 2 ", 2)])
def test_trusted_proxy_hops_setting(monkeypatch, value, hops):
    if value is None:
        monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
    else:
        monkeypatch.setenv("TRUSTED_PROXY_HOPS", value)
    assert load_settings().trusted_proxy_hops == hops


@pytest.mark.parametrize("value", ["-1", "one", "1.5", "6"])
def test_trusted_proxy_hops_must_be_a_small_whole_number(monkeypatch, value):
    monkeypatch.setenv("TRUSTED_PROXY_HOPS", value)
    with pytest.raises(ConfigError, match="TRUSTED_PROXY_HOPS"):
        load_settings()


def test_render_blueprint_trusts_three_proxy_hops():
    """On the deployed Render service an ordinary browser visit arrives with three X-Forwarded-For entries:
    the owner's `visitor_new` log line showed forwarded_for_entries=3 (docs/THREAT_MODEL.md). With fewer
    hops, visitors would share the address bucket of a Render proxy; with more, a client could pick its own."""
    from twiceshy.config import ROOT
    text = (ROOT / "render.yaml").read_text(encoding="utf-8")
    assert re.search(r'- key: TRUSTED_PROXY_HOPS\s.*\n\s+value: "3"', text)


def _scope(headers, client=("198.51.100.9", 4321)):
    return {"type": "http", "scheme": "http", "client": client,
            "headers": [(k.lower().encode("latin-1"), v.encode("latin-1")) for k, v in headers]}


@pytest.mark.parametrize("hops, headers, client", [
    (0, [("X-Forwarded-For", "203.0.113.7")], "198.51.100.9"),             # no proxy: the header is ignored
    (1, [("X-Forwarded-For", "10.9.9.9, 203.0.113.7")], "203.0.113.7"),    # forged entry left of the proxy's
    (1, [("X-Forwarded-For", "10.9.9.9"), ("X-Forwarded-For", "203.0.113.7")], "203.0.113.7"),  # two headers
    (2, [("X-Forwarded-For", "10.9.9.9, 203.0.113.7, 192.0.2.1")], "203.0.113.7"),
    (1, [], "198.51.100.9"),                                                # no header: the TCP peer
    (2, [("X-Forwarded-For", "203.0.113.7")], "198.51.100.9"),             # fewer entries than proxies
])
def test_client_address_trusts_only_the_configured_proxy_hops(hops, headers, client):
    scope = _scope(headers)
    visitor.apply_proxy_hops(scope, hops)
    assert scope["client"][0] == client


@pytest.mark.parametrize("fwd, proto, scheme", [
    ("203.0.113.7, 10.0.0.1, 10.0.0.2", "https", "https"),                 # one value kept for the whole chain
    ("6.6.6.6, 203.0.113.7, 10.0.0.1, 10.0.0.2", "http, https", "https"),  # the client's own entry is on the left
    ("203.0.113.7, 10.0.0.1, 10.0.0.2", "gopher", "http"),
    ("203.0.113.7", "https", "http"),                                      # did not come through all proxies
])
def test_proxies_that_keep_one_scheme_for_the_whole_chain(fwd, proto, scheme):
    """Every proxy appends to X-Forwarded-For, but many pass a single X-Forwarded-Proto along."""
    scope = _scope([("X-Forwarded-For", fwd), ("X-Forwarded-Proto", proto)])
    visitor.apply_proxy_hops(scope, 3)
    assert scope["scheme"] == scheme


@pytest.mark.parametrize("hops, proto, scheme", [
    (0, "https", "http"),             # no proxy: the header is ignored
    (1, "https", "https"),
    (1, "http, https", "https"),      # the proxy appended its own entry
    (1, "gopher", "http"),            # not a scheme we accept
])
def test_scheme_trusts_only_the_configured_proxy_hops(hops, proto, scheme):
    scope = _scope([("X-Forwarded-Proto", proto)])
    visitor.apply_proxy_hops(scope, hops)
    assert scope["scheme"] == scheme


@pytest.mark.parametrize("hops, header", [
    (0, "10.9.{i}.1"),                            # nothing in front: the whole header is the client's own text
    (1, "10.9.{i}.1, 203.0.113.7"),               # Render appends the address it saw
    (2, "10.9.{i}.1, 203.0.113.7, 192.0.2.1"),
])
def test_a_forged_forwarded_for_still_counts_against_the_real_client(web, monkeypatch, hops, header):
    monkeypatch.setattr(web, "PROXY_HOPS", hops)
    monkeypatch.setitem(visitor.LIMITS, "new_sandbox_ip", (3, 3600))
    codes = [TestClient(web.app, base_url="https://testserver")
             .get("/", headers={"X-Forwarded-For": header.format(i=i)}).status_code for i in range(4)]
    assert codes == [200, 200, 200, 429]


def test_serve_leaves_forwarded_headers_to_the_app(monkeypatch):
    """uvicorn's own proxy support with forwarded_allow_ips='*' takes the first, forgeable entry."""
    from twiceshy import serve
    seen = {}
    monkeypatch.setattr(serve, "migrate", lambda url: [])
    monkeypatch.setattr(serve, "_keep_supervisor", lambda stop: None)
    monkeypatch.setattr(serve.uvicorn, "run", lambda *a, **kw: seen.update(kw))
    for key in ("OUTBOX_TOKEN", "OUTBOX_URL", "SECRET_KEY"):
        monkeypatch.setenv(key, "test")
    assert serve.main(["--port", "8123"]) == 0
    assert seen["proxy_headers"] is False and "forwarded_allow_ips" not in seen


def test_new_visitor_log_counts_forwarded_entries_without_addresses(web, monkeypatch, caplog):
    """After deploy, this log line shows how many proxies really sit in front (no address is logged)."""
    monkeypatch.setattr(web, "PROXY_HOPS", 1)
    root = logging.getLogger("twiceshy")              # does not propagate, so attach the capture handler
    root.addHandler(caplog.handler)
    try:
        TestClient(web.app, base_url="https://testserver").get(
            "/", headers={"X-Forwarded-For": "10.9.9.9, 203.0.113.7", "X-Forwarded-Proto": "https"})
    finally:
        root.removeHandler(caplog.handler)
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("visitor_new")]
    assert lines and "forwarded_for_entries=2" in lines[0]
    # With no proto entry at all, the app could not tell that a visit used HTTPS.
    assert "forwarded_proto_entries=1" in lines[0]
    assert "203.0.113" not in lines[0] and "10.9.9.9" not in lines[0]


def test_new_sandboxes_have_a_global_cap(web, monkeypatch):
    """Different real clients together cannot create more than the global cap."""
    monkeypatch.setattr(web, "PROXY_HOPS", 1)
    monkeypatch.setitem(visitor.LIMITS, "new_sandbox_global", (3, 3600))
    codes = [TestClient(web.app, base_url="https://testserver")
             .get("/", headers={"X-Forwarded-For": f"203.0.113.{i}"}).status_code for i in range(4)]
    assert codes == [200, 200, 200, 429]


def test_new_cases_have_a_global_cap(web, monkeypatch):
    monkeypatch.setattr(web, "PROXY_HOPS", 1)
    monkeypatch.setitem(visitor.LIMITS, "new_case_global", (2, 600))
    a, csrf_a = _visitor(web, ip="203.0.113.1")
    b, csrf_b = _visitor(web, ip="203.0.113.2")
    codes = [a.post("/cases", data={"sample_id": "in-transit", "csrf": csrf_a}).status_code,
             b.post("/cases", data={"sample_id": "in-transit", "csrf": csrf_b}).status_code,
             b.post("/cases", data={"sample_id": "in-transit", "csrf": csrf_b}).status_code]
    assert codes == [303, 303, 429]


@pytest.mark.parametrize("limit", ["new_sandbox_ip", "new_sandbox_global"])
def test_reset_counts_as_a_new_sandbox(web, monkeypatch, limit):
    """Reset creates a sandbox too; without this a visitor could reset for a fresh per-sandbox budget forever."""
    monkeypatch.setitem(visitor.LIMITS, limit, (2, 3600))
    c, csrf = _visitor(web)                                           # sandbox 1
    assert c.post("/reset", data={"csrf": csrf}).status_code == 303   # sandbox 2
    kept = c.cookies["ts_sb"]
    r = c.post("/reset", data={"csrf": csrf})                         # sandbox 3: over the limit
    assert r.status_code == 429 and c.cookies["ts_sb"] == kept       # the visitor keeps sandbox 2


# ------------------------------------------------------------------------------------ kill now

@pytest.fixture
def fake_workers(web, monkeypatch):
    """Heartbeat rows for throwaway sleeper processes on a made-up host. 'Kill now' only kills workers
    on its own host, so it can only pick these, never a real worker that uses this database."""
    host = f"test-host-{uuid.uuid4().hex[:8]}"
    monkeypatch.setattr(web, "HOST", host)
    procs = []

    def start(n):
        new = [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"]) for _ in range(n)]
        with connect(web.DB) as conn:
            for p in new:
                conn.execute("insert into worker_heartbeats (worker_id, pid, host) values (%s, %s, %s)",
                             (f"{host}:{p.pid}", p.pid, host))
        procs.extend(new)
        return new

    yield start
    for p in procs:
        if p.poll() is None:
            p.kill()
        p.wait(timeout=10)
    with connect(web.DB) as conn:
        conn.execute("delete from worker_heartbeats where host = %s", (host,))


def _kill(c, csrf):
    return c.post("/break/kill-now", data={"csrf": csrf})


def _wait_dead(procs, n, seconds=10):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and sum(p.poll() is not None for p in procs) < n:
        time.sleep(0.1)
    return sum(p.poll() is not None for p in procs)


def test_kill_now_never_kills_the_last_healthy_worker(web, fake_workers):
    (only,) = fake_workers(1)
    c, csrf = _visitor(web)
    r = _kill(c, csrf)
    assert r.status_code == 409 and "leave no healthy worker process" in r.text
    assert _wait_dead([only], 1, seconds=1) == 0
    with connect(web.DB) as conn:
        assert conn.execute("select exit_reason from worker_heartbeats where pid = %s",
                            (only.pid,)).fetchone()["exit_reason"] is None


def test_kill_now_kills_one_of_two_healthy_workers_then_refuses(web, fake_workers):
    procs = fake_workers(2)
    c, csrf = _visitor(web)
    assert _kill(c, csrf).status_code == 303
    assert _wait_dead(procs, 1) == 1
    assert _kill(c, csrf).status_code == 409                  # the survivor is the last healthy one
    assert _wait_dead(procs, 2, seconds=1) == 1


@pytest.mark.parametrize("limit, ips", [("kill_global", ("203.0.113.1", "203.0.113.2")),
                                        ("kill_ip", ("203.0.113.1", "203.0.113.1"))])
def test_kill_now_has_caps_beyond_the_sandbox(web, fake_workers, monkeypatch, limit, ips):
    monkeypatch.setattr(web, "PROXY_HOPS", 1)
    monkeypatch.setitem(visitor.LIMITS, limit, (1, 600))
    procs = fake_workers(3)
    a, csrf_a = _visitor(web, ip=ips[0])
    b, csrf_b = _visitor(web, ip=ips[1])                      # another visitor's sandbox
    assert _kill(a, csrf_a).status_code == 303
    assert _kill(b, csrf_b).status_code == 429                # two healthy workers are left: the cap stops it
    assert _wait_dead(procs, 2, seconds=2) == 1


def test_two_kill_requests_at_once_still_leave_a_healthy_worker(web, fake_workers):
    procs = fake_workers(2)
    visitors = [_visitor(web) for _ in range(2)]
    barrier, codes = threading.Barrier(2), []

    def press(c, csrf):
        barrier.wait()
        codes.append(_kill(c, csrf).status_code)
    threads = [threading.Thread(target=press, args=v) for v in visitors]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=60)
    assert sorted(codes) == [303, 409]
    assert _wait_dead(procs, 2, seconds=2) == 1


def test_break_page_explains_the_kill_rules(web):
    c, _ = _visitor(web)
    text = c.get("/break").text
    assert "never kills the last healthy worker" in text and "limited for all visitors together" in text


# ------------------------------------------------------------------------------------ HSTS

HSTS = "max-age=31536000; includeSubDomains"


def test_hsts_is_sent_over_https_only(web):
    https = TestClient(web.app, base_url="https://testserver").get("/healthz")
    http = TestClient(web.app, base_url="http://testserver").get("/healthz")
    assert https.headers.get("strict-transport-security") == HSTS
    assert "strict-transport-security" not in http.headers


def _secure(set_cookie: str) -> bool:
    return any(part.strip().lower() == "secure" for part in set_cookie.split(";")[1:])


@pytest.mark.parametrize("hops, https", [(1, True), (0, False)])
def test_https_ended_at_the_proxy_gets_hsts_and_secure_cookies(web, monkeypatch, hops, https):
    """Render ends TLS and forwards plain HTTP with X-Forwarded-Proto: https. Without a trusted
    proxy the header is the client's own text and changes nothing."""
    monkeypatch.setattr(web, "PROXY_HOPS", hops)
    r = TestClient(web.app, base_url="http://testserver").get(
        "/", headers={"X-Forwarded-Proto": "https", "X-Forwarded-For": "203.0.113.9"})
    assert r.status_code == 200
    assert (r.headers.get("strict-transport-security") == HSTS) is https
    cookies = r.headers.get_list("set-cookie")
    assert len(cookies) == 2 and all(_secure(c) is https for c in cookies)


def test_early_error_pages_carry_the_security_headers(web, monkeypatch):
    """The guard answers 413, 429 and 503 itself, before the app runs: same headers as any page."""
    monkeypatch.setitem(visitor.LIMITS, "new_sandbox_ip", (0, 3600))
    r = TestClient(web.app, base_url="https://testserver").get("/")
    assert r.status_code == 429
    assert r.headers.get("strict-transport-security") == HSTS
    assert "default-src 'self'" in r.headers.get("content-security-policy", "")
    assert r.headers.get("x-frame-options") == "DENY"


# ------------------------------------------------------------------------------------ supervisor

def test_supervisor_restarts_a_killed_worker(db_url):
    env = dict(os.environ, DATABASE_URL=db_url, LLM_PROVIDER="scripted", WORKER_PROCESSES="1")
    sup = subprocess.Popen([sys.executable, "-m", "twiceshy.supervisor"], env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    started = time.time()

    def worker_pids():
        with connect(db_url) as conn:
            return [r["pid"] for r in conn.execute(
                "select pid from worker_heartbeats where started_at >= to_timestamp(%s)"
                " and exit_reason is null order by started_at", (started - 1,)) if pid_alive(r["pid"])]
    try:
        deadline = time.monotonic() + 30
        while not worker_pids() and time.monotonic() < deadline:
            time.sleep(0.3)
        first = worker_pids()[-1]
        kill_pid(first)                                   # a real, hard kill
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and not (set(worker_pids()) - {first}):
            time.sleep(0.3)
        new = set(worker_pids()) - {first}
        assert new and not pid_alive(first) and all(pid_alive(p) for p in new)
    finally:
        sup.terminate()
        sup.wait(timeout=15)
        with connect(db_url) as conn:
            for r in conn.execute("select pid from worker_heartbeats where started_at >= to_timestamp(%s)",
                                  (started - 1,)):
                if r["pid"] and pid_alive(r["pid"]):
                    kill_pid(r["pid"])


# ------------------------------------------------------------------------------------ logs

def test_logs_redact_secrets():
    fake_url = "postgresql://user:" + "hunter2" + "@db/x"     # built at runtime so the secret scan stays strict
    line = logs.redact(f"key sk-ant-abcdef123456 and {fake_url} and sk_test_ABCDEF123")
    assert "hunter2" not in line and "sk-ant-abc" not in line and "sk_test_ABC" not in line


def test_case_page_shows_tokens_latency_and_cost_per_model_call(web):
    c, csrf = _visitor(web)
    loc = c.post("/cases", data={"sample_id": "broken-mug", "csrf": csrf}).headers["location"]
    llm = ScriptedLLM(samples.scripted_steps(samples.BY_ID["broken-mug"]))
    pipeline.run_case(web.DB, loc.rsplit("/", 1)[1], llm)
    page = c.get(loc).text
    assert "Model calls" in page and len(llm.calls) == 8
    # 8 scripted calls of 100 tokens in, 50 out and $0.0010 each
    assert "Total: 8 calls" in page and ">800<" in page and ">400<" in page and "$0.0080" in page
    assert "placeholders" in page          # the scripted model's numbers are labelled as not real


def test_case_page_shows_the_duplicate_audit(web):
    c, csrf = _visitor(web)
    loc = c.post("/cases", data={"sample_id": "broken-mug", "csrf": csrf}).headers["location"]
    with connect(web.DB) as conn:
        case = conn.execute("select * from cases where id = %s", (loc.rsplit("/", 1)[1],)).fetchone()
        events.log(conn, sandbox_id=case["sandbox_id"], case_id=case["id"], kind="audit", actor="auditor",
                   detail={"provider_records": 2, "refs": ["m1", "m2"], "duplicate": True})
    page = c.get(loc).text
    assert "the provider holds" in page and "duplicate: a person must check" in page
