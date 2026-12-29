"""Case pipeline: Intake -> Investigator -> Reviewer -> policy (code) -> actions.

Models only propose. They never call anything that changes state: the tools they can call are
read-only, and actions are created and executed by code. Every model call is bounded (timeout,
step limit, cost limit and time limit per case, daily spend cap) and invalid output twice sends
the case to a human. So does any unexpected error: a case is never left half-run."""
import json
import os
import time
from collections import Counter
from dataclasses import dataclass

from pydantic import ValidationError
from psycopg.types.json import Jsonb

from . import actions, consistency, events, jobs, logs, message_guard, switches
from .agents import prompts, schemas
from .agents.tools import TOOL_DEFS, ToolBox
from .db import connect
from .llm import LLM, LLMError, LLMResponse
from .policy import OrderFacts, decide_refund
from .providers.base import ActionRequest, ProviderMismatch
from .recording import NoRecording
from .states import CASE_TRANSITIONS, MONEY_AT_RISK, PERSON_CASE_TRANSITIONS, TERMINAL, IllegalTransition

log = logs.setup("twiceshy.pipeline")


@dataclass(frozen=True)
class PipelineSettings:
    auto_approve_limit_minor: int = 5000          # RM 50.00
    auto_approve_daily_cap_minor: int = 20000     # RM 200.00 auto-approved per shop in any 24 hours
    case_max_steps: int = 12                      # model calls per case
    case_max_cost_usd_micros: int = 500_000       # $0.50 per case
    case_max_seconds: float = 300                 # wall clock per case; the sweeper waits 600 s
    daily_max_cost_usd_micros: int | None = 5_000_000   # $5.00 per day, all visitors; None: no daily cap
    investigator_max_turns: int = 8
    investigator_same_call_limit: int = 2         # same tool + same input per attempt; one more -> human
    agent_attempts: int = 2                       # invalid output twice -> human

    @classmethod
    def from_env(cls) -> "PipelineSettings":
        e = os.environ.get
        return cls(
            auto_approve_limit_minor=int(e("AUTO_APPROVE_LIMIT_MINOR", 5000)),
            auto_approve_daily_cap_minor=int(e("AUTO_APPROVE_DAILY_CAP_MINOR", 20000)),
            case_max_steps=int(e("CASE_MAX_STEPS", 12)),
            case_max_cost_usd_micros=int(float(e("CASE_MAX_COST_USD", 0.50)) * 1_000_000),
            case_max_seconds=float(e("CASE_MAX_SECONDS", 300)),
            daily_max_cost_usd_micros=int(float(e("DAILY_MAX_COST_USD", 5.00)) * 1_000_000),
        )


FREE_TEXT_IN_REPLAY = (
    "This demo plays back recorded answers from a real model, and those exist only for the sample "
    "requests. A free-text request cannot be answered without a live model, so a person will handle it.")


def bind(llm, case):
    return llm.for_case(case) if hasattr(llm, "for_case") else llm


class AgentFailed(Exception):
    pass


class BudgetExceeded(AgentFailed):
    pass


class RepeatedToolCall(AgentFailed):
    """The investigator asked for the same lookup (same tool, same input) more often than
    investigator_same_call_limit: it is going in circles. Asking it again, or starting a fresh
    attempt, would only spend more model calls, so the case goes to a person at once."""


class InvalidOutput(Exception):
    pass


@dataclass
class _Ctx:
    db_url: str
    case: dict
    llm: LLM
    settings: PipelineSettings
    started: float          # time.monotonic() when this run began (the per-case time limit)


# ---------------------------------------------------------------------------------- public

def run_case(db_url: str, case_id, llm: LLM | None, settings: PipelineSettings | None = None) -> str:
    """Run the agents for a new case. A second delivery of the same job does nothing."""
    settings = settings or PipelineSettings()
    started = time.monotonic()
    with connect(db_url) as conn, conn.transaction():
        case = conn.execute("""update cases set status = 'investigating', updated_at = now()
                               where id = %s and status = 'new' returning *""", (case_id,)).fetchone()
        if case is None:
            row = conn.execute("select status from cases where id = %s", (case_id,)).fetchone()
            return row["status"] if row else "missing"
        events.log(conn, sandbox_id=case["sandbox_id"], case_id=case["id"], kind="case",
                   actor="pipeline", from_state="new", to_state="investigating")
    if llm is None:
        return _to_human(db_url, case, "no model is configured")
    try:
        try:
            bound = bind(llm, case)
        except NoRecording:
            return _to_human(db_url, case, FREE_TEXT_IN_REPLAY)
        return _run(_Ctx(db_url, case, bound, settings, started))
    except AgentFailed as e:
        return _to_human(db_url, case, str(e))
    except Exception as e:
        # A bug or a database blip mid-pipeline. A second delivery of this job would do nothing
        # (the case is no longer 'new'), so hand the case over now instead of leaving it stuck
        # until the sweeper notices. If even that fails, the error propagates and the job retries.
        log.error(logs.kv("pipeline_error", case=case["id"], error=type(e).__name__))
        return _to_human(db_url, case, f"internal error ({type(e).__name__}); a person will take over")


