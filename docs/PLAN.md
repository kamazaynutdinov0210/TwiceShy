# TwiceShy — build plan

"AI agents retry. Money should not."

## Phases

| # | Phase | Done when | Status (23 Dec 2026) |
|---|-------|-----------|----------------------|
| 1 | Skeleton, database, empty page live | `/` and `/healthz` answer on the public URL; migration applied to Supabase | Built and committed. Migrations 001–005 applied to Supabase; public URL waits for the Render deploy |
| 2 | Executor, state machine, reconciliation, tests (no AI) | Crash/duplicate/unknown/limit tests pass against real Postgres | Done |
| 3 | Intake, Investigator, Reviewer agents + policy | Agents return schema-valid JSON; invalid JSON twice goes to a human; injection test passes | Done |
| 4 | Break-it switches + worker restart | Each switch reproducible per visitor; worker kill/restart recovers | Done (commit `922096c`) |
| 5 | Case screens + scoreboard | 30+ seeded cases run through naive agent and TwiceShy; numbers from real runs | Done (commit `483d6e2`): 36 cases, naive 8 duplicate refunds / 6 duplicate messages / 8 lost, TwiceShy 0 / 0 / 0 |
| 6 | Hardening, README, Mermaid diagram, video script, Devpost text | Fresh visitor can do the whole demo alone | Done locally (commit `94887ec`); `verify.ps1` 11/11 PASS |

Cut order if late: visual polish → message tool → Reviewer agent.
Never cut: executor, reconciliation, tests, live deploy. Nothing was cut.

## Hackathon upgrade (from 27 Dec 2026)

| # | Phase | Status |
|---|-------|--------|
| U2 | Critical fixes: code checks on every customer reply and no automatic reply to a suspicious request; duplicate audit and a precise guarantee in the docs; case statuses only move forward, plus a per-case time limit; unexpected pipeline errors go to a person at once; poison jobs are buried and handed to a person; daily cap on automatic refunds | Done 27 Dec: 186 tests pass; `verify.ps1` 11/11 PASS; scoreboard unchanged (TwiceShy 0 duplicate refunds, 0 duplicate messages, 0 lost, 14 to a person) |
| U3 | Orchestration: repeat-tool-call guard, code-only consistency checks, tokens/latency/cost per agent call | Done 27 Dec: the third identical lookup (same tool, same input, one attempt) stops the case and sends it to a person without another attempt; the recorded injection run now stops after 5 model calls instead of the 12-call step limit (a limit of one repeat would send the recorded lost-parcel run, which reads the order twice, to a person). Code checks each proposal against the evidence the investigator read: a refund that fails waits for a person, a reply is not sent. Every model call is logged with tokens, latency and cost and listed on the case page. 211 tests pass; `verify.ps1` 11/11 PASS; scoreboard unchanged (TwiceShy 0 duplicate refunds, 0 duplicate messages, 0 lost, 14 to a person) |
| U4 | Security: trusted proxy hops and global rate caps, limits on "kill worker", HSTS, threat model | Done 27 Dec: the client address comes from `X-Forwarded-For` only at the position the trusted proxies write (`TRUSTED_PROXY_HOPS`, 1 in `render.yaml`); uvicorn's own proxy support, which took the first and forgeable entry, is off. Global caps on new sandboxes (resets included), new cases and worker kills. "Kill now" never kills the last healthy worker (one decision at a time, under an advisory lock) and is limited per address and in total. HSTS on every HTTPS response. [THREAT_MODEL.md](THREAT_MODEL.md) lists what is and is not protected. The number of proxies on Render is an assumption, checked after deploy with the `visitor_new` log line. 250 tests pass; `verify.ps1` 11/11 PASS; scoreboard unchanged (TwiceShy 0 duplicate refunds, 0 duplicate messages, 0 lost, 14 to a person) |
| U5 | Fault report generated from real runs | Done 28 Dec: `uv run python -m twiceshy.fault_report` makes a scoreboard run with every fault and every scripted decision once (54 cases), then writes [FAULT_REPORT.md](FAULT_REPORT.md) only from what that run stored. For each fault it gives what was injected; both agents' duplicate refunds, duplicate messages, lost cases and cases sent to a person; and the mechanism, read from the events of an example case, which the scoreboard now keeps before it purges the case's sandbox. The sections follow `scoreboard.FAULTS`, so new faults appear on the next run; `--run-id` rebuilds the text from a stored run. Each run records its git commit (migration 008). The committed report is run `b7e71982`, seed 7, 54 cases: ordinary retry loop 12 duplicate refunds, 9 duplicate messages, 12 lost; TwiceShy 0, 0 and 0, with 18 sent to a person. Its header names `11e85ef-dirty`, because it was generated before this phase's commit. 256 tests pass; `verify.ps1` 11/11 PASS; scoreboard unchanged (TwiceShy 0 duplicate refunds, 0 duplicate messages, 0 lost, 14 to a person) |
| U6 | Demo: resolve panel for cases waiting for a person, six more Break-it faults, dashboard | Done 28 Dec: an action in `awaiting_human` shows a resolve panel on its case page: **Check provider again** (one lookup by the intent key; found → `succeeded` and the case goes on; never a second call) and **Close as failed** (no provider call). Migration 009 lets an action leave `awaiting_human` only through a person's resolution, only to `succeeded` (with a provider reference) or `failed`, never back to `ready`. Six more Break-it switches (11 in all), each also a scoreboard fault with a mechanism rule in the fault report: kill before the provider call, provider cannot be asked, slow worker with a stale result, database blip before the save, reviewer objection (injected in code after the model call; prompts and recordings unchanged), refund request that arrives late. `/dashboard` shows only the visitor's own sandbox: case outcomes, actions, faults fired and armed, model calls with tokens and cost. [SCOREBOARD_METHODOLOGY.md](SCOREBOARD_METHODOLOGY.md) says how the cases are built and counted. Scoreboard cases no longer book placeholder model cost against the daily spend cap, which about 30 scoreboard runs a day used to exhaust. The committed fault report is run `bf3c36ce`, seed 7, 84 cases: ordinary retry loop 21 duplicate refunds, 14 duplicate messages, 19 lost; TwiceShy 0, 0 and 0, with 27 sent to a person; its header names `37fbb13-dirty`. 294 tests pass; `verify.ps1` 11/11 PASS; the scoreboard's 36 cases now draw on 14 faults: ordinary retry loop 6 duplicate refunds, 6 duplicate messages, 8 lost; TwiceShy 0, 0 and 0, with 13 to a person |
| U7 | Docs: architecture, threat model, faults, benchmark, operations; final verify and Docker check | Done 28 Dec: [ARCHITECTURE.md](ARCHITECTURE.md), [FAULTS.md](FAULTS.md), [BENCHMARK.md](BENCHMARK.md) and [OPERATIONS.md](OPERATIONS.md), written from the code; they link [THREAT_MODEL.md](THREAT_MODEL.md) (U4), the fault report and the scoreboard methodology instead of repeating them. The README names the pages after the redesign (Overview, Cases, Break-it sandbox, Event log, Scoreboard), shows four screenshots and lists migrations 001 to 009; all twelve screenshots were taken again from the app running locally with the recorded model and simulated payments. [VIDEO_SCRIPT.md](VIDEO_SCRIPT.md) is a 5-minute walkthrough that sends each refund sample once, because a second request for an order already refunded in the same sandbox no longer matches the recorded model run and goes to a person; its path was walked over HTTP, in its order, on `d101a40`. [DEVPOST.md](DEVPOST.md) has recommendations for the form. Test tooling: tests use a database of their own (`twiceshy_test`, or `TEST_DATABASE_URL`) and clear today's model-spend counter when a run starts; `verify.ps1` keeps going when its output is redirected in Windows PowerShell 5.1; `test_health_page` passes on its own. The committed fault report is run `56de6a70`, seed 7, 84 cases: ordinary retry loop 21 duplicate refunds, 14 duplicate messages, 19 lost; TwiceShy 0, 0 and 0, with 27 sent to a person; its header names `97cc438`, a clean commit. On `d101a40`, which includes the desktop app commit `22f602e`, in a clean checkout: 334 tests pass; `verify.ps1` 11/11 PASS, the Docker image included; scoreboard unchanged (TwiceShy 0 duplicate refunds, 0 duplicate messages, 0 lost, 13 to a person) |

