"""Simulated payment provider with Stripe-like refund semantics (see migration 004).
Persistent in Postgres, so it survives worker restarts exactly like a real provider would."""
import secrets

import psycopg
from psycopg.types.json import Jsonb

from ..db import connect
from .base import ActionRequest, ProviderRejected, ProviderUnavailable, ProviderUnknown


def _timeout(conn, timeout: float):
    conn.execute("select set_config('statement_timeout', %s, true)", (str(int(timeout * 1000)),))


class SimRefundProvider:
    name = "sim"

    def __init__(self, db_url: str):
        self.db_url = db_url

    def execute(self, req: ActionRequest, timeout: float) -> str:
        charge_id = req.payload["payment_ref"]
        try:
            with connect(self.db_url) as conn, conn.transaction():
                _timeout(conn, timeout)
                charge = conn.execute(
                    "select * from sim.charges where sandbox_id = %s and id = %s for update",
                    (req.sandbox_id, charge_id)).fetchone()
                if charge is None:
                    raise ProviderRejected(f"no such charge: {charge_id}")
                # Idempotency first: the same key always returns the first result.
                existing = conn.execute(
                    "select * from sim.refunds where sandbox_id = %s and idempotency_key = %s",
                    (req.sandbox_id, req.intent_key)).fetchone()
                if existing:
                    if (existing["charge_id"], existing["amount_minor"]) != (charge_id, req.amount_minor):
                        raise ProviderRejected("idempotency key reused with different parameters")
                    return existing["id"]
                if req.currency != charge["currency"]:
                    raise ProviderRejected("currency does not match charge")
                refunded = conn.execute(
                    "select coalesce(sum(amount_minor), 0)::bigint as s from sim.refunds"
                    " where sandbox_id = %s and charge_id = %s",
                    (req.sandbox_id, charge_id)).fetchone()["s"]
                if refunded + req.amount_minor > charge["amount_minor"]:
                    raise ProviderRejected("refund exceeds the refundable amount of the charge")
                refund_id = "sim_re_" + secrets.token_hex(8)
                conn.execute(
                    """insert into sim.refunds (id, sandbox_id, charge_id, amount_minor, currency,
                                                idempotency_key, metadata)
                       values (%s, %s, %s, %s, %s, %s, %s)""",
                    (refund_id, req.sandbox_id, charge_id, req.amount_minor, req.currency,
                     req.intent_key, Jsonb({"intent_key": req.intent_key, "action_id": str(req.action_id)})))
                return refund_id
        except psycopg.OperationalError as e:  # includes statement timeout, dropped connection
            raise ProviderUnknown(f"sim provider error: {type(e).__name__}") from e

    def lookup(self, req: ActionRequest, timeout: float) -> str | None:
        found = self.records(req, timeout)
        return found[0] if found else None

    def records(self, req: ActionRequest, timeout: float) -> list[str]:
        # Like Stripe: list refunds for the charge, then match metadata.intent_key in our code.
        try:
            with connect(self.db_url) as conn:
                _timeout(conn, timeout)
                rows = conn.execute(
                    "select id, metadata from sim.refunds where sandbox_id = %s and charge_id = %s"
                    " order by created_at",
                    (req.sandbox_id, req.payload["payment_ref"])).fetchall()
        except psycopg.OperationalError as e:
            raise ProviderUnavailable(f"sim lookup failed: {type(e).__name__}") from e
        return [r["id"] for r in rows if r["metadata"].get("intent_key") == req.intent_key]