def after_action(db_url: str, action_id) -> None:
    """Follow-up once the executor has finished with an action. Idempotent."""
    with connect(db_url) as conn:
        a = conn.execute("select * from actions where id = %s", (action_id,)).fetchone()
        if a is None:
            return
        case = conn.execute("select * from cases where id = %s", (a["case_id"],)).fetchone()
    if a["type"] == "refund" and a["state"] == "succeeded":
        _queue_customer_message(db_url, case)
    elif a["state"] == "succeeded":
        with connect(db_url) as conn, conn.transaction():
            open_ = conn.execute("select count(*) as n from actions where case_id = %s and state <> 'succeeded'",
                                 (case["id"],)).fetchone()["n"]
            if open_ == 0:
                _set_status(conn, case, "resolved", "pipeline", {"reason": "all actions succeeded"})
    elif a["state"] in ("failed", "awaiting_human", "rejected"):
        with connect(db_url) as conn, conn.transaction():
            _set_status(conn, case, "needs_human", "pipeline",
                        {"reason": f"{a['type']} action ended as {a['state']}", "error": a["last_error"]})


def approve_action(db_url: str, action_id, *, by: str) -> bool:
    """A person approves a refund that waits for approval. Returns False and changes nothing if the
    action or its case has moved on (double click, or the case was handed to a person meanwhile)."""
    with connect(db_url) as conn, conn.transaction():
        case = _lock_case_of_action(conn, action_id)
        if case is None or case["status"] != "awaiting_approval":
            return False
        try:
            a = actions.approve(conn, action_id, by=by)
        except IllegalTransition:
            return False
        jobs.enqueue(conn, a["sandbox_id"], "execute_action", action_id=a["id"], case_id=a["case_id"])
        _set_status(conn, case, "executing", by, {"approved_action": str(a["id"])})
    return True


def reject_action(db_url: str, action_id, *, by: str, reason: str) -> bool:
    """A person rejects a refund that waits for approval. Returns False if it already moved on."""
    with connect(db_url) as conn, conn.transaction():
        case = _lock_case_of_action(conn, action_id)
        if case is None or case["status"] != "awaiting_approval":
            return False
        try:
            actions.reject(conn, action_id, by=by, reason=reason)
        except IllegalTransition:
            return False
        _set_status(conn, case, "rejected", by, {"reason": reason})
    return True


def _lock_case_of_action(conn, action_id):
    return conn.execute("""select c.* from cases c join actions a on a.case_id = c.id
                           where a.id = %s for update of c""", (action_id,)).fetchone()


# ---------------------------------------------------------------------------------- a person resolves

def check_again(db_url: str, action_id, providers: dict, *, by: str, timeout: float) -> str:
    """A person asks the provider once more about an action that waits for them (awaiting_human),
    by its intent key. Nothing is ever sent again from here. Returns:
      found        the provider holds the change: the action is marked succeeded and the case goes on
                   (after a refund, the customer reply is queued as usual)
      absent       the provider has no record: the action stays with the person
      cannot_tell  the provider still cannot answer, or holds a record that does not match the action
                   (another amount, or a refund that failed): the action stays with the person
      moved_on     the action or its case no longer waits for a person: nothing was asked or changed"""
    with connect(db_url) as conn:
        a = conn.execute("""select a.*, c.status as case_status from actions a join cases c on c.id = a.case_id
                            where a.id = %s""", (action_id,)).fetchone()
    if a is None or a["state"] != "awaiting_human" or a.pop("case_status") != "needs_human":
        return "moved_on"
    what = "refund" if a["type"] == "refund" else "message"
    try:
        ref = providers[a["type"]].lookup(ActionRequest.from_action(a), timeout)
    except Exception as e:  # cannot tell, exactly as in reconciliation: never retried blindly
        error = f"{type(e).__name__}: {e}"[:300]
        reason = (f"the provider holds a {what} for this action that does not match it"
                  if isinstance(e, ProviderMismatch) else
                  f"the provider still cannot say whether the {what} happened")
        _log_check(db_url, a, by, {"result": "cannot_tell", "error": error, "reason": reason})
        return "cannot_tell"
    if not ref:
        _log_check(db_url, a, by, {"result": "absent",
                                   "reason": f"the provider has no record of this {what}; it was not sent again"})
        return "absent"
    with connect(db_url) as conn, conn.transaction():
        case = _lock_case_of_action(conn, action_id)
        if case is None or case["status"] != "needs_human":
            return "moved_on"
        row = actions.resolve(conn, action_id, "succeeded", by=by, fields={"provider_ref": ref, "last_error": None},
                              detail={"resolved": "found_at_provider", "provider_ref": ref,
                                      "reason": f"a person asked the provider again: it holds this {what}"})
        if row is None:
            return "moved_on"
        _after_person(conn, case, by, f"the {what} was found at the provider by a person")
    return "found"


