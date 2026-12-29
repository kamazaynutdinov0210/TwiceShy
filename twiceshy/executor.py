"""The deterministic executor: the only code that changes anything outside our own database.

Rules it enforces (see docs/PLAN.md):
  * `executing` is committed BEFORE the provider is called;
  * one worker per action: a row lock to claim, then a lease that expires;
  * an unknown result is never retried blindly: ask the provider first (reconcile);
  * found, with the amount we asked for -> succeeded; confirmed absent -> retry with the same idempotency
    key; can't tell, or found but not matching -> human;
  * refund ceiling re-checked at execution time, under a lock on the order;
  * every call has a timeout; retries are limited, with backoff.
"""
import os
import random
import time
from dataclasses import dataclass

from . import events, states
from .actions import transition
from .db import connect
from .providers.base import (ActionRequest, ProviderMismatch, ProviderRateLimited, ProviderRejected,
                             ProviderUnknown)


class SimulatedCrash(BaseException):
    """Raised by a crash hook. BaseException so no `except Exception` can swallow it."""


class Hooks:
    """Named points inside the executor. A hook is 'crash' (raise SimulatedCrash once),
    'exit' (kill the process for real, used by the Break-it screen) or a callable(action)."""

    POINTS = ("before_provider_call", "after_provider_call", "before_save_result")

    def __init__(self, hooks: dict | None = None):
        self.hooks = dict(hooks or {})
        unknown = set(self.hooks) - set(self.POINTS)
        if unknown:
            raise ValueError(f"unknown hook points: {unknown}")

    def hit(self, name: str, action) -> None:
        h = self.hooks.get(name)
        if h is None:
            return
        if h == "crash":
            self.hooks.pop(name)
            raise SimulatedCrash(name)
        if h == "exit":
            os._exit(137)
        h(action)


@dataclass(frozen=True)
class Outcome:
    # succeeded | failed | rejected | awaiting_human | awaiting_approval | proposed |
    # busy | retry_later | stale | step_limit | noop | unknown (internal: keep going)
    status: str
    delay: float = 0.0
    detail: str = ""


