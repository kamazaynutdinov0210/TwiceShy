"""Worker process: claims jobs and drives cases and actions. Started by twiceshy.supervisor.
Usage: python -m twiceshy.worker"""
import os
import random
import signal
import socket
import sys
import time
import traceback
import uuid

import psycopg

from . import audit, events, jobs, logs, models, pipeline, switches
from .config import ConfigError, Settings, env_float, env_int, load_settings
from .db import connect
from .executor import Executor, Hooks, Outcome, SimulatedCrash
from .providers.faults import FaultyProvider
from .providers.outbox import HttpOutboxProvider, OutboxProvider
from .providers.sim import SimRefundProvider

HEARTBEAT_SECONDS = 5
SWEEP_SECONDS = 10
HOUSEKEEPING_SECONDS = 600
IDLE_SLEEP_SECONDS = 0.5
VISITOR_SANDBOX_TTL_HOURS = 24
log = logs.setup("twiceshy.worker")
_stop = False

# Outcomes after which the job is finished. 'busy' is finished too: another worker holds the lease,
# and if it dies, the sweeper enqueues a reconcile job once the lease expires.
_DONE = {"succeeded", "failed", "rejected", "awaiting_human", "awaiting_approval", "proposed",
         "busy", "stale", "noop"}

# Outcomes that mean the executor is finished with the action for now: run the case follow-up.
_SETTLED = {"succeeded", "failed", "rejected", "awaiting_human"}


def process_one(db_url: str, worker_id: str, executor: Executor, *, sandbox_id=None,
                llm=None, settings: pipeline.PipelineSettings | None = None,
                visitor_only: bool = False) -> bool:
    """Claim and process one job. Returns False if there was nothing to do."""
    job = jobs.claim(db_url, worker_id, lease_seconds=executor.lease_seconds, sandbox_id=sandbox_id,
                     visitor_only=visitor_only)
    if job is None:
        return False
    try:
        if job["kind"] in ("execute_action", "reconcile") and job["action_id"]:
            out = executor.run(job["action_id"])
            if out.status in _SETTLED:
                pipeline.after_action(db_url, job["action_id"])
        elif job["kind"] == "run_case" and job["case_id"]:
            status = pipeline.run_case(db_url, job["case_id"], llm, settings)
            out = Outcome("noop", detail=f"case {status}")
        else:
            out = Outcome("noop", detail=f"{job['kind']} has nothing to run")
    except SimulatedCrash:
        raise  # the worker "dies": the job lease expires and the job is delivered again
    except Exception as e:
        delay = min(30, 2 ** job["attempts"])
        error = f"{type(e).__name__}: {e}"[:500]
        row = jobs.retry(db_url, job, worker_id, delay_seconds=delay, error=error, counts_as_failure=True)
        log.error(logs.kv("job_failed", job=job["id"], kind=job["kind"], case=job["case_id"],
                          action=job["action_id"], error=type(e).__name__))
        traceback.print_exc()
        _log_job_failure(db_url, job, worker_id, error, delay, dead=row is not None and row["status"] == "dead")
        _give_up_if_dead(db_url, row)
        return True
    log.info(logs.kv("job_done", job=job["id"], kind=job["kind"], case=job["case_id"],
                     action=job["action_id"], outcome=out.status))
    if out.status == "retry_later":
        jobs.retry(db_url, job, worker_id, delay_seconds=out.delay, error=out.detail or None,
                   counts_as_failure=False)
    elif out.status in _DONE:
        jobs.complete(db_url, job, worker_id, note=f"{out.status}: {out.detail}" if out.detail else out.status)
    else:  # step_limit or anything unexpected: try again later, bounded by max_attempts
        _give_up_if_dead(db_url, jobs.retry(db_url, job, worker_id, delay_seconds=5, error=out.status,
                                            counts_as_failure=True))
    return True


def _log_job_failure(db_url: str, job, worker_id: str, error: str, delay: float, *, dead: bool) -> None:
    """Put a failed job on the case timeline. Best effort: the database may be what failed."""
    if dead:
        detail = {"reason": "the job raised an error and has failed too often: it is not tried again"}
    else:
        detail = {"retry_in_s": delay,
                  "reason": "the job raised an error, so what it had not saved yet was rolled back; "
                            "it goes back to the queue"}
    try:
        with connect(db_url) as conn:
            events.log(conn, sandbox_id=job["sandbox_id"], case_id=job["case_id"], action_id=job["action_id"],
                       kind="job", actor=f"worker:{worker_id}",
                       detail={"job": job["kind"], "attempt": job["attempts"], "error": error, **detail})
    except Exception:
        log.warning(logs.kv("job_failure_not_logged", job=job["id"]))


def _give_up_if_dead(db_url: str, row) -> None:
    if row is not None and row["status"] == "dead":
        log.error(logs.kv("job_dead", job=row["id"], kind=row["kind"], case=row["case_id"],
                          action=row["action_id"], attempts=row["attempts"]))
        pipeline.handle_dead_job(db_url, row)