def close_as_failed(db_url: str, action_id, *, by: str) -> bool:
    """A person closes an action that waits for them as failed. The provider is not called. When no other
    action of the case is still open, the case is closed as failed. Returns False and changes nothing if
    the action or its case no longer waits for a person (a second press, for example)."""
    with connect(db_url) as conn, conn.transaction():
        case = _lock_case_of_action(conn, action_id)
        if case is None or case["status"] != "needs_human":
            return False
        row = actions.resolve(conn, action_id, "failed", by=by, fields={"last_error": "closed as failed by a person"},
                              detail={"resolved": "closed_as_failed",
                                      "reason": "closed as failed by a person; the provider was not called"})
        if row is None:
            return False
        if not _open_actions(conn, case):
            _set_status(conn, case, "failed", by, {"reason": f"the {row['type']} action was closed as failed "
                                                             "by a person"}, person=True)
    return True


def _after_person(conn, case, by: str, reason: str) -> None:
    """The case's next step after a person found an action at the provider (same transaction)."""
    refund_done = conn.execute("select 1 from actions where case_id = %s and type = 'refund' and state = 'succeeded'",
                               (case["id"],)).fetchone()
    has_message = conn.execute("select 1 from actions where case_id = %s and type = 'message'",
                               (case["id"],)).fetchone()
    if refund_done and not has_message:
        # As after any refund: the customer reply goes out, checked by code just before sending.
        _set_status(conn, case, "executing", by, {"reason": reason + "; the customer reply is queued"}, person=True)
        _queue_message_in(conn, case)
    elif conn.execute("select count(*) as n from actions where case_id = %s and state <> 'succeeded'",
                      (case["id"],)).fetchone()["n"] == 0:
        _set_status(conn, case, "resolved", by, {"reason": reason}, person=True)


def _open_actions(conn, case) -> int:
    return conn.execute("select count(*) as n from actions where case_id = %s and not (state = any(%s))",
                        (case["id"], list(TERMINAL))).fetchone()["n"]


def _log_check(db_url: str, a: dict, by: str, detail: dict) -> None:
    with connect(db_url) as conn:
        events.log(conn, sandbox_id=a["sandbox_id"], case_id=a["case_id"], action_id=a["id"], kind="resolve",
                   actor=by, detail={"check": "provider asked again", **detail})


def sweep_stuck_cases(conn, *, older_than_seconds: int = 600, sandbox_id=None) -> int:
    """A worker that died mid-pipeline leaves a case 'investigating'. Hand it to a human."""
    rows = conn.execute(
        """select * from cases where status in ('investigating', 'reviewing')
           and updated_at < now() - make_interval(secs => %s)
           and (%s::uuid is null or sandbox_id = %s::uuid)""",
        (older_than_seconds, sandbox_id, sandbox_id)).fetchall()
    moved = 0
    for case in rows:
        with conn.transaction():
            # Check again under the lock: the pipeline may have moved the case on meanwhile.
            still = conn.execute("""select 1 from cases where id = %s and status in ('investigating', 'reviewing')
                                    and updated_at < now() - make_interval(secs => %s) for update""",
                                 (case["id"], older_than_seconds)).fetchone()
            if still and _set_status(conn, case, "needs_human", "sweeper", {"reason": "pipeline did not finish"}):
                moved += 1
    return moved


