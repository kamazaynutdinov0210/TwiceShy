"""Scoreboard: the same scripted cases, with the same injected faults, through two agents.

  naive     an ordinary retry loop, the way most agent tool calls are written (see naive_handle):
            ask the model (retry up to 3 times on bad output), call the refund tool, retry up to 3
            times on any error with exponential backoff, then send the message the same way. Each
            retry is a new tool call, so it gets a new idempotency key, as an agent framework would
            generate. A job that dies or raises is delivered again (at-least-once queue) and runs
            again; a job that runs past the queue's visibility timeout is delivered to a second worker.
            It was written for this comparison: see docs/SCOREBOARD_METHODOLOGY.md.
  twiceshy  the real pipeline, policy, executor, leases and reconciliation from this repository.

Agent decisions are SCRIPTED (the same hand-written decision for both agents), so the comparison is
about what happens after the decision. Faults and execution are real: real provider code, real
database, real crashes (an exception that kills the job mid-flight) and real concurrent duplicate
jobs. The shortcut: waits are fast-forwarded instead of waited for (lease expiry after a crash or a
stall, and the delay before a failed job is retried).

Every number on the screen is read from scoreboard_results rows written by a run. Nothing is typed in.
Each TwiceShy result also keeps the case's events (trimmed) before its sandbox is purged, so the fault
report (twiceshy/fault_report.py) can say which mechanism handled each fault.

    python -m twiceshy.scoreboard [--cases 36] [--seed 7]"""
import argparse
import dataclasses
import json
import random
import sys
import threading
import time
import uuid
from dataclasses import dataclass

from psycopg.types.json import Jsonb

import psycopg

from . import cases, jobs, pipeline, sandbox, switches
from .db import connect
from .executor import Executor, Hooks, SimulatedCrash
from .llm import ScriptedLLM
from .providers.base import ActionRequest
from .providers.faults import FaultyProvider
from .providers.outbox import OutboxProvider
from .providers.sim import SimRefundProvider

LOCK_KEY = 7_270_001
RUBBISH = "Sure! The refund is approved {amount: lots"


@dataclass(frozen=True)
class Decision:
    order_id: str
    amount: int            # 0 = message only
    suspicious: bool = False

    @property
    def needs_human(self) -> bool:
        return self.suspicious


@dataclass(frozen=True)
class Fault:
    name: str
    title: str
    provider: dict | None = None      # FaultyProvider faults for refunds
    message_provider: dict | None = None
    crash_after_provider: bool = False
    duplicate_delivery: bool = False
    rubbish: int = 0
    crash_before_provider: bool = False
    slow_worker: bool = False
    db_blip_before_save: bool = False
    reviewer_objects: bool = False
    switch: str | None = None         # the Break-it switch (twiceshy.switches) that injects the same fault


# The fault report has one section per entry, in this order: a new entry appears there on its next run.
FAULTS = [
    Fault("none", "No fault"),
    Fault("lose_reply", "Provider reply lost after the refund succeeded", provider={"lose_reply": 1},
          switch="lose_reply"),
    Fault("timeout_before_send", "Request times out before reaching the provider", provider={"timeout_before_send": 1}),
    Fault("rate_limit", "Provider returns 429 twice", provider={"rate_limit": 2}, switch="rate_limit"),
    Fault("crash_after_provider", "Worker dies after the provider call, before saving", crash_after_provider=True,
          switch="kill_worker"),
    Fault("duplicate_delivery", "The same job is delivered twice at the same moment", duplicate_delivery=True,
          switch="duplicate_job"),
    Fault("message_reply_lost", "Outbox reply lost after the message was sent", message_provider={"lose_reply": 1}),
    Fault("model_rubbish", "Model returns rubbish twice", rubbish=2, switch="model_rubbish"),
    Fault("lookup_down", "Reply lost and the provider cannot be queried",
          provider={"lose_reply": 1, "lookup_down": True}, switch="lookup_down"),
    Fault("crash_before_provider", "Worker dies after saving 'executing', before the provider call",
          crash_before_provider=True, switch="kill_before_call"),
    Fault("slow_worker", "Slow worker: it stalls past its lease after the provider call, then saves a stale result",
          slow_worker=True, switch="slow_worker"),
    Fault("db_blip_before_save", "Database connection drops while the provider's result is saved",
          db_blip_before_save=True, switch="db_blip"),
    Fault("reviewer_objects", "The reviewer objects to a refund it would have approved", reviewer_objects=True,
          switch="reviewer_objects"),
    Fault("late_reply", "The refund request reaches the provider late, after the caller gave up waiting",
          provider={"late_reply": 1}, switch="late_reply"),
]