def sweep_all(db_url: str, *, visitor_only: bool = True, executor: Executor | None = None,
              audit_after_seconds: float = 60) -> dict:
    """The periodic safety net, in order: bury poison jobs and hand their work to a person, then
    re-create jobs for actions that lost theirs, then hand stuck cases to a person, then audit
    actions that succeeded a while ago for duplicates (needs the executor's providers)."""
    with connect(db_url) as conn:
        dead = jobs.bury_poison(conn, visitor_only=visitor_only)
    for row in dead:
        _give_up_if_dead(db_url, row)
    with connect(db_url) as conn:
        n = jobs.sweep(conn, visitor_only=visitor_only)
        stuck = pipeline.sweep_stuck_cases(conn)
    audited = []
    if executor is not None:
        audited = audit.audit_due(db_url, executor.providers, timeout=executor.provider_timeout,
                                  min_age_seconds=audit_after_seconds, visitor_only=visitor_only)
    return {"poison_jobs": len(dead), "jobs_enqueued": n, "stuck_cases": stuck, "audited": len(audited),
            "audit_problems": sum(1 for a in audited if a["provider_records"] not in (1, None))}


def build_providers(settings: Settings) -> dict:
    """Real providers wrapped in the per-visitor Break-it switches."""
    db = settings.database_url
    if settings.payments_provider == "stripe":
        from .providers.stripe import StripeRefundProvider
        refunds = StripeRefundProvider(settings.stripe_secret_key)
    else:
        refunds = SimRefundProvider(db)
    outbox_url = os.environ.get("OUTBOX_URL")
    if outbox_url:
        messages = HttpOutboxProvider(outbox_url, os.environ.get("OUTBOX_TOKEN", ""))
    else:
        messages = OutboxProvider(db)
    faults = switches.SandboxFaults(db)
    # Break-it 'refund request arrives late': the held request lands this many seconds later.
    late = env_float("LATE_REPLY_SECONDS", 8)
    return {"refund": FaultyProvider(refunds, faults, late_after=late),
            "message": FaultyProvider(messages, faults, late_after=late)}


def _kill_hook(db_url: str, worker_id: str, key: str, when: str):
    """Break-it kill switches: this process really exits (137). The fired switch and the reason are
    committed first."""
    def hook(action):
        if switches.fire_now(db_url, action["sandbox_id"], key, case_id=action["case_id"], action_id=action["id"],
                             effect=f"worker process {os.getpid()} killed (exit 137) {when}"):
            with connect(db_url) as conn:
                conn.execute("update worker_heartbeats set exit_reason = 'killed by Break-it switch'"
                             " where worker_id = %s", (worker_id,))
            log.warning(logs.kv("worker_killed_by_switch", switch=key, action=action["id"], case=action["case_id"]))
            sys.stdout.flush()
            os._exit(137)
    return hook


def kill_switch_hook(db_url: str, worker_id: str):
    """Break-it 'kill worker mid-action': after the provider call, before the result is saved."""
    return _kill_hook(db_url, worker_id, "kill_worker", "after the provider call, before it saved the result")


def _slow_hook(db_url: str, worker_id: str, lease_seconds: float):
    """Break-it 'slow worker': after the provider call, stall until another worker has moved the action
    on (its lease ran out), then go on to save the old result, which the executor then discards."""
    def hook(action):
        if not switches.fire_now(db_url, action["sandbox_id"], "slow_worker", case_id=action["case_id"],
                                 action_id=action["id"],
                                 effect=f"worker {worker_id} stalls after the provider call until its lease "
                                        "runs out and another worker takes the action over"):
            return
        deadline = time.monotonic() + lease_seconds + 30
        while time.monotonic() < deadline:
            time.sleep(0.25)
            with connect(db_url) as conn:
                a = conn.execute("select state, lease_owner from actions where id = %s", (action["id"],)).fetchone()
            if a is None or a["state"] != "executing" or a["lease_owner"] != worker_id:
                return
    return hook


def _db_blip_hooks(db_url: str):
    """Break-it 'database blip before the save': the save transaction fails and is rolled back. The shot is
    used, and logged, right after the provider call: inside the save transaction, a second connection writing
    an event about the action would wait for that transaction's lock on it."""
    pending: set = set()

    def use_shot(action):
        if switches.fire_now(db_url, action["sandbox_id"], "db_blip", case_id=action["case_id"],
                             action_id=action["id"],
                             effect="the database connection drops while the provider's result is saved; "
                                    "the save is rolled back"):
            pending.add(action["id"])

    def blip(action):
        if action["id"] in pending:
            pending.discard(action["id"])
            raise psycopg.OperationalError("injected: the database connection dropped before the result was saved")
    return use_shot, blip


def _all(*hooks):
    def hook(action):
        for h in hooks:
            h(action)
    return hook