def flag_audit_problem(db_url: str, action: dict, records: int) -> str:
    """The duplicate audit found `records` provider records for one intent key (one is right).
    The case goes to a person, even if it was already resolved. Returns the case status."""
    if records == 0:
        reason = (f"the audit found no record of this {action['type']} at the provider, "
                  "although it was marked succeeded")
    else:
        did = "sent" if action["type"] == "message" else "made"
        reason = (f"the audit found {records} records at the provider for one intent key: "
                  f"the {action['type']} was {did} {records} times")
    with connect(db_url) as conn, conn.transaction():
        case = conn.execute("select * from cases where id = %s", (action["case_id"],)).fetchone()
        if case is None:
            return "missing"
        _set_status(conn, case, "needs_human", "auditor", {"reason": reason})
        return _current_status(conn, case)


def handle_dead_job(db_url: str, job) -> None:
    """The queue gave up on a job: it failed, or killed its worker, max_attempts times. Nothing
    retries it blindly after that. Its action waits for a person (awaiting_human) and its case goes
    to a person. An action that another worker is still running is left to that worker."""
    reason = (f"the {job['kind']} job was given up after {job['attempts']} attempts: "
              f"{job['last_error'] or 'no error recorded'}")[:500]
    if job["action_id"]:
        with connect(db_url) as conn, conn.transaction():
            a = conn.execute("""select state, lease_expires_at < clock_timestamp() as lease_expired
                                from actions where id = %s for update""", (job["action_id"],)).fetchone()
            state = a["state"] if a else None
            if state == "executing" and a["lease_expired"]:
                # Same step the executor takes for an expired lease: the call may have happened.
                actions.transition(conn, job["action_id"], "unknown", actor="janitor", from_states=("executing",),
                                   fields={"lease_owner": None, "lease_expires_at": None},
                                   detail={"reason": "lease expired and the job was given up"})
                state = "unknown"
            if state in ("ready", "unknown"):
                actions.transition(conn, job["action_id"], "awaiting_human", actor="janitor",
                                   from_states=(state,), fields={"last_error": reason}, detail={"reason": reason})
        after_action(db_url, job["action_id"])
    elif job["kind"] == "run_case" and job["case_id"]:
        with connect(db_url) as conn, conn.transaction():
            case = conn.execute("select * from cases where id = %s", (job["case_id"],)).fetchone()
            if case and case["status"] in ("new", "investigating", "reviewing"):
                _set_status(conn, case, "needs_human", "janitor", {"reason": reason})


# ---------------------------------------------------------------------------------- steps

