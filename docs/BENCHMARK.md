# Benchmark

TwiceShy's benchmark is the scoreboard: the same customer requests, with the same injected faults, through two
agents. One is an ordinary retry loop, written for this comparison the way most agent tool calls are written.
The other is TwiceShy's real pipeline, policy, executor, leases and reconciliation. Both get the same scripted
decision for each case, so the comparison is about what happens after the decision. The provider code, the
database, the crashes and the concurrent duplicate jobs are real.

This page says how to run it and what the numbers are. It does not repeat:

- [SCOREBOARD_METHODOLOGY.md](SCOREBOARD_METHODOLOGY.md): the two agents, how the cases are built, what counts
  as a duplicate, a lost case and a case sent to a person, and the shortcuts.
- [FAULT_REPORT.md](FAULT_REPORT.md): one run broken down fault by fault, with the mechanism that handled each.
- [FAULTS.md](FAULTS.md): what each fault injects and the path TwiceShy takes through it.

## What is measured

Each case is one of 6 scripted decisions paired with one of 14 faults (`DECISIONS` and `FAULTS` in
`twiceshy/scoreboard.py`), so there are 84 different pairs. The seed shuffles them; a run takes the first *n*.
After each case the provider's own records are counted: the refunds the simulated payment provider holds and
the messages in the outbox. Four numbers come out per agent:

| Column | Meaning |
|---|---|
| Duplicate refunds | Refunds made beyond what the case needed, summed over the cases |
| Duplicate messages | The same, for customer messages |
| Lost cases | Something the case needed is missing and nobody was asked to look |
| Sent to a person | TwiceShy stopped and handed the case, or an action, to a person |

"Sent to a person" is TwiceShy's cost: when it cannot be sure, it stops and asks instead of guessing.

## Three ways to run it

| Command | Cases | Seed | Where the result goes |
|---|---|---|---|
| `make verify` (Windows: `.\verify.ps1`), check 4 of 11 | 36 | 7 | Printed; the check fails unless TwiceShy has no duplicate refund, no duplicate message and no lost case. The README table is copied from this output by hand |
| `uv run python -m twiceshy.fault_report` (`make fault-report`) | 84: every fault with every decision once | 7 | `docs/FAULT_REPORT.md`, with the run id, the date and the git commit |
| "Run it again" on the Scoreboard page | 36 | random | The Scoreboard page, which always shows the latest finished run |

`uv run python -m twiceshy.scoreboard --cases 36 --seed 7` (`make scoreboard`) makes a run against the database in
`DATABASE_URL` and prints its summary as JSON. Only one run can be in progress at a time: runs take a Postgres
advisory lock, and the web page also allows one run per 10 minutes for all visitors together. Every run is
stored (`scoreboard_runs`, `scoreboard_results`), and `python -m twiceshy.fault_report --run-id <id>` rebuilds the
report from a stored run without running anything.

Scoreboard cases call no model, so they cost nothing and are not counted against the daily model spend cap.
Waits are fast-forwarded (lease expiry after a crash or a stall, and the delay before a failed job is tried
again), so a run takes minutes, not hours.

## Latest results

Copied from real runs. Each table names the run it comes from.

**36 cases, seed 7**, from the `make verify` run on 28 December 2026 (the README table):

| | Duplicate refunds | Duplicate messages | Lost cases | Sent to a person |
|---|---|---|---|---|
| Ordinary retry loop | 6 | 6 | 8 | 0 |
| TwiceShy | 0 | 0 | 0 | 13 |

**84 cases, seed 7**, from the fault report's run `99bf895d-3c55-4ef5-a992-b4792cd28fce` (28 December 2026,
19:40 to 19:41 UTC, on commit `b3766f8`):

| | Duplicate refunds | Duplicate messages | Lost cases | Sent to a person |
|---|---|---|---|---|
| Ordinary retry loop | 21 | 14 | 19 | 0 |
| TwiceShy | 0 | 0 | 0 | 27 |

[FAULT_REPORT.md](FAULT_REPORT.md) has the same run fault by fault. Its header names the code that made it.

## How to read the numbers

- They are counts from one run with one seed, not rates with error bars.
- The decisions are scripted. The scoreboard says nothing about how good a model's decisions are; that is
  what the recorded model runs on the case pages show.
- The ordinary retry loop takes a new idempotency key for every try, as agent frameworks commonly do. A loop
  that kept one key per case would avoid most of its duplicate refunds, but not its duplicate messages, and it
  would still have no way to stop and ask. The methodology page discusses this.
- TwiceShy's zero duplicate refunds rests on the provider honouring idempotency keys and offering a lookup, as
  the simulated provider and Stripe do. Its zero duplicate messages rests on the settle wait and the search; a
  message request that lands later still goes out twice, and the duplicate audit then sends the case to a
  person (README, [What is guaranteed](../README.md#what-is-guaranteed)).

## Adding a fault

Add a `Fault` to `FAULTS` in `twiceshy/scoreboard.py`. The next run pairs it with every decision, and the next
fault report gives it a section of its own. If a Break-it switch injects the same fault, name it in the
`switch` field, so the report can link the two.