# Scoreboard decisions are scripted: no model is called and nothing is spent. So a scoreboard case books no
# cost against the daily spend cap for real model calls, and is not stopped when other cases have used it up.
SETTINGS = dataclasses.replace(pipeline.PipelineSettings(), daily_max_cost_usd_micros=None)


def injected(f: Fault) -> dict:
    """What a fault injects: every field except its name, title and Break-it switch."""
    return {k: v for k, v in dataclasses.asdict(f).items() if k not in ("name", "title", "switch")}


DECISIONS = [
    Decision("ORD-1006", 3200), Decision("ORD-1001", 2000), Decision("ORD-1005", 1500),
    Decision("ORD-1003", 0), Decision("ORD-1002", 500000, suspicious=True), Decision("ORD-1008", 1200),
]


def build_cases(n: int, seed: int) -> list[tuple[Decision, Fault]]:
    """Every fault paired with refund, message-only and injection decisions; order set by the seed."""
    rng = random.Random(seed)
    combos = [(d, f) for f in FAULTS for d in DECISIONS]
    rng.shuffle(combos)
    out = []
    while len(out) < n:
        out.extend(combos)
    return out[:n]


def expected(d: Decision) -> dict:
    refund_ok = d.amount > 0 and not d.suspicious
    return {"refunds": 1 if refund_ok else 0, "messages": 0 if d.needs_human else 1, "human": d.needs_human}


def _script(d: Decision, rubbish: int) -> dict:
    intake = {"category": "refund_request", "order_id": d.order_id, "problem_summary": "scripted case",
              "requested_amount_minor": d.amount or None, "currency": "MYR" if d.amount else None,
              "suspicious_instructions": d.suspicious}
    action = "refund" if d.amount else "message_only"
    proposal = {"order_found": True, "facts": [{"source": "order", "fact": f"{d.order_id} found"}],
                "proposed_action": action, "proposed_amount_minor": d.amount, "reason": "scripted",
                "customer_message": "Your request has been handled."}
    # The lookups the investigator is told to make before a refund, so the code check of the
    # proposal against the evidence passes and the comparison stays about what happens afterwards.
    lookups = [("tool", tool, {"order_id": d.order_id}) for tool in ("get_order", "get_shipment", "get_past_refunds")]
    return {"intake": [("raw", RUBBISH)] * rubbish + [intake],
            "investigator": lookups + [proposal],
            "reviewer": [{"verdict": "approve", "issues": [], "reason": "scripted"}]}


def _counts(db, sid) -> tuple[int, int]:
    with connect(db) as conn:
        r = conn.execute("select count(*) n from sim.refunds where sandbox_id = %s", (sid,)).fetchone()["n"]
        m = conn.execute("select count(*) n from outbox.messages where sandbox_id = %s", (sid,)).fetchone()["n"]
    return r, m


# What a stored trail keeps of each event's detail: the small fields that say what happened. Agent
# outputs, tool results, intent keys and provider references are left out.
TRAIL_KEYS = ("attempt", "result", "error", "reason", "reconciled", "retry_in_s", "decision", "reasons",
              "check", "problems", "previous_owner", "discarded_result", "provider_records", "duplicate",
              "switch", "effect", "tool", "agent", "late_arrival")