def _run(ctx: _Ctx) -> str:
    case = ctx.case
    intake = _intake(ctx)

    order_id = (case["order_id"] or intake.order_id or "").strip().upper()
    facts = _order_facts(ctx.db_url, case["sandbox_id"], order_id) if order_id else None
    if facts is None:
        return _to_human(ctx.db_url, case, f"order {order_id or '(none given)'} was not found")
    with connect(ctx.db_url) as conn:
        case = conn.execute("update cases set order_id = %s, intake = %s, updated_at = now()"
                            " where id = %s returning *",
                            (order_id, Jsonb(intake.model_dump()), case["id"])).fetchone()
    ctx.case = case

    proposal, evidence = _investigate(ctx, intake)
    with connect(ctx.db_url) as conn:
        conn.execute("update cases set evidence = %s, updated_at = now() where id = %s",
                     (Jsonb({"tool_results": evidence, "proposal": proposal.model_dump()}), case["id"]))

    if proposal.proposed_action == "needs_human" or not proposal.order_found:
        return _to_human(ctx.db_url, case, f"investigator asked for a human: {proposal.reason}")

    # Code checks the proposal against the raw tool results it was built from; no model is asked.
    # A refund that fails waits for a person's approval (the policy below); a reply is not sent.
    evidence_problems = consistency.check(proposal, evidence)
    with connect(ctx.db_url) as conn:
        events.log(conn, sandbox_id=case["sandbox_id"], case_id=case["id"], kind="check", actor="code",
                   detail={"check": "proposal vs evidence", "problems": evidence_problems})

    # A reply only goes out automatically if nothing about the request or the draft is suspect.
    # For a refund this runs before any money moves: a manipulated draft is a reason to stop.
    if intake.suspicious_instructions and proposal.proposed_action == "message_only":
        return _to_human(ctx.db_url, case, "the request contains instructions aimed at the system, "
                                           "so a person must write the reply")
    if evidence_problems and proposal.proposed_action == "message_only":
        return _to_human(ctx.db_url, case, "the reply was not sent: the proposal does not match the evidence: "
                                           + "; ".join(evidence_problems))
    refunded = proposal.proposed_amount_minor if proposal.proposed_action == "refund" else None
    problems = message_guard.check(proposal.customer_message, refunded_minor=refunded)
    if problems:
        return _reply_held(ctx.db_url, case, problems)

    if proposal.proposed_action == "message_only":
        with connect(ctx.db_url) as conn, conn.transaction():
            if _lock_status(conn, case) != "investigating":
                return _not_applied(conn, case)
            events.log(conn, sandbox_id=case["sandbox_id"], case_id=case["id"], kind="policy",
                       actor="policy", detail={"decision": "auto_approve", "reasons": ["message only, no money moves"]})
        return _queue_customer_message(ctx.db_url, case)

    # Refund: independent review, then the policy decides.
    with connect(ctx.db_url) as conn, conn.transaction():
        if not _set_status(conn, case, "reviewing", "pipeline"):
            return _not_applied(conn, case)
    review = _review(ctx, intake, evidence, proposal)
    facts = _order_facts(ctx.db_url, case["sandbox_id"], order_id)  # fresh: other cases may have refunded

    with connect(ctx.db_url) as conn, conn.transaction():
        # The models may have taken long enough for the sweeper (or a person) to take the case.
        # Check under the case lock, in the same transaction that would create the refund.
        if _lock_status(conn, case) != "reviewing":
            return _not_applied(conn, case)
        result = decide_refund(facts=facts, amount_minor=proposal.proposed_amount_minor,
                               currency=facts.currency,
                               auto_approve_limit_minor=ctx.settings.auto_approve_limit_minor,
                               reviewer_approved=review.verdict == "approve",
                               suspicious=intake.suspicious_instructions,
                               auto_approved_today_minor=_auto_approved_last_24h(conn, case["sandbox_id"]),
                               daily_auto_approve_cap_minor=ctx.settings.auto_approve_daily_cap_minor,
                               evidence_problems=evidence_problems)
        conn.execute("update cases set review = %s, policy = %s, updated_at = now() where id = %s",
                     (Jsonb(review.model_dump()), Jsonb(result.as_dict()), case["id"]))
        events.log(conn, sandbox_id=case["sandbox_id"], case_id=case["id"], kind="policy",
                   actor="policy", detail=result.as_dict())
        action, _ = actions.propose_refund(conn, case, proposal.proposed_amount_minor, actor="pipeline")
        if action["state"] != "proposed":
            return _current_status(conn, case)  # already decided by an earlier run
        if result.decision == "auto_approve":
            actions.mark_ready(conn, action["id"], actor="policy", detail={"reasons": result.reasons})
            jobs.enqueue(conn, case["sandbox_id"], "execute_action", action_id=action["id"], case_id=case["id"])
            _set_status(conn, case, "executing", "policy")
            return "executing"
        if result.decision == "needs_human":
            actions.require_approval(conn, action["id"], actor="policy", reason="; ".join(result.reasons))
            _set_status(conn, case, "awaiting_approval", "policy", {"reasons": result.reasons})
            return "awaiting_approval"
        actions.reject(conn, action["id"], by="policy", reason="; ".join(result.reasons))
        _set_status(conn, case, "needs_human", "policy", {"reasons": result.reasons})
        return "needs_human"


def _intake(ctx: _Ctx) -> schemas.Intake:
    msgs = [{"role": "user", "content": prompts.intake_user(ctx.case["customer_message"])}]

    def attempt():
        resp = _call(ctx, "intake", prompts.INTAKE_SYSTEM, msgs, schemas.INTAKE_SCHEMA, effort="low")
        return _parse(resp, schemas.Intake)

    return _with_attempts(ctx, "intake", attempt)


