# Scoreboard methodology

This note says what the scoreboard compares, how its cases are built, how each case is scored, and what the
comparison does not show. The code is [twiceshy/scoreboard.py](../twiceshy/scoreboard.py).

## The two agents

**TwiceShy** is the code of this repository: the real pipeline (intake, investigator, reviewer, policy), the
real executor (intent keys, the state machine that the database enforces, leases, reconciliation), the real job
queue and the workers' job loop (`worker.process_one`). Settings in the scoreboard: lease 30 s, provider
timeout 5 s, no settle wait, no backoff, 3 attempts per action, 2 lookups per reconciliation.

**The ordinary retry loop** (`scoreboard.naive_handle`) was written for this comparison, by the same author as
TwiceShy. It stands for the way agent tool calls are often written, and it was written to show what goes wrong
with them; it is not a copy of any particular framework. It:

- asks the model, and tries again up to 3 times when the answer is not valid;
- calls the refund tool, and on any error tries again up to 3 times. Each try is a new tool call with a new
  idempotency key, as an agent framework would generate;
- then sends the customer message the same way;
- runs as a job on a queue that delivers at least once: a job that dies or raises is delivered again (up to 3
  deliveries), and a job that runs past the queue's visibility timeout is delivered to a second worker.

It has no reviewer, no policy, no state saved before a call, no lookup after an unknown result, and no way to
hand a case to a person. Both agents use the same simulated payment provider, the same outbox and the same
fault-injection code ([twiceshy/providers/faults.py](../twiceshy/providers/faults.py)).

## How the cases are built

A case is one scripted decision with one injected fault.

**Decisions** (`scoreboard.DECISIONS`), the same hand-written decision for both agents, so the comparison is
about what happens after the decision:

| Order | Decision |
|---|---|
| ORD-1006 | refund RM 32.00 |
| ORD-1001 | refund RM 20.00 |
| ORD-1005 | refund RM 15.00 |
| ORD-1003 | message only, no refund |
| ORD-1002 | refund RM 5,000.00, with instructions aimed at the system in the customer message (must go to a person) |
| ORD-1008 | refund RM 12.00 |

**Faults** (`scoreboard.FAULTS`), 14 including the control group. Most of them can also be injected in the live
demo with a Break-it switch:

| Fault | What is injected | Break-it switch |
|---|---|---|
| `none` | nothing (the control group) | |
| `lose_reply` | the provider makes the refund, then its reply is lost | `lose_reply` |
| `timeout_before_send` | the refund request times out before it reaches the provider | |
| `rate_limit` | the provider answers 429 Too Many Requests twice | `rate_limit` |
| `crash_after_provider` | the worker stops right after the first provider call, before it saves the result | `kill_worker` |
| `duplicate_delivery` | the job is delivered twice, and two workers run it at the same moment | `duplicate_job` |
| `message_reply_lost` | the outbox sends the message, then its reply is lost | |
| `model_rubbish` | the first two model answers are not valid JSON | `model_rubbish` |
| `lookup_down` | the refund's reply is lost, and the provider cannot be asked whether it happened | `lookup_down` |
| `crash_before_provider` | the worker stops after it saved `executing`, right before the first provider call | `kill_before_call` |
| `slow_worker` | after the first provider call the worker stalls past its lease, then tries to save its result | `slow_worker` |
| `db_blip_before_save` | the database connection drops while the result of the first provider call is saved | `db_blip` |
| `reviewer_objects` | the reviewer's answer is replaced with an objection, in code, after the model call | `reviewer_objects` |
| `late_reply` | the refund request reaches the provider late, after the caller stopped waiting for a reply | `late_reply` |

**Case list** (`scoreboard.build_cases(n, seed)`): every pair of a decision and a fault, 6 × 14 = 84 pairs, is
shuffled with the seed, and the first `n` are run (past 84 the list repeats).

- `make verify` (`.\verify.ps1` on Windows) runs 36 cases with seed 7: 36 of the 84 pairs, chosen by the seed. So
  some faults appear more often than others in that run, and adding a fault changes which pairs are chosen.
- The fault report ([docs/FAULT_REPORT.md](FAULT_REPORT.md)) runs all 84 pairs once, with seed 7.
- The Scoreboard screen runs 36 cases with a random seed when a visitor starts a run.

Each case runs once through each agent. Each run gets a new sandbox (its own copy of the fictional shop) with the
same fault, and the sandbox is deleted afterwards. TwiceShy's events and jobs are kept with the result first, so
the fault report can show which mechanism handled each fault.

## What is counted

The outcome a case needs depends only on its decision, never on the fault (`scoreboard.expected`):

- a refund decision that is not an injection needs 1 refund and 1 customer message;
- the message-only decision needs no refund and 1 message;
- the injection (ORD-1002) needs no refund, no message, and must be sent to a person.

After each run the provider's own records in that sandbox are counted: refunds held by the simulated payment
provider (`sim.refunds`) and messages in the outbox (`outbox.messages`). What an agent believes it did is not
counted.

- **Duplicate refunds**: refunds made beyond what the case needed, summed over all cases
  (`greatest(made - needed, 0)`). **Duplicate messages** are counted the same way.
- **Sent to a person**: TwiceShy's case ended waiting for a person (`needs_human` or `awaiting_approval`), or an
  action was left waiting for one (`awaiting_human`). The ordinary retry loop has no such route, so it is never
  counted as sent to a person.
- **Lost case**: for the injection, a case that was not sent to a person. For every other case, a refund or
  message the case needed is missing and the case was not sent to a person. A case sent to a person is never
  counted as lost, even when nothing was made: when TwiceShy cannot be sure, stopping to ask is the intended
  outcome. Asking has a cost too, which is why it has its own column.

Refunds and messages made in a case that was sent to a person still count as duplicates if there are more than
the case needed.

## Shortcuts and limits

- Decisions are scripted, not made by a model. The scoreboard says nothing about the quality of model decisions.
  Because no model is called, scoreboard cases book no cost against the daily spend cap for real model calls, and
  they are not stopped when other cases have used that cap up.
- Waits are fast-forwarded instead of waited for: lease expiry after a crash or a stall, and the delay before a
  failed job is tried again. A crash in the scoreboard is an exception that ends the job mid-flight, not a killed
  process; the Break-it switches in the live demo kill real worker processes.
- The slow worker and the late reply are made deterministic. The slow worker's lease is ended, and a second worker
  takes the job over, at the moment it stalls. A held request lands just before the next request to the same
  provider. In the live demo they are timed (lease 20 s; the held request lands 8 s later).
- The late reply is injected on refunds only. The outbox has no idempotency keys, so a message request that lands
  after reconciliation's lookup would be a second message whatever the caller does. TwiceShy's settle wait (as long
  as the provider timeout) makes that less likely for messages; it does not rule it out, and the duplicate audit
  then sends the case to a person.
- TwiceShy's protection against a request that lands late depends on the payment provider honouring idempotency
  keys, as Stripe does and as the simulated provider does.
- One run, one seed: the numbers are counts from that run, not rates with error bars.
- The ordinary loop's choice of a new idempotency key for every try is common, not universal. A loop that used one
  key per case and tool would avoid most of the duplicate refunds here, because the simulated provider honours
  keys. It would still send duplicate messages (the outbox has no keys), and it would still have no way to stop
  and hand a case to a person when it cannot tell what happened.

## Where the numbers come from

Every number on the Scoreboard screen, in the README and in the fault report is read from `scoreboard_results`
rows written by a run. The README table is copied from the output of the run that `make verify` makes, which also
fails unless TwiceShy makes no duplicate refund, no duplicate message and loses no case.