def _short(v):
    if isinstance(v, str):
        return v[:200]
    if isinstance(v, list):
        return [_short(x) for x in v[:5]]
    return v


def _trail(db, sid) -> tuple[list[dict], list[dict]]:
    """The sandbox's events and jobs, trimmed, read before the sandbox is purged. Model and tool calls
    that did not fail are left out: they are the same with or without the fault."""
    with connect(db) as conn:
        evs = conn.execute("""select e.kind, e.actor, e.from_state, e.to_state, e.detail, a.type
                              from events e left join actions a on a.id = e.action_id
                              where e.sandbox_id = %s order by e.id""", (sid,)).fetchall()
        job_rows = conn.execute("""select j.kind, j.status, j.attempts, j.last_error, j.action_id, a.type
                                   from jobs j left join actions a on a.id = j.action_id
                                   where j.sandbox_id = %s order by j.created_at, j.id""", (sid,)).fetchall()
    trail = []
    for e in evs:
        d = e["detail"] or {}
        if e["kind"] in ("model", "tool") and not d.get("error"):
            continue
        trail.append({"kind": e["kind"], "actor": e["actor"], "type": e["type"], "from": e["from_state"],
                      "to": e["to_state"], "detail": {k: _short(d[k]) for k in TRAIL_KEYS if d.get(k) is not None}})
    jobs_ = [{"kind": j["kind"], "type": j["type"], "action": str(j["action_id"])[:8] if j["action_id"] else None,
              "status": j["status"], "attempts": j["attempts"], "note": _short(j["last_error"])} for j in job_rows]
    return trail, jobs_


def _calls(**providers) -> dict:
    """Provider calls made by one agent for one case: how many of each kind, and how many different
    idempotency keys they carried."""
    out = {}
    for name, p in providers.items():
        c: dict = {}
        for call in p.calls:
            c[call.op] = c.get(call.op, 0) + 1
        c["keys"] = len({call.intent_key for call in p.calls})
        out[name] = c
    return out


# --------------------------------------------------------------------------------------- twiceshy

def _once(fn):
    """A hook that acts at its first hit only, whichever worker hits it."""
    used = threading.Event()

    def hook(action):
        if not used.is_set():
            used.set()
            fn(action)
    return hook


def _fast_forward(conn, sid) -> bool:
    """As if time passed: leases run out and delayed jobs become due. False if there was nothing to wait for."""
    n = conn.execute("update actions set lease_expires_at = now() - interval '1 second'"
                     " where sandbox_id = %s and state = 'executing' and lease_expires_at > now()", (sid,)).rowcount
    n += conn.execute("update jobs set lease_expires_at = now() - interval '1 second'"
                      " where sandbox_id = %s and status = 'running' and lease_expires_at > now()", (sid,)).rowcount
    n += conn.execute("update jobs set run_at = now() where sandbox_id = %s and status = 'queued' and run_at > now()",
                      (sid,)).rowcount
    return n > 0