def _investigate(ctx: _Ctx, intake: schemas.Intake):
    case = ctx.case
    box = ToolBox(ctx.db_url, case["sandbox_id"], case["order_id"], ctx.settings.auto_approve_limit_minor)
    evidence: list[dict] = []

    def attempt():
        evidence.clear()
        asked: Counter = Counter()     # (tool, input) -> times asked in this attempt
        msgs = [{"role": "user", "content": prompts.investigator_user(
            case["customer_message"], intake.model_dump(), case["order_id"])}]
        for _ in range(ctx.settings.investigator_max_turns):
            resp = _call(ctx, "investigator", prompts.INVESTIGATOR_SYSTEM, msgs, schemas.PROPOSAL_SCHEMA,
                         tools=TOOL_DEFS, effort="medium")
            if not resp.tool_calls:
                return _parse(resp, schemas.Proposal)
            _check_repeats(ctx, resp.tool_calls, asked)
            msgs.append({"role": "assistant", "content": resp.assistant_content})
            results = []
            for tc in resp.tool_calls:
                result, error = box.run(tc.name, tc.input)
                record = {"tool": tc.name, "input": tc.input, "result": result, "error": error}
                evidence.append(record)
                with connect(ctx.db_url) as conn:
                    events.log(conn, sandbox_id=case["sandbox_id"], case_id=case["id"], kind="tool",
                               actor="agent:investigator", detail=record)
                results.append({"type": "tool_result", "tool_use_id": tc.id,
                                "content": json.dumps(result if error is None else {"error": error}),
                                "is_error": error is not None})
            msgs.append({"role": "user", "content": results})
        raise InvalidOutput("investigator used too many tool turns")

    proposal = _with_attempts(ctx, "investigator", attempt)
    return proposal, list(evidence)


def _check_repeats(ctx: _Ctx, tool_calls, asked: Counter) -> None:
    """Count this turn's lookups before running any of them. The model sees nothing different:
    the guard only stops the case, so recorded runs still replay up to that point."""
    for tc in tool_calls:
        key = (tc.name, json.dumps(tc.input, sort_keys=True, default=str))
        asked[key] += 1
        if asked[key] > ctx.settings.investigator_same_call_limit:
            raise RepeatedToolCall(f"the investigator repeated the same lookup: it asked for {tc.name} "
                                   f"with the same input {asked[key]} times")


def _review(ctx: _Ctx, intake, evidence, proposal) -> schemas.Review:
    # Fresh context: one message with the raw evidence and the proposal, no investigator chat.
    msgs = [{"role": "user", "content": prompts.reviewer_user(
        ctx.case["customer_message"], intake.model_dump(), evidence, proposal.model_dump())}]

    def attempt():
        resp = _call(ctx, "reviewer", prompts.REVIEWER_SYSTEM, msgs, schemas.REVIEW_SCHEMA, effort="medium")
        return _parse(resp, schemas.Review)

    review = _with_attempts(ctx, "reviewer", attempt)
    # Break-it 'reviewer objects': the answer is replaced here, in code, after the model call. The prompt,
    # schema and model call stay exactly as they were, so recorded model runs still replay.
    if switches.fire_now(ctx.db_url, ctx.case["sandbox_id"], "reviewer_objects", case_id=ctx.case["id"],
                         effect=f"the reviewer model answered '{review.verdict}'; its answer was replaced with "
                                "an objection after the model call"):
        review = schemas.Review(verdict="reject", issues=["objection injected by the Break-it switch"],
                                reason="Break-it switch: an objection was injected after the model call")
    return review


# ---------------------------------------------------------------------------------- model calls

def _with_attempts(ctx: _Ctx, agent: str, fn):
    # Only a failed call or invalid output is tried again. AgentFailed (a budget limit, a
    # repeated tool call) is not caught here: it ends the case's run and a person takes over.
    for attempt in range(1, ctx.settings.agent_attempts + 1):
        try:
            out = fn()
        except (LLMError, InvalidOutput) as e:
            with connect(ctx.db_url) as conn:
                events.log(conn, sandbox_id=ctx.case["sandbox_id"], case_id=ctx.case["id"], kind="agent",
                           actor=f"agent:{agent}", detail={"attempt": attempt, "error": str(e)[:500]})
            continue
        with connect(ctx.db_url) as conn:
            events.log(conn, sandbox_id=ctx.case["sandbox_id"], case_id=ctx.case["id"], kind="agent",
                       actor=f"agent:{agent}", detail={"attempt": attempt, "output": out.model_dump()})
        return out
    raise AgentFailed(f"{agent} gave no valid answer in {ctx.settings.agent_attempts} attempts")


def _call(ctx: _Ctx, agent: str, system: str, messages: list, schema: dict, *, tools=None,
          effort: str) -> LLMResponse:
    _check_budget(ctx)
    started = time.perf_counter()
    try:
        resp = ctx.llm.call(agent=agent, system=system, messages=messages, schema=schema,
                            tools=tools, effort=effort)
    except LLMError as e:
        _record_usage(ctx, agent, None, _ms_since(started), error=str(e))
        raise
    _record_usage(ctx, agent, resp, _ms_since(started))
    return resp


def _ms_since(started: float) -> int:
    return round((time.perf_counter() - started) * 1000)


