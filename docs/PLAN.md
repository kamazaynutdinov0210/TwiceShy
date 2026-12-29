# TwiceShy — build plan

"AI agents retry. Money should not."

## Phases

| # | Phase | Done when | Status (23 Dec 2026) |
|---|-------|-----------|----------------------|
| 1 | Skeleton, database, empty page live | `/` and `/healthz` answer on the public URL; migration applied to Supabase | Built and committed. Migrations 001–005 applied to Supabase; public URL waits for the Render deploy |
| 2 | Executor, state machine, reconciliation, tests (no AI) | Crash/duplicate/unknown/limit tests pass against real Postgres | Done |
| 3 | Intake, Investigator, Reviewer agents + policy | Agents return schema-valid JSON; invalid JSON twice goes to a human; injection test passes | Done |
| 4 | Break-it switches + worker restart | Each switch reproducible per visitor; worker kill/restart recovers | Done |
| 5 | Case screens + scoreboard | 30+ seeded cases run through naive agent and TwiceShy; numbers from real runs | Done: 36 cases, naive 8 duplicate refunds / 6 duplicate messages / 8 lost, TwiceShy 0 / 0 / 0 |
| 6 | Hardening, README, Mermaid diagram, video script, Devpost text | Fresh visitor can do the whole demo alone | Done; `verify.ps1` 11/11 PASS |

Cut order if late: visual polish → message tool → Reviewer agent.
Never cut: executor, reconciliation, tests, live deploy. Nothing was cut.

## Hackathon upgrade (from 27 Dec 2026)