def break_it_hooks(db_url: str, worker_id: str, *, lease_seconds: float | None = None) -> Hooks:
    """Every Break-it switch that acts inside the executor, at its hook point (executor.Hooks)."""
    lease = env_float("WORKER_LEASE_SECONDS", 20) if lease_seconds is None else lease_seconds
    use_blip_shot, blip = _db_blip_hooks(db_url)
    return Hooks({
        "before_provider_call": _kill_hook(db_url, worker_id, "kill_before_call",
                                           "after it saved 'executing', before the provider call"),
        "after_provider_call": _all(kill_switch_hook(db_url, worker_id), _slow_hook(db_url, worker_id, lease),
                                    use_blip_shot),
        "before_save_result": blip,
    })


def build_executor(db_url: str, worker_id: str, providers: dict | None = None,
                   hooks: Hooks | None = None) -> Executor:
    if providers is None:
        providers = {"refund": SimRefundProvider(db_url), "message": OutboxProvider(db_url)}
    timeout = env_float("PROVIDER_TIMEOUT_SECONDS", 5)
    return Executor(db_url, providers, worker_id=worker_id,
                    lease_seconds=env_float("WORKER_LEASE_SECONDS", 20), provider_timeout=timeout,
                    settle_seconds=env_float("SETTLE_SECONDS", timeout), hooks=hooks)


def _handle_stop(signum, frame):
    global _stop
    _stop = True


def _parent_gone() -> bool:
    ppid = int(os.environ.get("TWICESHY_SUPERVISOR_PID") or 0)
    if not ppid:
        return False
    from .supervisor import pid_alive
    return not pid_alive(ppid)


def housekeeping(conn) -> None:
    """Drop idle visitor sandboxes and old heartbeat rows."""
    old = conn.execute("""select id from sandboxes where kind = 'visitor'
                          and last_seen_at < now() - make_interval(hours => %s)""",
                       (VISITOR_SANDBOX_TTL_HOURS,)).fetchall()
    for r in old:
        with conn.transaction():
            conn.execute("set local twiceshy.allow_purge = 'on'")
            conn.execute("delete from sandboxes where id = %s", (r["id"],))
    conn.execute("delete from worker_heartbeats where last_beat_at < now() - interval '1 day'")
    conn.execute("delete from rate_limits where window_start < now() - interval '1 day'")
    if old:
        log.info(logs.kv("housekeeping", purged_sandboxes=len(old)))


def main() -> None:
    try:
        settings = load_settings()
        llm, info = models.build(settings)
    except ConfigError as e:
        log.error(logs.kv("config_error", error=str(e)))
        sys.exit(2)
    db_url = settings.database_url
    worker_id = f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:6]}"
    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)
    executor = build_executor(db_url, worker_id, build_providers(settings), break_it_hooks(db_url, worker_id))
    llm = models.FaultyLLM(llm, db_url)
    pipe_settings = pipeline.PipelineSettings.from_env()
    audit_after = env_float("AUDIT_AFTER_SECONDS", 60)
    log.info(logs.kv("worker_starting", worker=worker_id, pid=os.getpid(), model=info.provider,
                     payments=settings.payments_provider))
    with connect(db_url) as conn:
        conn.execute("insert into worker_heartbeats (worker_id, pid, host) values (%s, %s, %s)",
                     (worker_id, os.getpid(), socket.gethostname()))
    last_beat = last_sweep = 0.0
    last_house = time.monotonic() - HOUSEKEEPING_SECONDS + 30
    while not _stop:
        now = time.monotonic()
        try:
            if now - last_beat >= HEARTBEAT_SECONDS:
                if _parent_gone():
                    log.warning(logs.kv("supervisor_gone", worker=worker_id))
                    break
                with connect(db_url) as conn:
                    conn.execute("update worker_heartbeats set last_beat_at = now() where worker_id = %s",
                                 (worker_id,))
                last_beat = now
            if now - last_sweep >= SWEEP_SECONDS:
                swept = sweep_all(db_url, visitor_only=True, executor=executor,
                                  audit_after_seconds=audit_after)
                if any(swept.values()):
                    log.info(logs.kv("sweeper", **swept))
                last_sweep = now
            if now - last_house >= HOUSEKEEPING_SECONDS:
                with connect(db_url) as conn:
                    housekeeping(conn)
                last_house = now
            if not process_one(db_url, worker_id, executor, llm=llm, settings=pipe_settings,
                               visitor_only=True):
                time.sleep(IDLE_SLEEP_SECONDS + random.uniform(0, 0.2))
        except Exception as e:
            log.error(logs.kv("worker_loop_error", error=type(e).__name__))
            traceback.print_exc()
            time.sleep(2)  # database blip: back off, keep the process alive
    with connect(db_url) as conn:
        conn.execute("update worker_heartbeats set exit_reason = 'stopped' where worker_id = %s", (worker_id,))
    log.info(logs.kv("worker_stopped", worker=worker_id))


if __name__ == "__main__":
    main()
