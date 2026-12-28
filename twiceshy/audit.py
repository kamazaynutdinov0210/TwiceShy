"""Duplicate audit: after an action succeeds, count what the provider holds for its intent key.

Refunds are protected by the provider's idempotency key, so a refund request that lands late
changes nothing. The outbox has no idempotency key. Before it sends again, the executor waits
(settle window) and searches. A request that lands after that window still sends a second message,
and nothing on our side can stop that without provider support. So it is detected instead. A while
after an action succeeds (AUDIT_AFTER_SECONDS, 60 s by default), the audit lists every provider
record for the intent key. One is right. More than one means the change happened more than once;
none means the provider lost it. Either way the case goes to a person, with the count.

Each action is audited once. A request that lands even later than the audit is not caught."""
from . import events, logs, pipeline
from .db import connect
from .providers.base import ActionRequest

log = logs.setup("twiceshy.audit")

_VISITOR_ONLY = "exists (select 1 from sandboxes s where s.id = actions.sandbox_id and s.kind = 'visitor')"


def audit_due(db_url: str, providers: dict, *, timeout: float, min_age_seconds: float,
              sandbox_id=None, visitor_only: bool = False, limit: int = 10) -> list[dict]:
    """Audit succeeded actions that finished at least min_age_seconds ago and were not audited yet
    (only actions created in the last day). Returns the audited actions with provider_records set:
    None if the provider cannot list records. If the provider cannot answer, the actions are
    released for a later sweep and the round stops (the next ones would fail the same way)."""
    with connect(db_url) as conn:
        due = conn.execute(
            f"""update actions set audited_at = clock_timestamp()
                where id in (select id from actions
                             where state = 'succeeded' and audited_at is null
                               and updated_at < clock_timestamp() - make_interval(secs => %s)
                               and created_at > clock_timestamp() - interval '1 day'
                               and (%s::uuid is null or sandbox_id = %s::uuid)
                               and (not %s or {_VISITOR_ONLY})
                             order by updated_at
                             limit %s
                             for update skip locked)
                returning *""",
            (min_age_seconds, sandbox_id, sandbox_id, visitor_only, limit)).fetchall()
    done = []
    for i, a in enumerate(due):
        lister = getattr(providers.get(a["type"]), "records", None)
        try:
            refs = lister(ActionRequest.from_action(a), timeout) if lister else None
        except Exception as e:  # cannot tell now: release this one and the rest of the round
            log.warning(logs.kv("audit_unavailable", action=a["id"], error=type(e).__name__))
            with connect(db_url) as conn:
                conn.execute("update actions set audited_at = null where id = any(%s)",
                             ([r["id"] for r in due[i:]],))
            break
        n = None if refs is None else len(refs)
        with connect(db_url) as conn, conn.transaction():
            conn.execute("update actions set provider_records = %s where id = %s", (n, a["id"]))
            events.log(conn, sandbox_id=a["sandbox_id"], case_id=a["case_id"], action_id=a["id"],
                       kind="audit", actor="auditor",
                       detail={"provider_records": n, "refs": (refs or [])[:5], "duplicate": bool(n and n > 1)})
        a["provider_records"] = n
        if n is not None and n != 1:
            log.error(logs.kv("audit_problem", action=a["id"], case=a["case_id"], records=n))
            pipeline.flag_audit_problem(db_url, a, n)
        done.append(a)
    return done
