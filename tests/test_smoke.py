import os
import uuid

import pytest

from twiceshy.config import ConfigError, load_settings
from twiceshy.db import connect


def test_refuses_live_stripe_key(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://x")
    monkeypatch.setenv("STRIPE_SECRET_KEY", "sk_live_abc")
    with pytest.raises(ConfigError):
        load_settings()


@pytest.mark.parametrize("key", ["sk_test_abc", "rk_test_abc"])
def test_accepts_test_stripe_key(monkeypatch, key):
    monkeypatch.setenv("DATABASE_URL", "postgresql://x")
    monkeypatch.setenv("STRIPE_SECRET_KEY", key)
    assert load_settings().stripe_secret_key == key


@pytest.fixture
def live_worker(db_url):
    """/healthz answers 200 only if a worker process sent a heartbeat in the last 30 s. Run with other tests,
    this test used to borrow one that an earlier test left behind; run alone it got 503. So it brings its
    own, from a made-up host, which "kill now" never touches."""
    host = f"test-host-{uuid.uuid4().hex[:8]}"
    with connect(db_url) as conn:
        conn.execute("insert into worker_heartbeats (worker_id, pid, host) values (%s, %s, %s)",
                     (f"{host}:{os.getpid()}", os.getpid(), host))
    yield
    with connect(db_url) as conn:
        conn.execute("delete from worker_heartbeats where host = %s", (host,))


def test_health_page(db_url, live_worker):
    from fastapi.testclient import TestClient
    from twiceshy.web.app import app

    client = TestClient(app)
    r = client.get("/healthz")
    assert r.status_code == 200
    assert r.json()["db"] == "ok"
    assert "001_init.sql" in r.json()["migrations"]
    assert "TwiceShy" in client.get("/").text


def test_livez_answers_without_the_database_or_a_worker(db_url, monkeypatch):
    """Liveness is about this process only. Readiness, with the database and the workers, is /healthz."""
    from fastapi.testclient import TestClient
    from twiceshy.web import app as web

    def down(*args):
        raise OSError("database down")
    monkeypatch.setattr(web, "connect", down)
    monkeypatch.setattr(web.visitor, "resolve_sandbox", down)      # and it opens no visitor sandbox
    client = TestClient(web.app)
    assert (client.get("/livez").status_code, client.get("/livez").json()) == (200, {"alive": True})
    assert client.get("/healthz").status_code == 503


def test_health_page_shows_the_backlog_of_visitor_work_only(db_url, live_worker):
    from fastapi.testclient import TestClient
    from twiceshy import actions, cases, jobs, sandbox
    from twiceshy.web.app import app

    client = TestClient(app)
    before = client.get("/healthz").json()["backlog"]
    visitor, test = sandbox.create_sandbox(db_url, "visitor"), sandbox.create_sandbox(db_url, "test")
    try:
        with connect(db_url) as conn:
            for sid in (visitor, test):
                case = cases.create_case(conn, sid, sandbox.SHOP_ID, "Broken.", "ORD-1001")
                a, _ = actions.propose_refund(conn, case, 100, actor="test")
                actions.mark_ready(conn, a["id"], actor="test")
                conn.execute("update actions set state = 'executing' where id = %s", (a["id"],))
                conn.execute("update actions set state = 'unknown' where id = %s", (a["id"],))
                job = jobs.enqueue(conn, sid, "reconcile", action_id=a["id"])
                conn.execute("update jobs set run_at = now() - interval '90 seconds' where id = %s", (job["id"],))
        r = client.get("/healthz")
        got = r.json()["backlog"]
        assert got["jobs_due"] == before["jobs_due"] + 1
        assert got["actions_unknown"] == before["actions_unknown"] + 1
        assert got["oldest_due_job_s"] >= 90
        assert r.status_code == 200          # a backlog is shown, it does not take the service down
    finally:
        sandbox.purge_sandbox(db_url, visitor)
        sandbox.purge_sandbox(db_url, test)