| # | Phase | Status |
|---|-------|--------|
| U2 | Critical fixes: code checks on every customer reply and no automatic reply to a suspicious request; duplicate audit and a precise guarantee in the docs; case statuses only move forward, plus a per-case time limit; unexpected pipeline errors go to a person at once; poison jobs are buried and handed to a person; daily cap on automatic refunds | Done 27 Dec: 186 tests pass; `verify.ps1` 11/11 PASS; scoreboard unchanged (TwiceShy 0 duplicate refunds, 0 duplicate messages, 0 lost, 14 to a person) |
| U3 | Orchestration: repeat-tool-call guard, code-only consistency checks, tokens/latency/cost per agent call | Done 27 Dec: the third identical lookup (same tool, same input, one attempt) stops the case and sends it to a person without another attempt; the recorded injection run now stops after 5 model calls instead of the 12-call step limit (a limit of one repeat would send the recorded lost-parcel run, which reads the order twice, to a person). Code checks each proposal against the evidence the investigator read: a refund that fails waits for a person, a reply is not sent. Every model call is logged with tokens, latency and cost and listed on the case page. 211 tests pass; `verify.ps1` 11/11 PASS; scoreboard unchanged (TwiceShy 0 duplicate refunds, 0 duplicate messages, 0 lost, 14 to a person) |
| U4 | Security: trusted proxy hops and global rate caps, limits on "kill worker", HSTS, threat model | Done 27 Dec: the client address comes from `X-Forwarded-For` only at the position the trusted proxies write (`TRUSTED_PROXY_HOPS`, 3 in `render.yaml` since the first deploy showed three entries); uvicorn's own proxy support, which took the first and forgeable entry, is off. Global caps on new sandboxes (resets included), new cases and worker kills. "Kill now" never kills the last healthy worker (one decision at a time, under an advisory lock) and is limited per address and in total. HSTS on every HTTPS response. [THREAT_MODEL.md](THREAT_MODEL.md) lists what is and is not protected. The number of proxies on Render was read after the deploy from the `visitor_new` log line. 250 tests pass; `verify.ps1` 11/11 PASS; scoreboard unchanged (TwiceShy 0 duplicate refunds, 0 duplicate messages, 0 lost, 14 to a person) |
| U5 | Fault report generated from real runs | Done 28 Dec: `uv run python -m twiceshy.fault_report` makes a scoreboard run with every fault and every scripted decision once (54 cases), then writes [FAULT_REPORT.md](FAULT_REPORT.md) only from what that run stored. For each fault it gives what was injected; both agents' duplicate refunds, duplicate messages, lost cases and cases sent to a person; and the mechanism, read from the events of an example case, which the scoreboard now keeps before it purges the case's sandbox. The sections follow `scoreboard.FAULTS`, so new faults appear on the next run; `--run-id` rebuilds the text from a stored run. Each run records its git commit (migration 008). This phase's report was run `b7e71982`, seed 7, 54 cases: ordinary retry loop 12 duplicate refunds, 9 duplicate messages, 12 lost; TwiceShy 0, 0 and 0, with 18 sent to a person. 256 tests pass; `verify.ps1` 11/11 PASS; scoreboard unchanged (TwiceShy 0 duplicate refunds, 0 duplicate messages, 0 lost, 14 to a person) |
| U6 | Demo: resolve panel for cases waiting for a person, six more Break-it faults, dashboard | Done 28 Dec: an action in `awaiting_human` shows a resolve panel on its case page: **Check provider again** (one lookup by the intent key; found → `succeeded` and the case goes on; never a second call) and **Close as failed** (no provider call). Migration 009 lets an action leave `awaiting_human` only through a person's resolution, only to `succeeded` (with a provider reference) or `failed`, never back to `ready`. Six more Break-it switches (11 in all), each also a scoreboard fault with a mechanism rule in the fault report: kill before the provider call, provider cannot be asked, slow worker with a stale result, database blip before the save, reviewer objection (injected in code after the model call; prompts and recordings unchanged), refund request that arrives late. `/dashboard` shows only the visitor's own sandbox: case outcomes, actions, faults fired and armed, model calls with tokens and cost. [SCOREBOARD_METHODOLOGY.md](SCOREBOARD_METHODOLOGY.md) says how the cases are built and counted. Scoreboard cases no longer book placeholder model cost against the daily spend cap, which about 30 scoreboard runs a day used to exhaust. This phase's fault report was run `bf3c36ce`, seed 7, 84 cases: ordinary retry loop 21 duplicate refunds, 14 duplicate messages, 19 lost; TwiceShy 0, 0 and 0, with 27 sent to a person. 294 tests pass; `verify.ps1` 11/11 PASS; the scoreboard's 36 cases now draw on 14 faults: ordinary retry loop 6 duplicate refunds, 6 duplicate messages, 8 lost; TwiceShy 0, 0 and 0, with 13 to a person |
| U7 | Docs: architecture, threat model, faults, benchmark, operations; final verify and Docker check | Done 28 Dec: [ARCHITECTURE.md](ARCHITECTURE.md), [FAULTS.md](FAULTS.md), [BENCHMARK.md](BENCHMARK.md) and [OPERATIONS.md](OPERATIONS.md), written from the code; they link [THREAT_MODEL.md](THREAT_MODEL.md) (U4), the fault report and the scoreboard methodology instead of repeating them. The README names the pages after the redesign (Overview, Cases, Break-it sandbox, Event log, Scoreboard), shows four screenshots and lists migrations 001 to 009; all twelve screenshots were taken again from the app running locally with the recorded model and simulated payments. [VIDEO_SCRIPT.md](VIDEO_SCRIPT.md) is a 5-minute walkthrough that sends each refund sample once, because a second request for an order already refunded in the same sandbox no longer matches the recorded model run and goes to a person; its path was walked over HTTP, in its order. [DEVPOST.md](DEVPOST.md) has recommendations for the form. Test tooling: tests use a database of their own (`twiceshy_test`, or `TEST_DATABASE_URL`) and clear today's model-spend counter when a run starts; `verify.ps1` keeps going when its output is redirected in Windows PowerShell 5.1; `test_health_page` passes on its own. The committed fault report is run `99bf895d` on commit `b3766f8`, seed 7, 84 cases: ordinary retry loop 21 duplicate refunds, 14 duplicate messages, 19 lost; TwiceShy 0, 0 and 0, with 27 sent to a person. In a clean checkout with the desktop app: 334 tests pass; `verify.ps1` 11/11 PASS, the Docker image included; scoreboard unchanged (TwiceShy 0 duplicate refunds, 0 duplicate messages, 0 lost, 13 to a person) |
| U8 | Audit before the freeze: correctness, security and claims | Done 29 Dec: a refund found at the provider counts as success only with the right amount and currency, and not when Stripe marked it failed or canceled; before, any refund with the intent key was taken as done. Odd form input (a NUL byte, too many fields, a non-ASCII token or cookie, strange digits) gets a clear answer instead of a server error, and a body without a length is cut off at 16 KB instead of being read whole. `/livez`, and the backlog in `/healthz`. `python -m twiceshy.stripe_check` runs the recovery against Stripe test mode; it has been run against a fake Stripe only. The test that expected one proxy hop was corrected to three. 379 tests pass; `verify.ps1` 11/11 PASS |

## Still open (owner only)