class Executor:
    def __init__(self, db_url: str, providers: dict, *, worker_id: str,
                 lease_seconds: float = 60, provider_timeout: float = 10,
                 settle_seconds: float | None = None, max_attempts: int = 3,
                 lookup_retries: int = 2, backoff_base: float = 1.0, backoff_cap: float = 30,
                 max_steps: int = 6, hooks: Hooks | None = None):
        if lease_seconds <= 2 * provider_timeout:
            raise ValueError("lease must outlive a provider call (lease > 2 x timeout)")
        self.db_url = db_url
        self.providers = providers
        self.worker_id = worker_id
        self.actor = f"executor:{worker_id}"
        self.lease_seconds = lease_seconds
        self.provider_timeout = provider_timeout
        # Before asking "did it happen?", wait long enough for an in-flight request to land.
        self.settle_seconds = provider_timeout if settle_seconds is None else settle_seconds
        self.max_attempts = max_attempts
        self.lookup_retries = lookup_retries
        self.backoff_base = backoff_base
        self.backoff_cap = backoff_cap
        self.max_steps = max_steps
        self.hooks = hooks or Hooks()

    # ------------------------------------------------------------------ public

    def run(self, action_id) -> Outcome:
        """Drive one action as far as it can go now. Safe to call any number of times, from any
        number of workers, at any moment."""
        for _ in range(self.max_steps):
            step, action, outcome = self._claim(action_id)
            if step == "execute":
                outcome = self._execute(action)
            elif step == "reconcile":
                outcome = self._reconcile(action)
            if outcome.status != "unknown":
                return outcome
        return Outcome("step_limit")

    # ------------------------------------------------------------------ steps

    def _claim(self, action_id):
        with connect(self.db_url) as conn, conn.transaction():
            conn.execute("set local lock_timeout = '5s'")
            a = conn.execute("select *, clock_timestamp() as db_now from actions where id = %s for update",
                             (action_id,)).fetchone()
            if a is None:
                return "done", None, Outcome("noop", detail="no such action")
            db_now = a.pop("db_now")
            st = a["state"]

            if st == "ready":
                if a["attempts"] >= self.max_attempts:
                    transition(conn, a["id"], "awaiting_human", actor=self.actor, from_states=("ready",),
                               detail={"reason": "retry budget exhausted", "attempts": a["attempts"]})
                    return "done", None, Outcome("awaiting_human", detail="retry budget exhausted")
                if a["type"] == "refund":
                    reason = self._ceiling_violation(conn, a)
                    if reason:
                        transition(conn, a["id"], "rejected", actor=self.actor, from_states=("ready",),
                                   detail={"reason": reason})
                        return "done", None, Outcome("rejected", detail=reason)
                row = transition(conn, a["id"], "executing", actor=self.actor, from_states=("ready",),
                                 fields={"lease_owner": self.worker_id},
                                 lease_seconds=self.lease_seconds, attempt_increment=True,
                                 detail={"attempt": a["attempts"] + 1})
                return "execute", row, None  # committed on leaving this block: BEFORE the provider call

            if st == "executing":
                if a["lease_expires_at"] is not None and a["lease_expires_at"] > db_now:
                    return "done", None, Outcome("busy", detail=f"leased by {a['lease_owner']}")
                row = transition(conn, a["id"], "unknown", actor=self.actor, from_states=("executing",),
                                 fields={"lease_owner": None, "lease_expires_at": None},
                                 detail={"reason": "lease expired: the previous worker may or may not "
                                                   "have reached the provider",
                                         "previous_owner": a["lease_owner"]})
                return "reconcile", row, None

            if st == "unknown":
                waited = (db_now - a["updated_at"]).total_seconds()
                if waited < self.settle_seconds:
                    return "done", None, Outcome("retry_later", delay=self.settle_seconds - waited,
                                                 detail="letting in-flight requests settle")
                return "reconcile", a, None

            return "done", None, Outcome(st if st in states.TRANSITIONS else "noop")

    def _execute(self, action) -> Outcome:
        provider = self.providers[action["type"]]
        req = self._request(action)
        self.hooks.hit("before_provider_call", action)
        try:
            ref = provider.execute(req, self.provider_timeout)
        except ProviderRateLimited as e:
            delay = e.retry_after if e.retry_after is not None else self._backoff(action["attempts"])
            return self._finish(action, "ready", Outcome("retry_later", delay=delay, detail=str(e)),
                                error=str(e), detail={"result": "rate_limited", "error": str(e),
                                                      "retry_in_s": round(delay, 2)})
        except ProviderRejected as e:
            return self._finish(action, "failed", Outcome("failed", detail=str(e)), error=str(e),
                                detail={"result": "rejected_by_provider", "error": str(e)})
        except ProviderUnknown as e:
            return self._finish(action, "unknown", Outcome("unknown", detail=str(e)), error=str(e),
                                detail={"result": "unknown", "error": str(e)})
        except Exception as e:  # unclassified: we cannot know whether it happened, so treat as unknown
            err = f"{type(e).__name__}: {e}"
            return self._finish(action, "unknown", Outcome("unknown", detail=err), error=err,
                                detail={"result": "unknown", "error": err})
        self.hooks.hit("after_provider_call", action)
        return self._finish(action, "succeeded", Outcome("succeeded"), ref=ref,
                            detail={"result": "succeeded", "provider_ref": ref})

    def _finish(self, action, to_state: str, outcome: Outcome, *, error: str | None = None,
                ref: str | None = None, detail: dict | None = None) -> Outcome:
        fields = {"lease_owner": None, "lease_expires_at": None, "last_error": error}
        if ref:
            fields["provider_ref"] = ref
        with connect(self.db_url) as conn, conn.transaction():
            row = transition(conn, action["id"], to_state, actor=self.actor, from_states=("executing",),
                             lease_owner=self.worker_id, fields=fields, detail=detail)
            if row is None:
                # We lost the lease while waiting on the provider; another worker owns the truth now.
                events.log(conn, sandbox_id=action["sandbox_id"], case_id=action["case_id"],
                           action_id=action["id"], kind="stale", actor=self.actor,
                           detail={"discarded_result": to_state, "provider_ref": ref,
                                   "reason": "lease lost; result discarded, reconciliation owns it"})
                return Outcome("stale", detail=f"discarded {to_state}")
            self.hooks.hit("before_save_result", action)  # a crash here rolls the save back
        return outcome

    def _reconcile(self, action) -> Outcome:
        provider = self.providers[action["type"]]
        req = self._request(action)
        ref, answered, error = None, False, None
        reason = "provider could not say whether it happened; not retrying blindly"
        for i in range(self.lookup_retries + 1):
            try:
                ref, answered = provider.lookup(req, self.provider_timeout), True
                break
            except ProviderMismatch as e:     # asking again would give the same answer
                error = f"{type(e).__name__}: {e}"
                reason = "the provider holds a record for this action that does not match it; not sending again"
                break
            except Exception as e:
                error = f"{type(e).__name__}: {e}"
                if i < self.lookup_retries:
                    time.sleep(self._backoff(i + 1))
        if not answered:
            with connect(self.db_url) as conn, conn.transaction():
                row = transition(conn, action["id"], "awaiting_human", actor="reconciler",
                                 from_states=("unknown",), fields={"last_error": error},
                                 detail={"reconciled": "cannot_tell", "reason": reason, "error": error})
            return Outcome("awaiting_human", detail=error) if row else Outcome("unknown")

        with connect(self.db_url) as conn, conn.transaction():
            if ref:
                row = transition(conn, action["id"], "succeeded", actor="reconciler",
                                 from_states=("unknown",),
                                 fields={"provider_ref": ref, "last_error": None},
                                 detail={"reconciled": "found", "provider_ref": ref})
                return Outcome("succeeded", detail="found at provider") if row else Outcome("unknown")
            transition(conn, action["id"], "ready", actor="reconciler", from_states=("unknown",),
                       detail={"reconciled": "confirmed_absent",
                               "reason": "provider has no record; retrying with the same idempotency key"})
            return Outcome("unknown")  # loop on: the next claim executes it

    # ------------------------------------------------------------------ helpers

    def _ceiling_violation(self, conn, a) -> str | None:
        """Refund ceiling at execution time: paid minus refunds that may already have happened.
        Locks the order row, so two cases for the same order are checked one after the other."""
        o = conn.execute(
            """select o.id, (select coalesce(sum(p.amount_minor), 0)::bigint from payments p
                             where p.sandbox_id = o.sandbox_id and p.order_id = o.id) as paid
               from orders o where o.sandbox_id = %s and o.id = %s for update of o""",
            (a["sandbox_id"], a["order_id"])).fetchone()
        if o is None:
            return f"order {a['order_id']} not found"
        committed = conn.execute(
            """select coalesce(sum(amount_minor), 0)::bigint as s from actions
               where sandbox_id = %s and order_id = %s and type = 'refund' and id <> %s
                 and state = any(%s)""",
            (a["sandbox_id"], a["order_id"], a["id"], list(states.MONEY_AT_RISK))).fetchone()["s"]
        refundable = o["paid"] - committed
        if a["amount_minor"] > refundable:
            return (f"refund {a['amount_minor']} exceeds refundable {refundable} "
                    f"(paid {o['paid']}, already refunded or in flight {committed})")
        return None

    def _request(self, a) -> ActionRequest:
        return ActionRequest.from_action(a)

    def _backoff(self, attempt: int) -> float:
        raw = min(self.backoff_cap, self.backoff_base * (2 ** max(attempt - 1, 0)))
        return raw * random.uniform(0.5, 1.0)
