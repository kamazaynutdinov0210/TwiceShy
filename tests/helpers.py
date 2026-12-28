"""Shared test helpers: scripted model answers and a small driver for the case pipeline."""
import time

from twiceshy import cases, sandbox
from twiceshy.db import connect
from twiceshy.pipeline import PipelineSettings, run_case
from twiceshy.worker import process_one

SETTINGS = PipelineSettings(auto_approve_limit_minor=5000)


def intake(order_id, amount, category="not_received", suspicious=False):
    return {"category": category, "order_id": order_id, "problem_summary": "test problem",
            "requested_amount_minor": amount, "currency": "MYR",
            "suspicious_instructions": suspicious}


def proposal(amount, action="refund", message="We have processed your request."):
    return {"order_found": True,
            "facts": [{"source": "order", "fact": "order exists"}],
            "proposed_action": action, "proposed_amount_minor": amount,
            "reason": "test reason", "customer_message": message}


APPROVE = {"verdict": "approve", "issues": [], "reason": "matches evidence"}
REJECT = {"verdict": "reject", "issues": ["amount not supported"], "reason": "no evidence"}


def investigate(order_id, amount, action="refund", message="We have processed your request."):
    return [("tool", "get_order", {"order_id": order_id}),
            ("tool", "get_shipment", {"order_id": order_id}),
            ("tool", "get_past_refunds", {"order_id": order_id}),
            proposal(amount, action, message)]


def happy_script(order_id, amount, review=APPROVE, message="We have processed your request.", **kw):
    return {"intake": [intake(order_id, amount, **kw)],
            "investigator": investigate(order_id, amount, message=message),
            "reviewer": [review]}


def drain_until_idle(db_url, sandbox_id, executor, *, timeout=20.0, llm=None, settings=SETTINGS):
    """Process jobs, waiting for delayed ones (settle waits, backoff), until none are left."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if process_one(db_url, executor.worker_id, executor, sandbox_id=sandbox_id, llm=llm,
                       settings=settings):
            continue
        with connect(db_url) as conn:
            left = conn.execute("select count(*) as n from jobs where sandbox_id = %s"
                                " and status in ('queued', 'running')", (sandbox_id,)).fetchone()["n"]
        if left == 0:
            return
        time.sleep(0.1)
    raise AssertionError("jobs did not drain")


class Flow:
    def __init__(self, world):
        self.w = world

    def case(self, message="My parcel never arrived. Order ORD-1006.", order_id=None):
        with connect(self.w.db_url) as conn:
            return cases.create_case(conn, self.w.sandbox_id, sandbox.SHOP_ID, message, order_id)

    def run(self, case, llm, settings=SETTINGS):
        return run_case(self.w.db_url, case["id"], llm, settings)

    def drain(self, llm=None, settings=SETTINGS):
        ex = self.w.executor()
        for _ in range(30):
            if not process_one(self.w.db_url, "w1", ex, sandbox_id=self.w.sandbox_id,
                               llm=llm, settings=settings):
                return
        raise AssertionError("jobs did not drain")

    def status(self, case):
        with connect(self.w.db_url) as conn:
            return conn.execute("select status from cases where id = %s", (case["id"],)).fetchone()["status"]

    def actions(self, case):
        with connect(self.w.db_url) as conn:
            return conn.execute("select * from actions where case_id = %s order by created_at",
                                (case["id"],)).fetchall()

    def events(self, case, kind=None):
        with connect(self.w.db_url) as conn:
            q = "select * from events where case_id = %s"
            args = [case["id"]]
            if kind:
                q += " and kind = %s"
                args.append(kind)
            return conn.execute(q + " order by id", args).fetchall()