def _check_budget(ctx: _Ctx) -> None:
    s = ctx.settings
    with connect(ctx.db_url) as conn:
        c = conn.execute("select step_count, cost_usd_micros from cases where id = %s",
                         (ctx.case["id"],)).fetchone()
        day = conn.execute("select coalesce((select cost_usd_micros from daily_spend where day = current_date), 0) as c"
                           ).fetchone()["c"]
    if c["step_count"] >= s.case_max_steps:
        raise BudgetExceeded(f"step limit reached ({s.case_max_steps} model calls)")
    if c["cost_usd_micros"] >= s.case_max_cost_usd_micros:
        raise BudgetExceeded(f"cost limit reached (${s.case_max_cost_usd_micros / 1e6:.2f} per case)")
    if time.monotonic() - ctx.started >= s.case_max_seconds:
        raise BudgetExceeded(f"time limit reached ({s.case_max_seconds:.0f} s per case)")
    if s.daily_max_cost_usd_micros is not None and day >= s.daily_max_cost_usd_micros:
        raise BudgetExceeded(f"daily model spend cap reached (${s.daily_max_cost_usd_micros / 1e6:.2f})")


def _record_usage(ctx: _Ctx, agent: str, resp: LLMResponse | None, latency_ms: int,
                  error: str | None = None) -> None:
    """Count one model call against the case's limits and log its tokens, latency and cost (a
    'model' event, shown in the case page's model-call table). resp is None when the call failed."""
    cost = resp.cost_usd_micros if resp else 0
    detail = {"agent": agent, "model": (resp.model if resp else "") or getattr(ctx.llm, "model", ""),
              "input_tokens": resp.input_tokens if resp else 0, "output_tokens": resp.output_tokens if resp else 0,
              "cost_usd_micros": cost, "latency_ms": latency_ms}
    if error:
        detail["error"] = error[:200]
    # updated_at doubles as a progress heartbeat: the sweeper only takes cases that stopped moving.
    with connect(ctx.db_url) as conn, conn.transaction():
        conn.execute("update cases set step_count = step_count + 1, cost_usd_micros = cost_usd_micros + %s,"
                     " updated_at = now() where id = %s", (cost, ctx.case["id"]))
        conn.execute("""insert into daily_spend (day, cost_usd_micros) values (current_date, %s)
                        on conflict (day) do update set cost_usd_micros = daily_spend.cost_usd_micros + excluded.cost_usd_micros""",
                     (cost,))
        events.log(conn, sandbox_id=ctx.case["sandbox_id"], case_id=ctx.case["id"], kind="model",
                   actor=f"agent:{agent}", detail=detail)


def _parse(resp: LLMResponse, model):
    if not resp.text:
        raise InvalidOutput("no JSON answer in the response")
    try:
        return model.model_validate_json(resp.text)
    except ValidationError as e:
        raise InvalidOutput(f"output failed validation: {e.error_count()} error(s): "
                            f"{e.errors()[0]['type']} at {e.errors()[0]['loc']}") from e


# ---------------------------------------------------------------------------------- helpers

def _order_facts(db_url, sandbox_id, order_id) -> OrderFacts | None:
    with connect(db_url) as conn:
        o = conn.execute(
            """select o.id, o.currency,
                      (select coalesce(sum(amount_minor), 0)::bigint from payments p
                       where p.sandbox_id = o.sandbox_id and p.order_id = o.id) as paid,
                      (select coalesce(sum(amount_minor), 0)::bigint from actions a
                       where a.sandbox_id = o.sandbox_id and a.order_id = o.id and a.type = 'refund'
                         and a.state = any(%s)) as refunded
               from orders o where o.sandbox_id = %s and o.id = %s""",
            (list(MONEY_AT_RISK), sandbox_id, order_id)).fetchone()
    if o is None:
        return None
    return OrderFacts(order_id=o["id"], currency=o["currency"].strip(), paid_minor=o["paid"],
                      refunded_or_in_flight_minor=o["refunded"])


