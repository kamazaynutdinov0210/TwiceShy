# Faults

Every fault that can be injected into TwiceShy, where it is injected, and the path the system takes through
it. Read from the code. Related pages:

- [FAULT_REPORT.md](FAULT_REPORT.md): measured results, fault by fault, generated from a stored scoreboard run.
- [SCOREBOARD_METHODOLOGY.md](SCOREBOARD_METHODOLOGY.md): how the scoreboard cases are built and counted.
- [ARCHITECTURE.md](ARCHITECTURE.md#the-executor): the executor, leases and reconciliation these paths use.
- The README's [Failure handling](../README.md#failure-handling) table: one line per failure, including the
  model and policy failures that are not injected here.

## Where faults come from

- **Break-it switches** (`twiceshy/switches.py`). A visitor arms them on the Break-it sandbox page. They fire on
  that visitor's own cases only. A switch fires a set number of times ("shots", 1 unless stated), then
  disarms itself. Each firing is an atomic decrement in Postgres and is written to the case timeline as a
  `fault` event with the actor `break-it`.
- **Scoreboard faults** (`FAULTS` in `twiceshy/scoreboard.py`). Fourteen faults, each run with six scripted
  decisions, through the ordinary retry loop and through TwiceShy. Eleven of them are the same faults as a
  Break-it switch.
- **Tests.** `FaultyProvider` (`twiceshy/providers/faults.py`) takes a dictionary of faults, and the executor
  takes hooks (`executor.Hooks`) that can raise `SimulatedCrash` at three points: before the provider call,
  after it, and while the result is saved.
- **"Kill a worker process now"** on the Break-it page kills a real worker process at once, whatever it is doing.
  It never kills the last healthy worker; its rules and limits are in
  [THREAT_MODEL.md](THREAT_MODEL.md#2-abuse-and-running-out-of-shared-resources).

## The Break-it switches

| Group on the page | Switch | Key | Injected in | Scoreboard fault |
|---|---|---|---|---|
| Provider and network | Lose the provider's reply after success | `lose_reply` | `FaultyProvider.execute`, after the provider made the change | `lose_reply` |
| Provider and network | Provider returns 429 (2 shots) | `rate_limit` | `FaultyProvider.execute`, before the call | `rate_limit` |
| Provider and network | Provider cannot be asked | `lookup_down` | `FaultyProvider`: the reply is lost, then the next 3 lookups for that action are refused | `lookup_down` |
| Provider and network | Refund request arrives late | `late_reply` | `FaultyProvider.execute`: the refund request is held back (refunds only) | `late_reply` |
| Worker and database | Kill the worker mid-action | `kill_worker` | Worker hook after the provider call: the process exits with code 137 | `crash_after_provider` |
| Worker and database | Kill the worker before the provider call | `kill_before_call` | Worker hook before the provider call, after `executing` was saved: exit 137 | `crash_before_provider` |
| Worker and database | Slow worker | `slow_worker` | Worker hook after the provider call: it stalls until another worker took the action over | `slow_worker` |
| Worker and database | Database blip before the save | `db_blip` | Worker hook: the transaction that saves the provider's result fails | `db_blip_before_save` |
| Job queue | Deliver the job twice | `duplicate_job` | `jobs.enqueue`: the next `execute_action` job is inserted twice | `duplicate_delivery` |
| Models | Model returns rubbish | `model_rubbish` | `FaultyLLM`: the next model call returns text that is not valid JSON | `model_rubbish` (2 shots) |
| Models | Reviewer objects | `reviewer_objects` | `pipeline._review`: the Reviewer's answer is replaced with an objection after the model call | `reviewer_objects` |

The provider switches act on the next provider call in the sandbox, whether it is a refund or a message,
except `late_reply`, which only holds refunds. To see a switch act on a refund, arm it and then send a sample
that is refunded without approval: "Broken mug (RM 32.00)" or "Late delivery, RM 20 goodwill". The lost parcel
(RM 89.00) waits for the Approve button first, so a switch armed while it waits acts on its refund once it is
approved. Each of these orders can be refunded once per sandbox: a second request for an order that was already
refunded reads a different refund history, no longer matches the recorded model run, and goes to a person before
any refund is made. **Reset my sandbox** starts again with fresh shop data.

Recovery after a worker fault waits for the lease to run out (`WORKER_LEASE_SECONDS`, 20 s) and for the next
sweep (every 10 s), so the case page needs that long before it shows the outcome.

## The path through each fault

In each path, "lookup" means the executor asks the provider for the action by its intent key, after the
settle wait (`SETTLE_SECONDS`, by default the provider timeout, 5 s), up to 3 times.

**No fault** (`none`). The baseline: `ready`, `executing` (saved before the call), `succeeded`. Tests:
`test_happy_path_refunds_exactly_once`, `test_executing_is_saved_before_provider_call`.

**Reply lost after success** (`lose_reply`). The provider made the refund; the reply never arrives
(`ProviderUnknown`). `executing` → `unknown` → lookup finds it → `succeeded`. One refund, no second call. Tests:
`test_lost_reply_after_success_is_reconciled`, `test_lose_reply_switch_through_the_executor_gives_one_refund`,
`test_stripe_lost_reply_is_reconciled_with_one_refund`.

**Timeout before the request is sent** (`timeout_before_send`, scoreboard and tests only). The request never
reached the provider, but the caller cannot know that. `executing` → `unknown` → lookup finds nothing → `ready`
→ sent again with the same idempotency key → `succeeded`. Test: `test_confirmed_absent_retries_with_same_key`.

**429 Too Many Requests** (`rate_limit`, 2 shots). Nothing happened at the provider. `executing` → `ready` with a
backoff, twice; the third attempt succeeds, with the same key. A retry budget of 3 attempts bounds this: a
third 429 would send the action to `awaiting_human`. Tests: `test_rate_limited_then_retried_with_same_key`,
`test_rate_limit_switch_backs_off_then_succeeds`, `test_retry_budget_exhausted_goes_to_human`.

**Worker killed after the provider call** (`kill_worker`, scoreboard `crash_after_provider`). The process exits
with code 137 after the refund was made and before the result was saved. The supervisor starts a new worker.
The action stays `executing` until its lease runs out; then the sweeper gives it a reconcile job, the claim
moves it to `unknown`, and the lookup finds the refund: `succeeded`. Tests:
`test_crash_after_provider_call_then_recover`, `test_supervisor_restarts_a_killed_worker`, and the verify check
"Break-it: kill worker mid-action (real process exit), supervisor restart, exactly one refund".

**Worker killed before the provider call** (`kill_before_call`, scoreboard `crash_before_provider`). The process
exits after `executing` was committed and before the call. Same path, but the lookup finds nothing: `ready`, then
the refund is made once, with the same key. Tests: `test_crash_before_provider_call_then_recover`,
`test_kill_before_call_switch_stops_the_worker_before_the_provider`.

**Slow worker** (`slow_worker`). After the provider call the worker stalls until its lease has run out and
another worker has taken the action over (it gives up waiting after the lease plus 30 s). The other worker
reconciles and finds the refund: `succeeded`. Then the slow worker tries to save its result; it no longer holds
the lease, so the save is refused and a `stale` event records the discarded result. Tests:
`test_late_worker_result_is_discarded_not_doubled`, `test_live_lease_is_not_stolen`,
`test_slow_worker_switch_its_late_result_is_discarded`.

**Database blip while the result is saved** (`db_blip`, scoreboard `db_blip_before_save`). The save
transaction fails and is rolled back, so the action stays `executing`. The job fails (a `job_failed` log line
and a traceback, as expected) and goes back to the queue. Once the lease has run out, reconciliation finds the
refund: `succeeded`, with no second call. Tests: `test_crash_before_saving_result_rolls_back_then_recover`,
`test_db_blip_switch_rolls_the_save_back_and_reconciliation_finds_the_refund`.

**The same job delivered twice at once** (`duplicate_job`, scoreboard `duplicate_delivery`). Two workers claim two
jobs for one action at the same moment. The executor reads the action under a row lock: the first worker moves
it to `executing` with a lease, and the second finds a live lease and reports `busy` without calling the
provider. Tests: `test_same_action_two_workers_same_moment`, `test_same_job_delivered_twice_same_moment`,
`test_duplicate_job_switch_enqueues_twice_and_still_refunds_once`, `test_job_claims_never_overlap`.

**Message reply lost** (`message_reply_lost`, scoreboard; the `lose_reply` switch does the same when the next
provider call is a message). The outbox sent the message; the reply was lost. `unknown` → the outbox is searched
by the intent key → found → `succeeded`. One message. The outbox has no idempotency key on purpose, so this rests
on the settle wait and the search; a request that lands after them is caught by the duplicate audit instead
(see below). Tests: `test_lost_message_reply_is_reconciled_without_duplicate`,
`test_executor_over_http_outbox_with_lost_reply_sends_one_message`, `test_outbox_has_no_idempotency_by_design`.

**Model returns rubbish** (`model_rubbish`; the scoreboard fault fires twice). The next model call returns text
that is not valid JSON, without asking the model. Once: schema validation rejects it and the call is tried
again. Twice: the case goes to a person. Choose "twice" when you arm the switch to see the second. Tests:
`test_model_rubbish_switch`, `test_invalid_once_then_valid_recovers`, `test_invalid_model_output_twice_goes_to_human`,
`test_schema_violation_counts_as_invalid`.

**Provider cannot be asked** (`lookup_down`). The provider made the refund, the reply was lost, and the next 3
lookups for that action are refused. `unknown` → 3 failed lookups → `awaiting_human`, and the case goes to a
person. It is not retried blindly. On the case page, **Check provider again** makes one lookup: it finds the
refund, the action becomes `succeeded`, and the customer reply is queued. Turning the switch off also ends the
refused lookups. Tests: `test_unknown_and_provider_cannot_be_queried_goes_to_human`,
`test_lookup_down_switch_waits_for_a_person_who_then_finds_the_refund`,
`test_turning_lookup_down_off_also_ends_the_refused_lookups`, `test_check_again_finds_the_refund_and_finishes_the_case`.

**Reviewer objects** (`reviewer_objects`). The Reviewer's answer is replaced in code with an objection, after the
model call; the prompt and the call are unchanged. The policy then does not approve the refund on its own: the
case waits in `awaiting_approval` for a person's Approve or Reject. Test:
`test_reviewer_objects_switch_replaces_the_answer_after_the_model_call`.

**Refund request arrives late** (`late_reply`). The refund request is held back and the caller gets no reply in
time (`ProviderUnknown`). The request reaches the provider later: `LATE_REPLY_SECONDS` (8 s) later in the live
demo, after the worker gave up waiting. The action goes `unknown` and is reconciled. If the lookup finds nothing
yet, the refund is sent again, but with the same idempotency key, so whichever request lands second changes
nothing: the provider keeps one refund. A `fault` event records the late arrival and how many refunds the
provider holds for the key. Messages are left alone, because the outbox has no idempotency key and a late
message would always be a second message. Tests:
`test_late_reply_switch_lands_late_and_the_provider_keeps_one_refund`, `test_late_reply_switch_is_for_refunds_only`.

## Faults that are handled but not injected from the demo

| Fault | What happens | Tests |
|---|---|---|
| The provider definitely refuses | `failed`; the case goes to a person | `test_provider_rejection_is_final` |
| The provider call raises an error nobody classified | Treated as `unknown`, never as "it did not happen" | `test_unexpected_exception_is_treated_as_unknown` |
| A refund is larger than what is still refundable when it runs | `rejected` by the executor, under a lock on the order | `test_amount_above_order_total_is_rejected_by_executor`, `test_two_cases_for_one_order_cannot_refund_more_than_paid` |
| An action waiting for approval | Never executed until a person approves | `test_awaiting_approval_is_never_executed` |
| A job's lease expires | The job is delivered again | `test_expired_job_lease_is_redelivered` |
| A job that kills its worker every time | Buried after 5 deliveries; its action waits for a person | `test_job_that_keeps_killing_its_worker_is_buried_and_handed_to_a_human` |
| A job that raises every time | Dead after 5 attempts; its action or case goes to a person | `test_job_that_fails_until_dead_is_handed_to_a_human`, `test_dead_run_case_job_hands_the_case_to_a_human` |
| An error or a database blip in the middle of the pipeline | The case goes to a person at once | `test_unexpected_error_mid_pipeline_goes_to_a_human_at_once`, `test_database_blip_mid_pipeline_goes_to_a_human_at_once` |
| The agents finish after the case went to a person | Their proposal is not applied | `test_sweeper_handoff_is_final_even_if_the_agents_finish_later` |
| A message request lands after the settle wait | The second message cannot be stopped; the audit finds 2 records and sends the case to a person | `test_a_message_that_lands_after_the_settle_wait_is_caught_by_the_audit` |
| The provider cannot be searched during the audit | The audit waits and tries again on a later sweep | `test_audit_waits_while_the_provider_cannot_be_searched` |
| The whole service is killed in the middle of an action | On restart the sweeper finds the expired lease and reconciles | verify check "whole service killed mid-action, restarted, recovers with exactly one refund" |

## What is not covered

- A provider that offers neither idempotency keys nor a way to search. TwiceShy cannot tell whether such a
  change happened, so it hands the action to a person; it cannot prevent a duplicate there.
- A request that lands after the duplicate audit. Each action is audited once.
- A refund that lands at the provider after a person pressed **Close as failed**. The audit only checks
  actions that succeeded, so such a refund would not be noticed. [OPERATIONS.md](OPERATIONS.md#cases-that-wait-for-a-person)
  says when closing is safe.