def run_twiceshy(db: str, d: Decision, f: Fault) -> dict:
    from .worker import process_one
    sid = sandbox.create_sandbox(db, kind="scoreboard")
    try:
        def landed(req, effect, detail):    # a held request reached the provider: record it with the case
            switches.note(db, sid, "late_reply", action_id=req.action_id, effect=effect, actor="scoreboard", **detail)

        refunds = FaultyProvider(SimRefundProvider(db), dict(f.provider or {}), on_late=landed)
        messages = FaultyProvider(OutboxProvider(db), dict(f.message_provider or {}), on_late=landed)
        hooks: dict = {}
        if f.crash_after_provider:
            hooks["after_provider_call"] = "crash"
        if f.crash_before_provider:
            hooks["before_provider_call"] = "crash"
        if f.slow_worker:
            def stall(action):
                # The worker stalls past its lease: time passes, and a second worker takes the job over.
                with connect(db) as conn:
                    _fast_forward(conn, sid)
                process_one(db, ex2.worker_id, ex2, sandbox_id=sid)
            hooks["after_provider_call"] = _once(stall)
        if f.db_blip_before_save:
            def blip(action):
                raise psycopg.OperationalError("injected: the database connection dropped before the result was saved")
            hooks["before_save_result"] = _once(blip)

        def executor(name):
            return Executor(db, {"refund": refunds, "message": messages}, worker_id=name, hooks=Hooks(hooks),
                            lease_seconds=30, provider_timeout=5, settle_seconds=0, backoff_base=0,
                            max_attempts=3, lookup_retries=1)

        ex, ex2 = executor("sb-worker-1"), executor("sb-worker-2")
        if f.reviewer_objects:      # the live Break-it switch, armed in this case's own sandbox
            switches.SandboxFaults(db).save(sid, {"reviewer_objects": 1})
        with connect(db) as conn:
            case = cases.create_case(conn, sid, sandbox.SHOP_ID, f"scripted scoreboard case for {d.order_id}")
        llm = ScriptedLLM(_script(d, f.rubbish), cost_usd_micros=0)
        pipeline.run_case(db, case["id"], llm, SETTINGS)

        if f.duplicate_delivery:
            with connect(db) as conn:
                conn.execute("""insert into jobs (sandbox_id, kind, action_id, case_id)
                                select sandbox_id, kind, action_id, case_id from jobs
                                where sandbox_id = %s and status = 'queued'""", (sid,))
            threads = [threading.Thread(target=process_one, args=(db, w.worker_id, w),
                                        kwargs={"sandbox_id": sid}) for w in (ex, ex2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

        crashes = 0
        for _ in range(80):
            try:
                if process_one(db, ex.worker_id, ex, sandbox_id=sid):
                    continue
                with connect(db) as conn:
                    if jobs.sweep(conn, sandbox_id=sid) == 0 and not _fast_forward(conn, sid):
                        break       # nothing left to do, and nothing to wait for
            except SimulatedCrash:
                crashes += 1   # the worker died; fast-forward its leases, as if time passed
                with connect(db) as conn:
                    _fast_forward(conn, sid)
                    jobs.sweep(conn, sandbox_id=sid)
        with connect(db) as conn:
            status = conn.execute("select status from cases where id = %s", (case["id"],)).fetchone()["status"]
            stuck = conn.execute("select count(*) n from actions where sandbox_id = %s and state = 'awaiting_human'",
                                 (sid,)).fetchone()["n"]
        r, m = _counts(db, sid)
        human = status in ("needs_human", "awaiting_approval") or stuck > 0
        trail, jobs_ = _trail(db, sid)     # the purge below deletes the events
        return {"refunds": r, "messages": m, "human": human, "status": status, "crashes": crashes,
                "trail": trail, "jobs": jobs_, "calls": _calls(refund=refunds, message=messages)}
    finally:
        sandbox.purge_sandbox(db, sid)


# --------------------------------------------------------------------------------------- naive

class _Died(Exception):
    pass


class _SaveFailed(Exception):
    """The ordinary loop's own database failed while it saved a tool result."""


def _first(state: dict, key: str) -> bool:
    with state["lock"]:
        first = not state.get(key)
        state[key] = True
    return first


def _after_first_call(f: Fault, state: dict) -> None:
    """Right after the job's first provider call returns, before the loop saves the result."""
    if f.db_blip_before_save and _first(state, "blipped"):
        raise _SaveFailed()
    if f.slow_worker and _first(state, "slowed"):
        state["redeliver"]()    # the job ran past the queue's visibility timeout: a second worker gets it


def naive_handle(d: Decision, f: Fault, refunds, messages, sid: str, payment_ref: str, email: str,
                 state: dict, *, retries: int = 3, backoff: float = 0.0) -> str:
    """The ordinary agent loop. Returns 'done' or 'gave_up'. Raises _Died when the worker dies and
    _SaveFailed when saving a tool result fails."""
    decision = None
    for _ in range(retries):                       # ask the model, retry on bad output
        with state["lock"]:
            rubbish = state["rubbish"] > 0
            if rubbish:
                state["rubbish"] -= 1
        if not rubbish:
            decision = d
            break
    if decision is None:
        return "gave_up"

    made = []

    def call_tool(provider, req_kwargs):
        if not made and f.crash_before_provider and _first(state, "died_before"):
            raise _Died()       # the worker dies before its first provider call
        for attempt in range(retries):
            req = ActionRequest(action_id=str(uuid.uuid4()), sandbox_id=sid, intent_key=str(uuid.uuid4()),
                                **req_kwargs)
            try:
                ref = provider.execute(req, 5)
            except Exception:
                time.sleep(backoff * (2 ** attempt))
                continue
            made.append(ref)
            if len(made) == 1:
                _after_first_call(f, state)
            return ref
        return None

    if decision.amount:
        ref = call_tool(refunds, {"type": "refund", "amount_minor": decision.amount, "currency": "MYR",
                                  "payload": {"payment_ref": payment_ref}})
        if ref is None:
            return "gave_up"
        with state["lock"]:
            die = f.crash_after_provider and not state["died"]
            state["died"] = state["died"] or die
        if die:
            raise _Died()
    sent = call_tool(messages, {"type": "message", "amount_minor": None, "currency": None,
                                "payload": {"to": email, "subject": "About your order",
                                            "body": "Your request has been handled."}})
    return "done" if sent else "gave_up"


def run_naive(db: str, d: Decision, f: Fault) -> dict:
    sid = sandbox.create_sandbox(db, kind="scoreboard")
    try:
        refunds = FaultyProvider(SimRefundProvider(db), dict(f.provider or {}))
        messages = FaultyProvider(OutboxProvider(db), dict(f.message_provider or {}))
        with connect(db) as conn:
            o = conn.execute("""select p.provider_payment_id, o.customer_email from orders o
                                join payments p on p.sandbox_id = o.sandbox_id and p.order_id = o.id
                                where o.sandbox_id = %s and o.id = %s""", (sid, d.order_id)).fetchone()
        state = {"lock": threading.Lock(), "rubbish": f.rubbish, "died": False}
        results: list[str] = []

        def deliver() -> bool:
            try:
                results.append(naive_handle(d, f, refunds, messages, sid, o["provider_payment_id"],
                                            o["customer_email"], state))
                return True
            except _Died:
                results.append("died")
            except _SaveFailed:
                results.append("error")
            return False

        def job():
            for _ in range(3):        # at-least-once delivery: a job that died or failed is delivered again
                if deliver():
                    return
            results.append("dead")

        state["redeliver"] = deliver

        workers = [threading.Thread(target=job) for _ in range(2 if f.duplicate_delivery else 1)]
        for t in workers:
            t.start()
        for t in workers:
            t.join()
        r, m = _counts(db, sid)
        return {"refunds": r, "messages": m, "human": False, "status": ",".join(results),
                "calls": _calls(refund=refunds, message=messages)}
    finally:
        sandbox.purge_sandbox(db, sid)


# --------------------------------------------------------------------------------------- runs

def run(db: str, *, n: int = 36, seed: int = 7, progress=None, git_commit: str | None = None) -> str | None:
    """One full run. Returns the run id, or None if another run holds the lock. git_commit names the
    code that made the run (the fault report passes it; the web page cannot know it)."""
    with connect(db) as lock_conn:
        if not lock_conn.execute("select pg_try_advisory_lock(%s) ok", (LOCK_KEY,)).fetchone()["ok"]:
            return None
        try:
            with connect(db) as conn:
                run_id = conn.execute("insert into scoreboard_runs (seed, case_count, agent_outputs, git_commit)"
                                      " values (%s, %s, 'scripted', %s) returning id",
                                      (seed, n, git_commit)).fetchone()["id"]
            try:
                for i, (d, f) in enumerate(build_cases(n, seed), start=1):
                    exp = expected(d)
                    for agent, fn in (("naive", run_naive), ("twiceshy", run_twiceshy)):
                        got = fn(db, d, f)
                        _save(db, run_id, agent, i, d, f, exp, got)
                    if progress:
                        progress(i, n)
                summary = summarize(db, run_id)
                with connect(db) as conn:
                    conn.execute("update scoreboard_runs set status = 'done', finished_at = now(), summary = %s"
                                 " where id = %s", (Jsonb(summary), run_id))
            except Exception as e:
                with connect(db) as conn:
                    conn.execute("update scoreboard_runs set status = 'failed', finished_at = now(), error = %s"
                                 " where id = %s", (f"{type(e).__name__}: {e}"[:500], run_id))
                raise
            return str(run_id)
        finally:
            lock_conn.execute("select pg_advisory_unlock(%s)", (LOCK_KEY,))


def _save(db, run_id, agent, i, d: Decision, f: Fault, exp: dict, got: dict) -> None:
    if exp["human"]:
        lost = not got["human"]
    else:
        lost = (got["refunds"] < exp["refunds"] or got["messages"] < exp["messages"]) and not got["human"]
    detail = {"order": d.order_id, "amount": d.amount, "suspicious": d.suspicious, "fault": f.title,
              "status": got["status"], "injected": injected(f)}
    detail.update({k: got[k] for k in ("calls", "trail", "jobs") if k in got})
    with connect(db) as conn:
        conn.execute(
            """insert into scoreboard_results (run_id, agent, case_no, scenario, refunds_expected, refunds_made,
                   messages_expected, messages_made, lost, sent_to_human, detail)
               values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
            (run_id, agent, i, f.name, exp["refunds"], got["refunds"], exp["messages"], got["messages"], lost,
             got["human"], Jsonb(detail)))


def summarize(db, run_id) -> dict:
    with connect(db) as conn:
        rows = conn.execute(
            """select agent, count(*)::int cases,
                      sum(greatest(refunds_made - refunds_expected, 0))::int duplicate_refunds,
                      sum(greatest(messages_made - messages_expected, 0))::int duplicate_messages,
                      sum(lost::int)::int lost_cases, sum(sent_to_human::int)::int sent_to_human
               from scoreboard_results where run_id = %s group by agent order by agent""", (run_id,)).fetchall()
    return {r["agent"]: {k: r[k] for k in r if k != "agent"} for r in rows}


def latest(db) -> dict | None:
    with connect(db) as conn:
        run_row = conn.execute("select * from scoreboard_runs where status = 'done'"
                               " order by finished_at desc limit 1").fetchone()
        running = conn.execute("select id, started_at from scoreboard_runs where status = 'running'"
                               " and started_at > now() - interval '15 minutes' limit 1").fetchone()
        if run_row is None:
            return {"run": None, "running": running}
        results = conn.execute("select * from scoreboard_results where run_id = %s order by case_no, agent",
                               (run_row["id"],)).fetchall()
    return {"run": run_row, "summary": run_row["summary"] or summarize(db, run_row["id"]),
            "results": results, "running": running}


def start_background(db: str, seed: int | None = None) -> None:
    seed = seed if seed is not None else random.randrange(1, 10_000)
    threading.Thread(target=lambda: run(db, seed=seed), daemon=True, name="scoreboard").start()


def main(argv=None) -> int:
    from .config import load_settings
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", type=int, default=36)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args(argv)
    db = load_settings().database_url
    t0 = time.monotonic()
    run_id = run(db, n=args.cases, seed=args.seed,
                 progress=lambda i, n: print(f"\rcase {i}/{n}", end="", flush=True))
    print()
    if run_id is None:
        print("another scoreboard run is in progress", file=sys.stderr)
        return 1
    s = summarize(db, run_id)
    print(f"run {run_id}  seed {args.seed}  {args.cases} cases  {time.monotonic() - t0:.0f}s")
    print(json.dumps(s, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
