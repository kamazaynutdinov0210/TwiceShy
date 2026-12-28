import os

# Tests use a database of their own on the local Postgres server, never the dev database the app uses
# (twiceshy): they create and delete data in it and clear its model-spend counter for the day.
# TEST_DATABASE_URL names another one (make verify passes a throwaway database); it must be a database
# that only tests use.
DEFAULT_TEST_DB = "postgresql://twiceshy:twiceshy@127.0.0.1:55432/twiceshy_test"
TEST_DB = os.environ.get("TEST_DATABASE_URL") or DEFAULT_TEST_DB
os.environ.setdefault("LLM_PROVIDER", "scripted")  # tests never depend on a local .env
os.environ["DATABASE_URL"] = TEST_DB               # the web app, workers and subprocesses use it too

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from twiceshy import actions, cases, sandbox
from twiceshy.db import connect
from twiceshy.executor import Executor, Hooks
from twiceshy.migrate import migrate
from twiceshy.providers.faults import FaultyProvider
from twiceshy.providers.outbox import OutboxProvider
from twiceshy.providers.sim import SimRefundProvider


def _create_if_missing(url):
    """Create the test database the first time the suite runs on this Postgres server."""
    name = conninfo_to_dict(url)["dbname"]
    with psycopg.connect(make_conninfo(url, dbname="postgres"), autocommit=True) as conn:
        if conn.execute("select 1 from pg_database where datname = %s", (name,)).fetchone() is None:
            try:
                conn.execute(sql.SQL("create database {}").format(sql.Identifier(name)))
            except psycopg.errors.DuplicateDatabase:
                pass    # another test run created it at the same moment


@pytest.fixture(scope="session")
def db_url():
    if TEST_DB == DEFAULT_TEST_DB:
        _create_if_missing(TEST_DB)
    migrate(TEST_DB)
    # The scripted test model books a placeholder 1000 micro-dollars per call against the daily spend cap for
    # real model calls ($5.00 by default). Spend left by earlier runs on the same day must not reach that cap
    # and send this run's cases to a person, so each run starts with today's counter cleared. The cap itself,
    # and the tests of it, are unchanged.
    with connect(TEST_DB) as conn:
        conn.execute("delete from daily_spend where day = current_date")
    return TEST_DB


@pytest.fixture
def sandbox_id(db_url):
    sid = sandbox.create_sandbox(db_url, kind="test")
    yield sid
    sandbox.purge_sandbox(db_url, sid)


class World:
    """Test helper: one sandbox, its providers (with fault switches) and executors."""

    def __init__(self, db_url, sandbox_id):
        self.db_url = db_url
        self.sandbox_id = sandbox_id
        self.faults: dict = {}
        self.refunds = FaultyProvider(SimRefundProvider(db_url), self.faults)
        self.messages = FaultyProvider(OutboxProvider(db_url), self.faults)

    def executor(self, worker="w1", hooks=None, **kw):
        opts = dict(lease_seconds=30, provider_timeout=5, settle_seconds=0,
                    backoff_base=0, max_attempts=3, lookup_retries=1)
        opts.update(kw)
        return Executor(self.db_url, {"refund": self.refunds, "message": self.messages},
                        worker_id=worker, hooks=Hooks(hooks or {}), **opts)

    def new_case(self, order_id="ORD-1001", message="My parcel arrived broken."):
        with connect(self.db_url) as conn:
            return cases.create_case(conn, self.sandbox_id, sandbox.SHOP_ID, message, order_id)

    def refund_action(self, amount_minor, order_id="ORD-1001", case=None, ready=True):
        case = case or self.new_case(order_id)
        with connect(self.db_url) as conn:
            action, _ = actions.propose_refund(conn, case, amount_minor, actor="test")
            if ready:
                action = actions.mark_ready(conn, action["id"], actor="test")
        return action

    def message_action(self, case=None, body="Your refund is on its way."):
        case = case or self.new_case()
        with connect(self.db_url) as conn:
            action, _ = actions.propose_message(conn, case, to="customer@example.com",
                                                subject="About your order", body=body,
                                                actor="test")
            return actions.mark_ready(conn, action["id"], actor="test")

    def action(self, action_id):
        with connect(self.db_url) as conn:
            return conn.execute("select * from actions where id = %s", (action_id,)).fetchone()

    def refunds_made(self, intent_key=None):
        with connect(self.db_url) as conn:
            q = "select count(*) as n from sim.refunds where sandbox_id = %s"
            args = [self.sandbox_id]
            if intent_key:
                q += " and metadata->>'intent_key' = %s"
                args.append(intent_key)
            return conn.execute(q, args).fetchone()["n"]

    def messages_sent(self, intent_key):
        with connect(self.db_url) as conn:
            return conn.execute(
                "select count(*) as n from outbox.messages where sandbox_id = %s"
                " and metadata->>'intent_key' = %s", (self.sandbox_id, intent_key)).fetchone()["n"]

    def expire_lease(self, action_id):
        with connect(self.db_url) as conn:
            conn.execute("update actions set lease_expires_at = now() - interval '1 second'"
                         " where id = %s", (action_id,))

    def states(self, action_id):
        with connect(self.db_url) as conn:
            rows = conn.execute("select to_state from events where action_id = %s and kind = 'state'"
                                " order by id", (action_id,)).fetchall()
        return [r["to_state"] for r in rows]


@pytest.fixture
def world(db_url, sandbox_id):
    return World(db_url, sandbox_id)


@pytest.fixture
def flow(world):
    from helpers import Flow
    return Flow(world)