def _auto_approved_last_24h(conn, sandbox_id) -> int:
    """Refunds the policy approved by itself (no person) in the last 24 hours, in this sandbox's
    shop. Takes a per-sandbox lock first, so two cases deciding at once cannot both slip under the
    daily cap: the second waits until the first has committed its refund."""
    conn.execute("select pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"twiceshy-auto-approve:{sandbox_id}",))
    return conn.execute(
        """select coalesce(sum(amount_minor), 0)::bigint as s from actions
           where sandbox_id = %s and type = 'refund' and not requires_approval
             and state = any(%s) and created_at > now() - interval '24 hours'""",
        (sandbox_id, ["ready", *MONEY_AT_RISK])).fetchone()["s"]


def _queue_customer_message(db_url: str, case: dict) -> str:
    """Queue the customer reply. Returns the case status afterwards."""
    with connect(db_url) as conn, conn.transaction():
        return _queue_message_in(conn, case)


def _queue_message_in(conn, case: dict) -> str:
    """_queue_customer_message inside the caller's transaction."""
    status = _lock_status(conn, case)
    if status not in ("investigating", "executing"):
        return status  # a person owns the case, or it is finished: send nothing automatically
    case = conn.execute("select * from cases where id = %s", (case["id"],)).fetchone()
    draft = ((case["evidence"] or {}).get("proposal") or {}).get("customer_message")
    body = draft or "Thank you for contacting us. Your request has been handled."
    # Checked again here, just before sending: whatever happened to the draft since the
    # proposal, only a reply that passes goes out. It may mention only the refund made.
    refund = conn.execute("select amount_minor from actions where case_id = %s and type = 'refund'"
                          " and state = 'succeeded'", (case["id"],)).fetchone()
    problems = message_guard.check(body, refunded_minor=refund["amount_minor"] if refund else None)
    if problems:
        _hold_reply(conn, case, problems)
        return _current_status(conn, case)
    to = conn.execute("select customer_email from orders where sandbox_id = %s and id = %s",
                      (case["sandbox_id"], case["order_id"])).fetchone()["customer_email"]
    action, created = actions.propose_message(
        conn, case, to=to, subject=f"About your order {case['order_id']}", body=body, actor="pipeline")
    if created:
        actions.mark_ready(conn, action["id"], actor="policy", detail={"reasons": ["customer notification"]})
        jobs.enqueue(conn, case["sandbox_id"], "execute_action", action_id=action["id"], case_id=case["id"])
        _set_status(conn, case, "executing", "pipeline")
    return _current_status(conn, case)


def _reply_held(db_url, case, problems: list[str]) -> str:
    with connect(db_url) as conn, conn.transaction():
        _hold_reply(conn, case, problems)
        return _current_status(conn, case)


def _hold_reply(conn, case, problems: list[str]) -> None:
    """The drafted reply failed the message check: send nothing, hand the case to a person."""
    events.log(conn, sandbox_id=case["sandbox_id"], case_id=case["id"], kind="policy", actor="policy",
               detail={"decision": "needs_human", "check": "customer message", "reasons": problems})
    _set_status(conn, case, "needs_human", "policy",
                {"reason": "the drafted reply was not sent: it " + "; it ".join(problems)})


def _set_status(conn, case, status: str, actor: str, detail: dict | None = None, *, person: bool = False) -> bool:
    """Move the case to `status` if that is a legal step from its current status (see
    states.CASE_TRANSITIONS). Returns False and changes nothing otherwise, for example when the
    sweeper already handed the case to a person. Staying in the same status counts as done.
    person=True also allows states.PERSON_CASE_TRANSITIONS: only check_again and close_as_failed,
    a person's resolution of an action that waits for them, pass it."""
    old = _lock_status(conn, case)
    if old == status:
        return True
    allowed = CASE_TRANSITIONS.get(old, set()) | (PERSON_CASE_TRANSITIONS.get(old, set()) if person else set())
    if status not in allowed:
        return False
    conn.execute("update cases set status = %s, updated_at = now() where id = %s", (status, case["id"]))
    events.log(conn, sandbox_id=case["sandbox_id"], case_id=case["id"], kind="case", actor=actor,
               from_state=old, to_state=status, detail=detail)
    return True


def _lock_status(conn, case) -> str:
    return conn.execute("select status from cases where id = %s for update", (case["id"],)).fetchone()["status"]


def _not_applied(conn, case) -> str:
    """The agents finished after the case moved on without them: record it, change nothing."""
    status = _lock_status(conn, case)
    events.log(conn, sandbox_id=case["sandbox_id"], case_id=case["id"], kind="case", actor="pipeline",
               detail={"reason": f"the agents finished after the case became '{status}'; "
                                 "their proposal was not applied"})
    return status


def _current_status(conn, case) -> str:
    return conn.execute("select status from cases where id = %s", (case["id"],)).fetchone()["status"]


def _to_human(db_url, case, reason: str) -> str:
    with connect(db_url) as conn, conn.transaction():
        if _set_status(conn, case, "needs_human", "pipeline", {"reason": reason}):
            return "needs_human"
        return _current_status(conn, case)
