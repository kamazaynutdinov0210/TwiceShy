"""Proposing actions and moving them between states. Every change writes an event in the same transaction."""
from psycopg.types.json import Jsonb

from . import events, states
from .intent import intent_key

# Columns a transition may set besides state. Anything else is immutable (DB trigger agrees).
_SETTABLE = {"lease_owner", "lease_expires_at", "provider_ref", "last_error", "approved_by",
             "requires_approval"}


def _propose(conn, case, *, type_: str, amount_minor, currency, payload: dict, actor: str):
    key = intent_key(shop_id=case["shop_id"], order_id=case["order_id"], action_type=type_,
                     amount_minor=amount_minor, currency=currency, case_id=case["id"])
    with conn.transaction():
        row = conn.execute(
            """insert into actions (sandbox_id, case_id, order_id, type, amount_minor, currency,
                                    payload, intent_key)
               values (%s, %s, %s, %s, %s, %s, %s, %s)
               on conflict do nothing
               returning *""",
            (case["sandbox_id"], case["id"], case["order_id"], type_, amount_minor,
             currency, Jsonb(payload), key)).fetchone()
        if row is None:
            # Same intent (unique intent_key), or this case already has an action of this type
            # (one refund / one message per case). Either way: return what exists, create nothing.
            existing = conn.execute(
                "select * from actions where intent_key = %s or (case_id = %s and type = %s)"
                " order by (intent_key = %s) desc limit 1",
                (key, case["id"], type_, key)).fetchone()
            return existing, False
        events.log(conn, sandbox_id=row["sandbox_id"], case_id=row["case_id"], action_id=row["id"],
                   kind="state", actor=actor, to_state="proposed",
                   detail={"type": type_, "amount_minor": amount_minor, "currency": currency,
                           "intent_key": key})
    return row, True


def propose_refund(conn, case, amount_minor: int, *, actor: str):
    pay = conn.execute(
        """select p.provider_payment_id, p.currency from payments p
           where p.sandbox_id = %s and p.order_id = %s order by p.captured_at limit 1""",
        (case["sandbox_id"], case["order_id"])).fetchone()
    if pay is None:
        raise ValueError(f"order {case['order_id']} has no payment")
    return _propose(conn, case, type_="refund", amount_minor=int(amount_minor),
                    currency=pay["currency"], payload={"payment_ref": pay["provider_payment_id"]},
                    actor=actor)


def propose_message(conn, case, *, to: str, subject: str, body: str, actor: str):
    return _propose(conn, case, type_="message", amount_minor=None, currency=None,
                    payload={"to": to, "subject": subject, "body": body}, actor=actor)


def transition(conn, action_id, to_state: str, *, actor: str, from_states: tuple[str, ...],
               detail: dict | None = None, fields: dict | None = None,
               lease_owner: str | None = None, lease_seconds: float | None = None,
               attempt_increment: bool = False):
    """Conditional state change. Returns the new row, or None if the action was not in from_states
    (or not leased by lease_owner): someone else got there first. Caller owns the transaction.
    lease_seconds sets a fresh lease measured on the database clock."""
    for f in from_states:
        states.check(f, to_state)
    fields = dict(fields or {})
    bad = set(fields) - _SETTABLE
    if bad:
        raise ValueError(f"not settable: {bad}")
    sets = ["state = %s"] + [f"{k} = %s" for k in fields]
    args: list = [to_state, *fields.values()]
    if lease_seconds is not None:
        sets.append("lease_expires_at = clock_timestamp() + make_interval(secs => %s)")
        args.append(lease_seconds)
    if attempt_increment:
        sets.append("attempts = attempts + 1")
    # Lock the row first so old_state is exactly the state we changed from.
    sql = (f"update actions a set {', '.join(sets)}"
           " from (select id, state as old_state from actions where id = %s for update) o"
           " where a.id = o.id and a.state = any(%s)")
    args += [action_id, list(from_states)]
    if lease_owner is not None:
        sql += " and a.lease_owner = %s"
        args.append(lease_owner)
    row = conn.execute(sql + " returning a.*, o.old_state", args).fetchone()
    if row is None:
        return None
    old_state = row.pop("old_state")
    events.log(conn, sandbox_id=row["sandbox_id"], case_id=row["case_id"], action_id=row["id"],
               kind="state", actor=actor, from_state=old_state, to_state=to_state, detail=detail)
    return row


def resolve(conn, action_id, to_state: str, *, by: str, detail: dict | None = None,
            fields: dict | None = None):
    """A person settles an action that waits for them: awaiting_human -> succeeded or failed. The only
    way out of awaiting_human. Sets the transaction-local flag the database guard asks for (migration
    009), so the caller must own the transaction. Returns the new row, or None if the action no longer
    waits for a person."""
    if to_state not in ("succeeded", "failed"):
        raise states.IllegalTransition(f"a person may resolve an action only as succeeded or failed, not {to_state}")
    conn.execute("select set_config('twiceshy.resolved_by', %s, true)", (by,))
    return transition(conn, action_id, to_state, actor=by, from_states=("awaiting_human",),
                      detail=detail, fields=fields)


def _simple(conn, action_id, to_state, from_states, actor, detail=None, fields=None):
    with conn.transaction():
        row = transition(conn, action_id, to_state, actor=actor, from_states=from_states,
                         detail=detail, fields=fields)
    if row is None:
        raise states.IllegalTransition(f"action {action_id} not in {from_states}")
    return row


def mark_ready(conn, action_id, *, actor: str, detail: dict | None = None):
    return _simple(conn, action_id, "ready", ("proposed",), actor, detail)


def require_approval(conn, action_id, *, actor: str, reason: str):
    return _simple(conn, action_id, "awaiting_approval", ("proposed",), actor, {"reason": reason},
                   {"requires_approval": True})


def approve(conn, action_id, *, by: str):
    return _simple(conn, action_id, "ready", ("awaiting_approval",), by, None, {"approved_by": by})


def reject(conn, action_id, *, by: str, reason: str):
    return _simple(conn, action_id, "rejected", ("proposed", "awaiting_approval"), by,
                   {"reason": reason})
