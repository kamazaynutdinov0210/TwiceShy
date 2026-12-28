"""Postgres job queue. Duplicate jobs are allowed: actions, not jobs, carry the no-duplicate guarantee."""
from . import switches
from .db import connect

_VISITOR_ONLY = "exists (select 1 from sandboxes s where s.id = {t}.sandbox_id and s.kind = 'visitor')"


def enqueue(conn, sandbox_id, kind: str, *, action_id=None, case_id=None, delay_seconds: float = 0):
    copies = 1
    if kind == "execute_action" and switches.fire(
            conn, sandbox_id, "duplicate_job", case_id=case_id, action_id=action_id,
            effect="the same execute job was put in the queue twice"):
        copies = 2  # Break-it: deliver the job twice
    job = None
    for _ in range(copies):
        job = conn.execute(
            """insert into jobs (sandbox_id, kind, action_id, case_id, run_at)
               values (%s, %s, %s, %s, clock_timestamp() + make_interval(secs => %s)) returning *""",
            (sandbox_id, kind, action_id, case_id, delay_seconds)).fetchone()
    return job


def claim(db_url: str, worker_id: str, *, lease_seconds: float, sandbox_id=None, visitor_only: bool = False):
    """Take one due job (or one whose worker's lease expired). SKIP LOCKED: two workers never get
    the same job at the same moment. The live worker takes visitor jobs only: tests and scoreboard
    runs drive their own sandboxes. A job whose worker died max_attempts times is not taken again:
    it is a poison job, and bury_poison hands it to a person."""
    with connect(db_url) as conn:
        return conn.execute(
            f"""update jobs set status = 'running', lease_owner = %s,
                      lease_expires_at = clock_timestamp() + make_interval(secs => %s),
                      attempts = attempts + 1
               where id = (
                   select id from jobs
                   where ((status = 'queued' and run_at <= clock_timestamp())
                          or (status = 'running' and lease_expires_at < clock_timestamp()
                              and attempts < max_attempts))
                     and (%s::uuid is null or sandbox_id = %s::uuid)
                     and (not %s or {_VISITOR_ONLY.format(t='jobs')})
                   order by run_at, id
                   for update skip locked
                   limit 1)
               returning *""",
            (worker_id, lease_seconds, sandbox_id, sandbox_id, visitor_only)).fetchone()


def complete(db_url: str, job, worker_id: str, note: str | None = None) -> None:
    with connect(db_url) as conn:
        conn.execute("""update jobs set status = 'done', lease_owner = null, lease_expires_at = null,
                               last_error = %s
                        where id = %s and lease_owner = %s""", (note, job["id"], worker_id))


def retry(db_url: str, job, worker_id: str, *, delay_seconds: float, error: str | None,
          counts_as_failure: bool):
    """Requeue with a delay. Failures count towards max_attempts, then the job is dead.
    A plain 'try later' (rate limit, settle wait) does not use up attempts.
    Returns the updated job (status 'queued' or 'dead'), or None if this worker lost the lease."""
    with connect(db_url) as conn:
        return conn.execute(
            """update jobs set
                   status = case when %s and attempts >= max_attempts then 'dead' else 'queued' end,
                   attempts = case when %s then attempts else greatest(attempts - 1, 0) end,
                   run_at = clock_timestamp() + make_interval(secs => %s),
                   lease_owner = null, lease_expires_at = null, last_error = %s
               where id = %s and lease_owner = %s
               returning *""",
            (counts_as_failure, counts_as_failure, delay_seconds, error, job["id"], worker_id)).fetchone()


def bury_poison(conn, *, sandbox_id=None, visitor_only: bool = False) -> list[dict]:
    """Jobs whose worker died every time (max_attempts deliveries, never finished) become dead.
    Without this, a job that crashes its worker would be delivered again forever. Returns the
    buried jobs: the caller hands their action or case to a person (pipeline.handle_dead_job)."""
    return conn.execute(
        f"""update jobs set status = 'dead', lease_owner = null, lease_expires_at = null,
                   last_error = 'delivered ' || attempts || ' times and never finished: '
                                || 'its worker stopped each time'
           where status = 'running' and lease_expires_at < clock_timestamp()
             and attempts >= max_attempts
             and (%s::uuid is null or sandbox_id = %s::uuid)
             and (not %s or {_VISITOR_ONLY.format(t='jobs')})
           returning *""", (sandbox_id, sandbox_id, visitor_only)).fetchall()


def sweep(conn, *, sandbox_id=None, visitor_only: bool = False) -> int:
    """Safety net: make sure every action that needs work has a job. Covers a lost enqueue and a
    worker that died mid-action (its lease expires, a reconcile job picks it up)."""
    rows = conn.execute(
        f"""insert into jobs (sandbox_id, kind, action_id)
           select a.sandbox_id, case when a.state = 'ready' then 'execute_action' else 'reconcile' end, a.id
           from actions a
           where (a.state in ('ready', 'unknown')
                  or (a.state = 'executing' and a.lease_expires_at < clock_timestamp()))
             and (%s::uuid is null or a.sandbox_id = %s::uuid)
             and (not %s or {_VISITOR_ONLY.format(t='a')})
             and not exists (select 1 from jobs j where j.action_id = a.id
                             and j.status in ('queued', 'running'))
           returning id""", (sandbox_id, sandbox_id, visitor_only)).fetchall()
    return len(rows)