## Still open (owner only)

1. Create the GitHub repo and push.
2. Reset the Supabase database password; copy the **session pooler** URI.
3. Render Blueprint deploy; set `DATABASE_URL` in the Render dashboard (`SECRET_KEY` is generated,
   `LLM_PROVIDER=replay` and `PAYMENTS_PROVIDER=sim` come from `render.yaml`). Migrations 006 to 009 are applied on start.
   [OPERATIONS.md](OPERATIONS.md) lists the environment variables and the log lines to check.
4. Check `/healthz` on the public URL, then set the GitHub repository variable `TWICESHY_URL` to it so
   the keep-awake workflow stops the free plan from sleeping. Open the demo once and check the Render log:
   the `visitor_new` line should show `forwarded_for_entries=1`, matching `TRUSTED_PROXY_HOPS=1` from
   `render.yaml`. If it shows more, read the threat model before changing the setting.
5. Optional: a live model (`LLM_PROVIDER` + `OPENROUTER_API_KEY` or `TWICESHY_ANTHROPIC_API_KEY`) and Stripe
   test mode (`PAYMENTS_PROVIDER=stripe` + `STRIPE_SECRET_KEY`, `sk_test_`/`rk_test_` only).
6. Record the 5-minute video from [VIDEO_SCRIPT.md](VIDEO_SCRIPT.md) on the live URL; add the live URL and video
   link to the README and Devpost.
7. Fill in the Devpost form as "Devpost recommendations" in [DEVPOST.md](DEVPOST.md) describes, and submit before
   31 Dec 2026, 8:45 pm IST. The code freeze is midday 30 Dec.

Unproven until then: live OpenRouter/Claude calls, real Stripe, the Render free plan, migrations 006–009 on Supabase.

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
  at startup, tested against mocked responses only). Fault injection wraps either one.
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

`sha256("v1|shop|order|action_type|amount_minor|currency|case_id")`, built in code only. `UNIQUE` in the DB.
Sent to Stripe as `Idempotency-Key` and as `metadata.intent_key`; sent to the outbox as `metadata.intent_key`.
