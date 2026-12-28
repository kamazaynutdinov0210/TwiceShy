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
