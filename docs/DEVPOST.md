# TwiceShy: Devpost text

**Tagline:** AI agents retry. Money should not.

## Problem

AI agents are being trusted with actions that move money and message customers. Their tool calls fail in a
dangerous way: the payment provider makes the refund, and then the reply is lost, the worker crashes before
saving the result, or the queue delivers the job twice. The natural reaction, which every agent framework and job
queue makes, is to retry, and the customer is refunded twice or messaged five times. Better prompts cannot fix
this, because the bug is not in the model.

## Solution

TwiceShy handles refund and order-problem requests for a small online shop. Three agents (Intake, an
Investigator with read-only tools, and a Reviewer with a fresh context) gather evidence and propose a fix as
strict JSON. They cannot change anything. Code decides: a policy written as code checks the refund ceiling and
sends anything risky to a human. A deterministic executor then performs the action. A refund is never made
twice, and a receipt shows how many records the provider holds for the action. Customer replies pass code checks
(no links, phone numbers, requests for card details or codes, no amount except the refund made); a duplicate
message, possible when a request to the outbox lands late, is caught by an audit and sent to a person.

## How it works

- **Intent key:** a hash of shop, order, action, amount, currency and case, built by code and protected by a
  unique constraint. Sent as the idempotency key and stored in the provider's metadata.
- **State machine in the database:** proposed → awaiting approval → ready → executing → succeeded / failed /
  unknown, enforced by a trigger, with an append-only event log. "Executing" is committed before the provider call.
- **Reconciliation:** an unknown result is never retried blindly. Found → succeeded; confirmed absent → retry with
  the same key; can't tell → human.
- **No double work:** row locks plus expiring leases; a Postgres job queue with `SKIP LOCKED`; a sweeper that
  recovers work from dead workers.
- **Bounded AI:** schema-validated output, invalid twice → human, step, cost and time limits per case, a daily
  spend cap, a daily cap on automatic refunds, customer text escaped and treated as data, and code checks on
  every reply before it reaches a customer. Any unexpected error hands the case to a person at once.
- **Duplicate audit:** 60 s after each success, code counts the provider's records for the intent key; more than
  one sends the case to a person.
- **Break it yourself:** each visitor gets an isolated sandbox with eleven fault switches, including two that
  really kill the worker process (mid-action, and before the provider call), one that stalls a worker past its
  lease, one that drops the database connection while a result is saved, and one that holds a refund request back
  so it reaches the provider late. The Overview and the Event log show the visitor's own sandbox: case outcomes,
  actions, the faults that fired, and every model call with its tokens and cost.
- **A person closes what code cannot:** an action whose result nobody can tell waits for a person, who can ask the
  provider again (one lookup by the intent key, never a second call) or close it as failed. The database lets only
  that resolution move such an action.

Stack: Python, FastAPI, Postgres (Supabase), supervised worker processes, plain HTML. Model providers behind one
interface: replayed recordings of a real model (default, no key), local Ollama, OpenRouter or Claude.

## Challenges

- Getting "never twice" right needs the order of writes to be exact: commit "executing" before the call, and
  make sure a late reply from a worker that lost its lease cannot overwrite the truth.
- Being honest about what can be guaranteed: the outbox has no idempotency key, so a request that lands after
  the settle wait can still send a second message. TwiceShy detects that with an audit and hands the case to a
  person, instead of claiming exactly-once.
- Running a background worker on a free host with no worker service: a supervisor inside the web service runs
  workers as separate processes and restarts them, and the Break-it kill switch really kills one.
- A public demo without an API key, without faking AI: we recorded a real local model's outputs and replay them
  only when every request matches the recording; anything else goes to a human.
- Being fair to the baseline: the naive agent is an ordinary retry loop with backoff, not a straw man.

## Results

<!-- results:start -->
On 36 scripted cases with injected faults (lost replies, timeouts, 429s, a worker dying before or after the
provider call, a worker stalling past its lease, a database blip while a result is saved, duplicate job delivery,
rubbish model output, a reviewer objection, a refund request that reaches the provider late, a provider that cannot
be queried), run for real on 29 December 2026:

| | Duplicate refunds | Duplicate messages | Lost cases | Sent to a human |
|---|---|---|---|---|
| Ordinary retry loop | 6 | 6 | 8 | 0 |
| TwiceShy | 0 | 0 | 0 | 13 |

`make verify` (no keys) also kills a real worker process mid-refund and the whole service mid-refund: in both
cases reconciliation finds the refund and the provider holds exactly one refund for the intent key. 379 automated
tests pass, including 60 runs with a model that returns random and hostile output.
<!-- results:end -->

## What's next

- Run the Stripe test-mode adapter against real Stripe and seed real test charges per sandbox.
- Re-record the demo with a stronger model, and run live with a hosted model.
- More action types (store credit, reshipments) and more providers, each with a lookup for reconciliation.
- Reconciliation reports for the shop owner, and alerting when cases wait for a human.

## Devpost recommendations

Notes for filling in the Devpost form. They are not part of the text above.

**Fields**
- Name: TwiceShy. Tagline: "AI agents retry. Money should not."
- Story: the sections above, from Problem to What's next, as they are.
- Try it out: the live Render URL and the GitHub repository. Add them only once both are public and `/healthz`
  answers 200.
- Video: <https://youtu.be/nizUnZEwEDc>, the finished product demo (2:59, public, [how it was made](../video-production/README.md)).
- Built with: only what the code uses: python, fastapi, postgresql, supabase, render, docker, pydantic,
  psycopg, jinja2, uvicorn, ollama. Name OpenRouter, Claude and Stripe only with their status (adapters tested
  against mocked responses; not run live for this submission).

**Image gallery**, in this order, from [screenshots/](screenshots/):
1. `01-overview-desktop.jpg`: the visitor's own sandbox at a glance.
2. `03-agent-flow-and-approval.jpg`: three agents propose, the policy in code sends the refund to a person.
3. `04-execution-exactly-once.jpg`: the receipt from the provider, one refund for the intent key.
4. `06-break-it-armed-switch.jpg`: a fault switch armed in the visitor's sandbox.
5. `05-reconciliation-indeterminate.jpg`: the provider cannot be asked; the action waits for a person.
6. `07-scoreboard.jpg`: the ordinary retry loop and TwiceShy on the same faults.

**Before submitting**
- Copy the Results block above from the final `make verify` output: the scoreboard numbers, the date and the
  test count. Never round or estimate them.
- Keep the claims inside README, "What is guaranteed": refunds are never made twice while the provider honours
  idempotency keys; a duplicate message is detected, not always prevented. Do not claim exactly-once in
  general, and do not claim high availability: it is one free Render service.
- Say up front that the demo needs no login, that each visitor gets a private sandbox, that the model is a
  recorded run of a real model and that payments are simulated.
- Say that the free plan may take about a minute to wake up on the first visit, unless the keep-awake
  workflow is on.
- A short path for judges: send *Broken mug*; send *Lost parcel* and leave it waiting for approval; arm
  **Kill the worker mid-action** and send *Late delivery, RM 20 goodwill*; arm **Provider cannot be asked**,
  approve the lost parcel and press **Check provider again** when it waits for you; open the Scoreboard. Each
  refund sample works once per sandbox: a second request for an order that was already refunded no longer
  matches the recorded model run, so it goes to a person.