1. Push `main`. Render deploys it by itself.
2. Check `/healthz` on the public URL: nine migrations, `worker_alive` true.
3. Check that the answer has a `Strict-Transport-Security` header. Without it the app does not see that visits use
   HTTPS, and its cookies are not marked `Secure`.
4. Set the GitHub repository variable `TWICESHY_URL` to the public URL, if it is not set yet, so
   the keep-awake workflow stops the free plan from sleeping. Open the demo once and check the Render log:
   the `visitor_new` line should show `forwarded_for_entries=3`, matching `TRUSTED_PROXY_HOPS=3` from
   `render.yaml`, and `forwarded_proto_entries` of at least 1. If not, read the threat model before changing
   the setting.
5. Optional: a live model (`LLM_PROVIDER` + `OPENROUTER_API_KEY` or `TWICESHY_ANTHROPIC_API_KEY`) and Stripe
   test mode: `uv run python -m twiceshy.stripe_check` with your own `STRIPE_SECRET_KEY` (`sk_test_`/`rk_test_` only),
   then commit the `docs/STRIPE_CHECK.md` it writes.
6. Record the 5-minute video from [VIDEO_SCRIPT.md](VIDEO_SCRIPT.md) on the live URL; add the live URL and video
   link to the README and Devpost.
7. Fill in the Devpost form as "Devpost recommendations" in [DEVPOST.md](DEVPOST.md) describes, and submit before
   31 Dec 2026, 8:45 pm IST. The code freeze is midday 30 Dec.

Unproven until then: live OpenRouter/Claude calls, real Stripe, and the HTTPS header on Render.

## Key design choices (plain English)

- **Plain SQL with psycopg 3, no ORM.** Row locks, `SKIP LOCKED` and unique constraints are the heart of the
  product; writing them as SQL keeps them visible to judges and to us.
- **Postgres is the queue.** A `jobs` table claimed with `FOR UPDATE SKIP LOCKED` plus a lease that expires.
  No Redis: one fewer moving part, and the job and the action state commit in the same transaction.
- **Sandboxes isolate visitors.** Every mutable row carries `sandbox_id`. Each visitor (cookie), each scoreboard
  run and each test gets its own sandbox with its own copy of the fictional seed data and its own fault switches.
  Reset = delete the sandbox and reseed.
- **Money in minor units** (`bigint` sen), currency `MYR`. No floats anywhere near money.
- **The event log is append-only**, enforced by a trigger, not by convention. Only a sandbox purge
  (reset/cleanup) may delete, and it must set a session flag to do so.
- **Provider behind an interface.** Simulated payments by default; a Stripe test-mode adapter (key prefix checked
  at startup, tested against a fake Stripe only until `stripe_check` has run). Fault injection wraps either one.
- **Model provider chosen by `LLM_PROVIDER`:** `replay` (default; recorded outputs of a real model), `scripted`
  (tests only, labelled not AI), `ollama`, `openrouter`, `claude`. A missing key stops startup; no silent fallback.
- **Worker inside the free web service.** A supervisor runs workers as separate OS processes and restarts them;
  the Break-it switch really kills one.
- **Outbox is a separate tiny HTTP service** (mounted at `/outbox`, own schema `outbox`, bearer token) with no
  idempotency, only search.

## Database schema

See [`migrations/001_init.sql`](../migrations/001_init.sql) — that file is the source of truth.

```
sandboxes ──< orders ──< payments
    │            └─────< shipments
    ├──< cases ──< actions ──< events (append-only, also case-level timeline)
    │       └────< events
    ├──< jobs (queue, leases)
    └──< outbox.messages (message service, no idempotency)
scoreboard_runs ──< scoreboard_results
daily_spend, rate_limits (demo safety)
```

### Action state machine

```
proposed ──► awaiting_approval ──► ready ──► executing ──► succeeded
    │               │                            ├───────► failed
    │               └──► rejected                └───────► unknown ──► (reconcile)
    └──► ready (policy auto-approves)                             found      → succeeded
    └──► rejected (policy/reviewer)                               absent     → ready (same idempotency key)
                                                                  can't tell → awaiting_human
```

`executing` is committed **before** the provider call. A worker that finds an `executing` action with an
expired lease never calls the provider again blindly: it moves the action to `unknown` and reconciles.

### Intent key

SHA-256 of the JSON array `["twiceshy-intent-v1", shop, order, action_type, amount_minor, currency, case_id]`,
built in code only (`twiceshy/intent.py`). `UNIQUE` in the DB.
Sent to Stripe as `Idempotency-Key` and as `metadata.intent_key`; sent to the outbox as `metadata.intent_key`.
