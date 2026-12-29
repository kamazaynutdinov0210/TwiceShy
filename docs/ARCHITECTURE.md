# Architecture

How TwiceShy is built, read from the code. The README has the short version: the two diagrams under
[Architecture](../README.md#architecture) and exactly what is promised under
[What is guaranteed](../README.md#what-is-guaranteed). This page goes one level deeper. Related pages:

- [FAULTS.md](FAULTS.md): every fault that can be injected and the path TwiceShy takes through it.
- [OPERATIONS.md](OPERATIONS.md): deploy, environment variables, migrations, health checks, logs.
- [THREAT_MODEL.md](THREAT_MODEL.md): visitors, abuse limits, model output, secrets.
- [BENCHMARK.md](BENCHMARK.md): the scoreboard and how to reproduce its numbers.

## The rule the design follows

**Models propose, code executes.** Three model agents read the request and the shop's data and propose what
to do, as JSON that must match a schema. They have read-only tools. Nothing a model writes can change data
or move money. Code checks the proposal against the evidence, applies the shop's policy, creates the action
with its intent key, and a deterministic executor performs it. Postgres holds every piece of state, including
the job queue, the leases and the rate limits, so any process can die at any moment and another one can carry
on from the database.

## Processes

```mermaid
flowchart TB
    subgraph C["One container (a Render web service)"]
        S["python -m twiceshy.serve<br/>config check, migrations"]
        WEB["uvicorn: FastAPI web app<br/>pages, /outbox, /healthz"]
        SUP["supervisor<br/>restarted by serve if it exits"]
        W1["worker process"]
        W2["worker process"]
        S --> WEB
        S --> SUP
        SUP -->|"starts and restarts"| W1 & W2
    end
    W1 & W2 -->|"messages over HTTP (OUTBOX_URL)"| WEB
    WEB & W1 & W2 --> DB[("Postgres: shop data, cases, actions,<br/>events, jobs, leases, heartbeats,<br/>rate limits, simulated providers")]
    W1 & W2 -->|"refunds"| PAY["simulated provider (sim schema)<br/>or Stripe test mode"]
    W1 & W2 -->|"model calls"| LLM["replay, scripted, ollama,<br/>openrouter or claude"]
```

- **`twiceshy/serve.py`** loads and checks the settings first (`twiceshy/config.py`, `twiceshy/models.py`). A
  provider without its key, a Stripe key that is not a test-mode key, an unknown provider name or a bad
  `TRUSTED_PROXY_HOPS` stops the start with `TwiceShy will not start: ...` and exit code 2. It never falls back
  to another provider. Then it applies the migrations (`twiceshy/migrate.py`), starts a thread that keeps the
  supervisor process running, and runs uvicorn. `start.sh` in the container runs it.
- **`twiceshy/supervisor.py`** starts `WORKER_PROCESSES` worker processes (2 by default) and checks them every
  0.5 s. A worker that exits is started again 1 s later. More than 10 restarts within 30 s is treated as a
  crash loop, and the pause becomes 10 s.
- **`twiceshy/worker.py`** is one worker process. Its loop writes a heartbeat every 5 s, runs the safety net
  (the sweeper) every 10 s and housekeeping every 10 minutes, and otherwise claims and runs one job at a time.
  A worker exits when its supervisor is gone, so no orphan keeps working.
- **`twiceshy/web/app.py`** serves the pages. It also mounts the outbox message service at `/outbox`
  (`twiceshy/outbox_service.py`). It needs a token, which `serve` makes up at each start unless
  `OUTBOX_TOKEN` is set. The workers send customer messages to it
  over HTTP, so a message crosses a real network hop where a reply can be lost, as with a real message API.
  The live part of the case page refreshes itself every 2 s (`static/live.js`) until the case is final.

The live workers take jobs of visitor sandboxes only. Tests and scoreboard runs create their own sandboxes
and drive them with their own executor, so they never compete with the demo for work.

## One case, step by step

1. **Request.** `POST /cases` creates the case (`new`) and its `run_case` job in one transaction. The visitor is
   sent to the case page at once.
2. **Claim.** A worker claims the job with `FOR UPDATE SKIP LOCKED` and a lease (`twiceshy/jobs.py`). Two
   workers never hold the same job at the same moment. A job whose lease expired, because its worker died, is
   delivered again.
3. **Intake agent.** The case moves to `investigating`. The Intake agent turns the customer's text into a
   structured request: category, order id, a short summary, requested amount and currency, and whether the
   text contains instructions aimed at the system (`suspicious_instructions`). If the order is not found in
   the sandbox, the case goes to a person.
4. **Investigator agent.** It gathers evidence with five read-only tools: `get_order`, `get_payment`,
   `get_shipment`, `get_past_refunds` and `get_policy` (`twiceshy/agents/tools.py`). Each tool runs in a
   `READ ONLY` transaction and only sees the case's own order. It has at most 8 turns, and a third identical
   call (same tool, same input) is refused before it runs; the case then goes to a person. It ends with a
   proposal: `refund`, `message_only` or `needs_human`, an amount, the facts it relies on with their sources,
   and a draft reply to the customer.
5. **Checks in code.** No model is asked here. `consistency.check` compares the proposal with the raw tool
   results it claims to rest on: every source it cites must have been read without an error. A reply-only
   proposal that fails it is not sent, and neither is a reply-only proposal for a request flagged suspicious:
   the case goes to a person. (A refund that fails it waits for a person's approval, in step 7.)
   `message_guard.check` rejects a draft reply with a link, a phone number, a request for a card number or
   code, or an amount that does not match the refund. A draft that fails it sends the case to a person before
   any money moves.
6. **Reviewer agent.** For a refund the case moves to `reviewing`. The Reviewer sees the request, the evidence
   and the proposal, but not the Investigator's conversation, and approves or objects.
7. **Policy.** `policy.decide_refund` is code. It rejects a refund that is not positive, is in another
   currency than the order, or is more than what is still refundable. It sends the refund to a person
   (`awaiting_approval`) when the amount is at or above the auto-approve limit (RM 50.00), when the Reviewer
   objected, when the request was flagged suspicious, when the evidence check found a problem, or when refunds
   approved automatically in the last 24 hours would pass the daily cap (RM 200.00 per shop). Otherwise it
   approves. The decision, the refund action and its `execute_action` job are written in one transaction,
   under the case lock, so agents that finish after the case went to a person change nothing.
8. **Execution.** The executor performs the refund (next section). After it succeeds, the customer reply is
   checked by `message_guard` again, queued as a `message` action, and executed the same way through the
   outbox. A reply-only case skips the refund and goes straight to this step. When every action has
   succeeded the case is `resolved`.

A visitor approves or rejects a refund in `awaiting_approval` on the case page. Case statuses follow
`CASE_TRANSITIONS` in `twiceshy/rulecore.py`: `pipeline._set_status` refuses any other move and logs each one.
The moves out of `needs_human` (`PERSON_CASE_TRANSITIONS`) need `person=True`, which only the resolve panel's
actions pass.

Each case may use at most 12 model calls, $0.50 and 300 s, and all visitors together $5.00 a day. Each call is
logged as a `model` event with its tokens, latency and cost. A call that fails, or whose answer does not match
the schema, is tried once more. A second failure, or a case that reaches a limit, goes to a person with the
reason.

## The executor

`twiceshy/executor.py` drives one action. `Executor.run` is safe to call any number of times, from any number
of workers, at any moment: every step starts by reading the action under a row lock.

**Intent key.** `twiceshy/intent.py` builds it as the SHA-256 of a JSON array: a version tag, the shop, the
order, the action type, the amount, the currency and the case. The `actions` table has a unique constraint on
it. It is sent to the provider as the idempotency key and stored in the provider's metadata, which is how a
lookup finds the action later. The database also allows only one refund and one message per case (migration
005), so a model that changes its mind between runs cannot create a second action with a different key.

**State machine.** The allowed moves are in `TRANSITIONS` in `twiceshy/rulecore.py`, and the `actions_guard`
trigger (migrations 004 and 009) enforces the same table in the database. An action must be inserted as
`proposed`, and only its state and execution fields may change afterwards.

**Claim.** For a `ready` action, the executor:
- moves it to `awaiting_human` if the retry budget (3 attempts) is used up;
- re-checks the refund ceiling: what was paid, minus every other refund of the order that may already have
  moved money (`executing`, `succeeded`, `unknown`, `awaiting_human`). It locks the order row first, so two
  cases for one order are checked one after the other;
- moves it to `executing` with a lease and **commits that before calling the provider**. A crash after this
  point always leaves a trace that says the provider may have been called.

The lease (`WORKER_LEASE_SECONDS`, 20 s) must be more than twice the provider timeout
(`PROVIDER_TIMEOUT_SECONDS`, 5 s). The executor raises an error at start otherwise.

**Provider call.** Each outcome maps to one state:

| Provider outcome | New state | Why |
|---|---|---|
| Success, with a reference | `succeeded` | |
| 429 Too Many Requests | `ready`, retried after a backoff | Nothing happened; the same key is used again |
| A definite refusal | `failed` | The provider said no |
| Timeout, lost reply, or any unclassified error | `unknown` | Nobody can tell yet whether it happened |

The result is saved only while the worker still holds the lease. If the lease was lost meanwhile (the worker
stalled), the save is refused, a `stale` event records the discarded result, and reconciliation owns the
action.

**Reconciliation.** An action is reconciled when it is `unknown`, or when it is `executing` and its lease has
expired (its worker died). The executor first waits until in-flight requests can have landed
(`SETTLE_SECONDS`, by default the provider timeout). Then it looks the action up at the provider by its intent
key, up to 3 times:
- found, with the amount and currency of the action: `succeeded`, with the provider's reference;
- found, but for another amount or currency, or a Stripe refund that failed or was canceled: `awaiting_human`, with
  what the provider holds. It is not asked again and never sent again;
- the provider has no record: `ready` again, and the next attempt carries the same idempotency key;
- the provider cannot answer: `awaiting_human`. It is never retried blindly.

**Waiting for a person.** An action in `awaiting_human` can only be moved by a person's resolution on the case
page: **Check provider again** (one lookup, found: `succeeded`) or **Close as failed** (no provider call). The
resolution sets the transaction-local flag `twiceshy.resolved_by` (`actions.resolve`). Without it the trigger
refuses any move out of `awaiting_human`, and `succeeded` also needs the provider's reference (migration 009).
No worker, sweeper or auditor can move such an action, and it never goes back to `ready`. How to use the panel:
[OPERATIONS.md](OPERATIONS.md#cases-that-wait-for-a-person).

## Queue, leases and the safety net

**Jobs.** The `jobs` table is the queue. A claimed job carries a lease. A job that raises is put back with a
delay of `min(30, 2^attempts)` seconds; after 5 failed attempts it is dead. A plain "try later" (a rate limit,
or the settle wait) does not use up attempts. A dead job is never retried blindly: `pipeline.handle_dead_job`
moves its action to `awaiting_human` and its case to a person.

**Sweeper.** Every 10 s each worker runs `worker.sweep_all`, in this order:
1. **Poison jobs.** A job whose worker died every time it ran (5 deliveries, never finished) is buried and its
   work handed to a person. Without this, it would be delivered again forever.
2. **Lost jobs.** Every action that needs work (`ready`, `unknown`, or `executing` with an expired lease) and has
   no job gets one. This covers a lost enqueue and a worker or a whole service that died mid-action.
3. **Stuck cases.** A case still `investigating` or `reviewing` after 600 s goes to a person ("pipeline did not
   finish").
4. **Duplicate audit.** A while after an action succeeds (`AUDIT_AFTER_SECONDS`, 60 s), `twiceshy/audit.py`
   lists every record the provider holds for its intent key. One is right. More than one means the change
   happened more than once, and none means the provider lost it; either way the case goes to a person with the
   count. Each action is audited once. This exists for messages: the outbox has no idempotency key, so a
   message request that lands after the settle wait is sent twice, and the audit detects it.

**Housekeeping.** Every 10 minutes: visitor sandboxes idle for 24 hours are deleted, with everything in them,
and so are heartbeat rows and rate-limit windows older than a day.

## Models

`twiceshy/models.py` builds the model from `LLM_PROVIDER`:

| Provider | What it is |
|---|---|
| `replay` (default) | Outputs recorded from a real model (`recordings/`), played back in order |
| `scripted` | Hand-written outputs for automated tests, labelled "Scripted test model · not AI" |
| `ollama` | A local model through Ollama |
| `openrouter`, `claude` | Hosted models; the API addresses are pinned in `twiceshy/config.py` |

A replayed answer is used only if the request is the same as when it was recorded, apart from values that
differ between sandboxes (ids, timestamps, simulated charge ids). Otherwise replay refuses and the case goes to
a person; free text in replay mode goes to a person with a plain explanation (`twiceshy/recording.py`).
`python -m twiceshy.record` records new outputs, failures included.

Every model sits behind `FaultyLLM`, which serves the Break-it switch "Model returns rubbish". The prompts, the
schemas and the tool definitions (`twiceshy/agents/`) are part of each recorded request: changing any of them
makes the committed recordings refuse to replay until they are recorded again.

## Visitors and sandboxes

There is no login. The first page view creates a **sandbox**: its own copy of the fictional shop (eight orders
with payments and shipments), its own cases and actions, and its own Break-it switches
(`sandboxes.faults`). The sandbox id travels in a cookie signed with `SECRET_KEY`. Every query a visitor's
request makes filters by that sandbox, and an action from another sandbox is answered with 404. Reset purges
the sandbox and creates a new one. Rate limits, the CSRF token, the trusted proxy hops and the "Kill a worker
process now" rules are in [THREAT_MODEL.md](THREAT_MODEL.md).

A Break-it switch fires on the visitor's own cases only. Firing is an atomic decrement in Postgres, so two
worker processes can never both use a single shot, and each firing is written to the case's timeline.

## Data

| Table | What it holds |
|---|---|
| `sandboxes` | One per visitor, test or scoreboard case; its Break-it switches; last-seen time |
| `orders`, `payments`, `shipments` | The fictional shop, copied into each sandbox |
| `cases` | One customer request: status, the agents' outputs, the policy decision, model spend |
| `actions` | Refunds and messages: intent key, state, lease, attempts, provider reference, audit result |
| `events` | Append-only log of everything that happened; a trigger refuses updates and deletes, except a purge that opts in with `twiceshy.allow_purge` |
| `jobs` | The queue: kind, status, lease, attempts, next run time |
| `outbox.messages` | Messages the outbox service sent |
| `sim.charges`, `sim.refunds` | The simulated payment provider, which keeps idempotency keys forever |
| `scoreboard_runs`, `scoreboard_results` | Stored scoreboard runs, read by the Scoreboard page and the fault report |
| `worker_heartbeats` | One row per worker process: process id, host, last beat, exit reason |
| `daily_spend` | Model spend per day, for the daily cap |
| `rate_limits` | Fixed-window counters per bucket |
| `schema_migrations` | Which migrations have been applied |

Row-level security is on for every table, with no policies (migration 002): Supabase's public REST API sees
nothing. The app connects as the table owner. The migrations, one line each:
[OPERATIONS.md](OPERATIONS.md#migrations).

## Code map

| Module | Responsibility |
|---|---|
| `twiceshy/web/app.py`, `web/visitor.py`, `web/templates/` | Pages, middleware (sandbox cookie, CSRF, body limit, security headers), rate limits |
| `twiceshy/pipeline.py` | The case pipeline, budgets, case statuses, the resolve panel's actions |
| `twiceshy/agents/` | Prompts, output schemas and the read-only tools |
| `twiceshy/consistency.py`, `twiceshy/message_guard.py` | Proposal against evidence; the draft reply check |
| `twiceshy/rulecore.py` | The rules as pure functions: the refund policy and both state tables |
| `twiceshy/policy.py` | What the policy's inputs mean; asks `rules.py` |
| `twiceshy/rules.py`, `rust/rulecore-rs/` | Chooses the Python or the Rust version of the rules (`RULES_ENGINE`, Python by default); the Rust port ([RUST_MIGRATION.md](RUST_MIGRATION.md)) |
| `twiceshy/actions.py`, `twiceshy/states.py`, `twiceshy/intent.py` | Actions, their state machine and their intent keys |
| `twiceshy/executor.py` | Claim, execute, save under the lease, reconcile |
| `twiceshy/jobs.py`, `twiceshy/worker.py`, `twiceshy/supervisor.py` | The queue, the worker loop and the sweeper, the process supervisor |
| `twiceshy/audit.py` | The duplicate audit |
| `twiceshy/providers/` | Simulated payments, Stripe test mode, the outbox clients, fault injection |
| `twiceshy/switches.py` | Break-it switches |
| `twiceshy/models.py`, `twiceshy/llm.py`, `twiceshy/recording.py`, `twiceshy/record.py` | Model providers, replay and recording |
| `twiceshy/sandbox.py`, `twiceshy/samples.py` | Sandboxes and the fictional shop; the sample requests |
| `twiceshy/stripe_check.py` | The recovery check against real Stripe test mode |
| `twiceshy/scoreboard.py`, `twiceshy/fault_report.py` | The scoreboard and the naive agent; the fault report |
| `twiceshy/serve.py`, `twiceshy/migrate.py`, `twiceshy/config.py`, `twiceshy/logs.py` | Start-up, migrations, settings, logs |
| `scripts/verify.py` | `make verify` / `.\verify.ps1`: the 11 checks |
