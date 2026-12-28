"""Fault report: writes docs/FAULT_REPORT.md from a scoreboard run stored in the database.

    uv run python -m twiceshy.fault_report [--cases N] [--seed 7] [--out docs/FAULT_REPORT.md]
    uv run python -m twiceshy.fault_report --run-id <id>      (rebuild the text from a stored run)

Without --run-id it first makes a new scoreboard run (twiceshy.scoreboard): by default every fault in
scoreboard.FAULTS with every scripted decision once, through the ordinary retry loop and through TwiceShy.
The report is then built only from what that run stored:

  * every number from the run's scoreboard_results rows;
  * what was injected from the fault spec stored with each result;
  * which mechanism handled the fault from the events of one example case, which the scoreboard keeps
    in the result before it purges the case's sandbox.

Nothing is typed in. A fault added to scoreboard.FAULTS gets its own section the next time this runs."""
import argparse
import logging
import os
import subprocess
import sys
import time
from datetime import timezone
from pathlib import Path

from . import scoreboard, switches
from .config import load_dotenv
from .db import connect

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUT = ROOT / "docs" / "FAULT_REPORT.md"
COMMAND = "uv run python -m twiceshy.fault_report"

AGENTS = (("naive", "Ordinary retry loop"), ("twiceshy", "TwiceShy"))
COLUMNS = (("cases", "Cases"), ("duplicate_refunds", "Duplicate refunds"),
           ("duplicate_messages", "Duplicate messages"), ("lost_cases", "Lost cases"),
           ("sent_to_human", "Sent to a person"))

NOT_RUN = "Not in this run, so there are no numbers for it. Run the command again to include it."
NO_LONGER_IN_CATALOGUE = "This scenario is in the stored run but is no longer in `scoreboard.FAULTS`."
NO_EVENTS = ("No events were stored for this case: runs made before the fault report existed did not keep "
             "them. No mechanism is named.")

# A mechanism is named only when the example case's stored events show it (see mechanisms()).
MECHANISMS = {
    "clean": "Nothing to recover: each action was executed once and succeeded",
    "invalid_output": "Schema check: the model's output did not match the schema and was rejected",
    "unknown_result": "Unknown result: the call may or may not have happened, so it was not retried blindly",
    "lease_expired": ("Lease expiry: the worker stopped while it held the action; when the lease ran out, "
                      "the next worker marked the action unknown"),
    "reconciled_found": ("Reconciliation: a lookup by the intent key found the change at the provider, so the "
                         "action was marked succeeded without a second call"),
    "reconciled_absent": ("Reconciliation: the provider had no record, so the action was sent again with the "
                          "same idempotency key"),
    "cannot_tell": ("Reconciliation could not ask the provider, so the action was not retried: it waits for "
                    "a person"),
    "rate_limited": ("Rate limit: after a 429 the action went back to ready, with backoff and the same "
                     "idempotency key"),
    "retry_budget": "Retry budget used up: the action waits for a person",
    "stale": "Stale result discarded: the worker had lost its lease, so reconciliation owns the result",
    "duplicate_job": ("Duplicate delivery: one action had more than one job, and the row lock and lease let "
                      "only one worker run it at a time"),
    "crash_before_call": ("Stopped before the call: the lease ran out while the action was `executing`, "
                          "reconciliation found no record at the provider, and the action was sent again with the "
                          "same idempotency key"),
    "job_error": ("Failed job: the job raised an error, so what it had not saved yet was rolled back, and the job "
                  "went back to the queue"),
    "reviewer_objected": ("Independent review: the reviewer objected, so the policy did not approve the refund "
                          "automatically; it waits for a person's approval"),
    "late_arrival": ("Same idempotency key: a request that was still on its way reached the provider after the "
                     "caller had stopped waiting, and the provider holds one record for that key"),
    "to_person": "Sent to a person",
    "other": "No recovery mechanism shows in the stored events",
}
_RECONCILED = {"found": "reconciled_found", "confirmed_absent": "reconciled_absent", "cannot_tell": "cannot_tell"}

# Plain words for what a fault spec injects (keys of twiceshy/providers/faults.py and scoreboard.Fault).
PROVIDER_FAULTS = {
    "lose_reply": "the provider makes the change, then its reply is lost",
    "timeout_before_send": "the request times out before it reaches the provider",
    "rate_limit": "the provider answers 429 Too Many Requests without doing anything",
    "reject": "the provider refuses",
    "unexpected_error": "an unclassified error is raised before the request is sent",
    "lookup_down": "the provider cannot be asked whether a change happened",
    "delay": "each call waits first, in seconds",
    "late_reply": ("refund requests only: the request is held back and reaches the provider late, after the caller "
                   "has stopped waiting for a reply (in the scoreboard: just before the next request to that provider)"),
}
OTHER_FAULTS = {
    "crash_after_provider": ("the worker stops right after the first provider call returns, before it saves the "
                             "result (TwiceShy: the executor raises, and the lease is fast-forwarded; ordinary loop: "
                             "the job dies, and the queue delivers it again)"),
    "duplicate_delivery": "the job is delivered twice, and two workers run it at the same moment",
    "rubbish": "the model's answer is not valid JSON",
    "crash_before_provider": ("the worker stops after it saved `executing`, right before the first provider call "
                              "(TwiceShy: the executor raises, and the lease is fast-forwarded; ordinary loop: the job "
                              "dies before the call, and the queue delivers it again)"),
    "slow_worker": ("after the first provider call the worker stalls past its lease (TwiceShy: the lease is "
                    "fast-forwarded, a second worker takes the job over, then the slow worker tries to save its result; "
                    "ordinary loop: the queue's visibility timeout passes, and a second worker runs the job again)"),
    "db_blip_before_save": ("the database connection drops while the result of the first provider call is saved "
                            "(TwiceShy: the save transaction is rolled back, and the job is retried; ordinary loop: "
                            "saving the tool result fails, the job fails, and the queue delivers it again)"),
    "reviewer_objects": ("the reviewer's answer is replaced with an objection after the model call, by the Break-it "
                         "switch's code (the ordinary loop has no reviewer)"),
}
_SIDES = (("provider", "refund provider"), ("message_provider", "message outbox"))
_OPS = {"execute": ("call", "calls"), "lookup": ("lookup", "lookups"), "records": ("record count", "record counts"),
        "late": ("late arrival", "late arrivals")}


# ------------------------------------------------------------------------------------- reading the run

def _sums(conn, run_id, by: str) -> list[dict]:
    """The scoreboard's sums (the definitions of scoreboard.summarize), grouped by `by` and agent."""
    return conn.execute(
        f"""select {by}, agent, count(*)::int cases,
                   sum(greatest(refunds_made - refunds_expected, 0))::int duplicate_refunds,
                   sum(greatest(messages_made - messages_expected, 0))::int duplicate_messages,
                   sum(lost::int)::int lost_cases, sum(sent_to_human::int)::int sent_to_human
            from scoreboard_results where run_id = %s group by {by}, agent""", (run_id,)).fetchall()


def _load(db: str, run_id: str):
    with connect(db) as conn:
        run = conn.execute("select * from scoreboard_runs where id = %s", (run_id,)).fetchone()
        if run is None:
            raise LookupError(f"no scoreboard run {run_id}")
        rows = conn.execute("select * from scoreboard_results where run_id = %s order by case_no, agent",
                            (run_id,)).fetchall()
        per_fault: dict = {}
        for r in _sums(conn, run_id, "scenario"):
            per_fault.setdefault(r["scenario"], {})[r["agent"]] = r
    return run, rows, scoreboard.summarize(db, run_id), per_fault


# ------------------------------------------------------------------------------------- mechanisms

def _md(text) -> str:
    """Event text inside Markdown: one line, no code spans or HTML from the data."""
    return str(text).replace("`", "'").replace("<", "&lt;").replace("\n", " ").strip()


def _detail_text(d: dict) -> str:
    """Detail fields in the scoreboard's trail order (the database returns JSON keys in its own order)."""
    keys = [k for k in scoreboard.TRAIL_KEYS if k in d] + [k for k in d if k not in scoreboard.TRAIL_KEYS]
    parts = []
    for k in keys:
        v = d[k]
        if k == "attempt":
            parts.append(f"attempt {v}")
        elif k == "reconciled":
            parts.append(f"reconciled: {v}")
        elif k == "retry_in_s":
            parts.append(f"retry in {v} s")
        elif k in ("error", "reason", "check", "effect"):
            parts.append(str(v))
        elif k in ("reasons", "problems"):
            parts.append(f"{k}: " + ("; ".join(map(str, v)) if v else "none"))
        else:
            parts.append(f"{k.replace('_', ' ')} {v}")
    return _md("; ".join(parts))


def _event_line(e: dict) -> str:
    d = e.get("detail") or {}
    if e.get("kind") == "agent":
        attempt = f"attempt {d.get('attempt', '?')}"
        if d.get("error"):
            return f"{_md(e.get('actor'))} output rejected ({attempt}): {_md(d['error'])}"
        return f"{_md(e.get('actor'))} gave a valid answer ({attempt})"
    if e.get("to"):
        subject = e.get("type") or ("case" if e.get("kind") == "case" else e.get("kind"))
        move = f"{e['from']} → {e['to']}" if e.get("from") else f"→ {e['to']}"
        head = f"{subject} `{move}`"
    else:
        head = str(e.get("kind"))
    text = _detail_text(d)
    return f"{head} by {_md(e.get('actor'))}" + (f": {text}" if text else "")


def _executions(trail: list[dict]) -> dict[str, list[str]]:
    """Per action type, the states it moved to, in order."""
    out: dict = {}
    for e in trail:
        if e.get("kind") == "state" and e.get("type"):
            out.setdefault(e["type"], []).append(e.get("to"))
    return out


def mechanisms(trail: list[dict], jobs: list[dict]) -> list[tuple[str, str, str]]:
    """(key, text, evidence) for each mechanism the stored events and jobs show, in the order they
    happened. Nothing here is inferred from the fault's name: only from what was recorded."""
    found: dict = {}

    def add(key: str, evidence: str, extra: str = "") -> None:
        if key in found:
            found[key][2] += 1            # the first event stays the evidence; later ones are counted
        else:
            found[key] = [MECHANISMS[key] + (f": {extra}" if extra else ""), evidence, 1]

    expired: dict = {}                    # action type -> the event of its lease running out
    for e in trail:
        d = e.get("detail") or {}
        kind, line = e.get("kind"), _event_line(e)
        if kind == "agent" and d.get("error"):
            add("invalid_output", line)
        elif kind == "state":
            if d.get("result") == "unknown":
                add("unknown_result", line)
            if str(d.get("reason", "")).startswith("lease expired"):
                add("lease_expired", line)
                expired[e.get("type")] = line
            if d.get("result") == "rate_limited":
                add("rate_limited", line)
            if d.get("reconciled") in _RECONCILED:
                add(_RECONCILED[d["reconciled"]], line)
            if d.get("reconciled") == "confirmed_absent" and e.get("type") in expired:
                add("crash_before_call", f"{expired.pop(e.get('type'))}; then {line}")
            if e.get("to") == "awaiting_human" and str(d.get("reason", "")).startswith("retry budget"):
                add("retry_budget", line)
        elif kind == "stale":
            add("stale", line)
        elif kind == "job" and d.get("error"):
            add("job_error", line)
        elif kind == "policy" and any("the reviewer objected" in str(r) for r in d.get("reasons") or []):
            add("reviewer_objected", line)
        elif kind == "fault" and d.get("late_arrival") and d.get("provider_records") == 1:
            add("late_arrival", line)
        elif kind == "case" and e.get("to") == "needs_human":
            add("to_person", line, _md(d.get("reason") or ""))

    groups: dict = {}
    for j in jobs:
        if j.get("kind") == "execute_action" and j.get("action"):
            groups.setdefault(j["action"], []).append(j)
    moves = _executions(trail)
    for js in groups.values():
        if len(js) > 1:
            type_ = js[0].get("type") or "action"
            runs = moves.get(type_, []).count("executing")
            notes = "; ".join(_md(f"{j['status']}: {j.get('note') or ''}".rstrip(": ")) for j in js)
            add("duplicate_job", f"{len(js)} jobs for the {type_} action ({notes}); the action moved to "
                                 f"`executing` {runs} time{'s' if runs != 1 else ''}")

    if not found and trail:
        if moves and all(m.count("executing") == 1 and m[-1] == "succeeded" for m in moves.values()):
            add("clean", "; ".join(f"{t}: `executing` once, then `succeeded`" for t in moves))
        else:
            add("other", "; ".join(f"{t}: {' → '.join(map(str, m))}" for t, m in moves.items()) or "no action")
    return [(k, text + (f" ({n} times)" if n > 1 else ""), evidence) for k, (text, evidence, n) in found.items()]


# ------------------------------------------------------------------------------------- text helpers

def _money(minor) -> str:
    return f"RM {minor / 100:,.2f}"


def _decision(d: dict) -> str:
    what = f"refund {_money(d['amount'])}" if d.get("amount") else "message only"
    return f"{d.get('order', '?')}, {what}" + (" (injection)" if d.get("suspicious") else "")


def _when(ts) -> str:
    return ts.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if ts else "not finished"


def _fault_text(key: str, val) -> str:
    text = PROVIDER_FAULTS.get(key) or OTHER_FAULTS.get(key) or f"`{key}`"
    if isinstance(val, bool):
        return text if val else f"{text} (off)"
    if isinstance(val, int):
        return f"{text}, {val} time{'s' if val != 1 else ''}"
    return f"{text}: {val}"


def describe_injected(spec: dict) -> list[str]:
    parts = []
    for side, label in _SIDES:
        for key, val in (spec.get(side) or {}).items():
            parts.append(f"{label}: {_fault_text(key, val)}")
    for key, val in spec.items():
        if key in dict(_SIDES) or val in (None, False, 0, {}, []):
            continue
        parts.append(_fault_text(key, val))
    return parts or ["nothing (the control group)"]


def _calls_text(calls) -> str:
    if not calls:
        return "provider calls were not stored"
    parts = []
    for side, label in (("refund", "refund provider"), ("message", "message outbox")):
        c = calls.get(side) or {}
        order = list(_OPS) + sorted(op for op in c if op not in _OPS and op != "keys")
        ops = [(op, c[op]) for op in order if c.get(op)]
        if not ops:
            parts.append(f"{label}: no calls")
            continue
        words = " and ".join(f"{n} {_OPS.get(op, (op, op))[n != 1]}" for op, n in ops)
        keys = c.get("keys", 0)
        parts.append(f"{label}: {words}, with {keys} idempotency key{'s' if keys != 1 else ''}")
    return "; ".join(parts)


def _made_text(r) -> str:
    text = (f"made {r['refunds_made']} refund{'s' if r['refunds_made'] != 1 else ''} and "
            f"{r['messages_made']} message{'s' if r['messages_made'] != 1 else ''} "
            f"(the case needed {r['refunds_expected']} and {r['messages_expected']})")
    if r["sent_to_human"]:
        text += ", sent to a person"
    if r["lost"]:
        text += ", **lost**"
    return text


def _cell(r) -> str:
    if r is None:
        return "not run"
    text = f"{r['refunds_made']}, {r['messages_made']}"
    if r["lost"]:
        text += " (lost)"
    if r["sent_to_human"]:
        text += " (to a person)"
    return text


def _numbers_table(stats: dict) -> list[str]:
    lines = ["| | " + " | ".join(label for _, label in COLUMNS) + " |",
             "|---" * (len(COLUMNS) + 1) + "|"]
    for agent, label in AGENTS:
        r = stats.get(agent)
        if r is not None:
            lines.append(f"| {label} | " + " | ".join(str(r[k]) for k, _ in COLUMNS) + " |")
    return lines


# ------------------------------------------------------------------------------------- sections

def _example(rows: list[dict]) -> tuple[dict | None, str]:
    """The example case for a fault: the first TwiceShy case with a refund that is not an injection,
    else the first with stored events, else the first."""
    picks = ((lambda r: (r["detail"].get("amount") or 0) > 0 and not r["detail"].get("suspicious")
              and r["detail"].get("trail"), "the first case of this fault with a refund that is not an injection"),
             (lambda r: bool(r["detail"].get("trail")), "the first case of this fault with stored events"),
             (lambda r: True, "the first case of this fault"))
    for pick, why in picks:
        for r in rows:
            if pick(r):
                return r, why
    return None, ""


def _section(n: int, name: str, title: str, fault, rows: list[dict], stats: dict | None) -> list[str]:
    L = [f"### {n}. `{name}`: {_md(title)}", ""]
    if fault is None:
        L += [NO_LONGER_IN_CATALOGUE, ""]
    else:
        L += [f"**Break-it switch:** `{fault.switch}` injects the same fault in the live demo." if fault.switch
              else "**Break-it switch:** none; this fault is only run by the scoreboard.", ""]
    stored_spec = next((r["detail"].get("injected") for r in rows if r["detail"].get("injected") is not None), None)
    if stored_spec is not None:
        L += ["**Injected** (stored with the run): " + "; ".join(describe_injected(stored_spec)) + ".", ""]
    elif fault is not None:
        L += ["**Injected** (from the catalogue; this run did not store it): "
              + "; ".join(describe_injected(scoreboard.injected(fault))) + ".", ""]
    if not rows:
        return L + [NOT_RUN, ""]

    L += _numbers_table(stats or {}) + [""]

    by_case: dict = {}
    for r in rows:
        by_case.setdefault(r["case_no"], {})[r["agent"]] = r
    L += ["| Case | Decision | Needed: refunds, messages | Retry loop made | TwiceShy made | TwiceShy case |",
          "|---|---|---|---|---|---|"]
    for case_no, pair in by_case.items():
        any_row = pair.get("twiceshy") or pair.get("naive")
        t = pair.get("twiceshy")
        L.append(f"| {case_no} | {_decision(any_row['detail'])} | {any_row['refunds_expected']}, "
                 f"{any_row['messages_expected']} | {_cell(pair.get('naive'))} | {_cell(t)} | "
                 f"{_md(t['detail'].get('status', '')) if t else 'not run'} |")
    L.append("")

    example, why = _example([r for r in rows if r["agent"] == "twiceshy"])
    if example is None:
        return L
    d = example["detail"]
    case_no = example["case_no"]
    L += [f"**How TwiceShy handled it**, from the stored events of case {case_no} ({_decision(d)}; {why}):", ""]
    trail, jobs = d.get("trail"), d.get("jobs") or []
    if not trail:
        L += [NO_EVENTS, ""]
    else:
        for _, text, evidence in mechanisms(trail, jobs):
            L += [f"- {text.rstrip('.')}.", f"  - Shown by: {evidence}"]
        L += ["", f"TwiceShy in case {case_no}: {_made_text(example)}; case `{_md(d.get('status', ''))}`; "
                  f"{_calls_text(d.get('calls'))}.", ""]
        L += ["<details><summary>All " + str(len(trail)) + f" stored events of case {case_no}</summary>", ""]
        L += [f"{i}. {_event_line(e)}" for i, e in enumerate(trail, start=1)]
        if jobs:
            L += ["", "Jobs: " + "; ".join(_md(f"{j['kind']} for the {j.get('type') or 'case'}: {j['status']}"
                                               + (f" ({j['note']})" if j.get("note") else "")) for j in jobs)]
        L += ["", "</details>", ""]
    naive = next((r for r in rows if r["agent"] == "naive" and r["case_no"] == case_no), None)
    if naive is not None:
        runs = ", ".join((naive["detail"].get("status") or "").split(",")) or "not stored"
        L += [f"**What the ordinary retry loop did in case {case_no}:** its job ran as `{_md(runs)}`; "
              f"{_calls_text(naive['detail'].get('calls'))}. It {_made_text(naive)}.", ""]
    return L


# ------------------------------------------------------------------------------------- the report

def build_report(db: str, run_id: str) -> str:
    run, rows, totals, per_fault = _load(db, run_id)
    catalogue = {f.name: f for f in scoreboard.FAULTS}
    names = [f.name for f in scoreboard.FAULTS]
    names += [s for s in dict.fromkeys(r["scenario"] for r in rows) if s not in catalogue]
    commit = run.get("git_commit")

    L = ["# Fault report", "",
         f"Generated by `{COMMAND}` from one scoreboard run stored in the database. Every number below is read "
         "from that run's `scoreboard_results` rows, and every event line is copied from the events it stored. "
         "Nothing is typed in. Run the command again for a new run, or rebuild this text from the same stored "
         "run with `--run-id`.", "",
         "| Run | |", "|---|---|",
         f"| Run id | `{run['id']}` |",
         f"| Started | {_when(run['started_at'])} |",
         f"| Finished | {_when(run['finished_at'])} |",
         f"| Seed | {run['seed']} |",
         f"| Cases | {run['case_count']} |",
         f"| Git commit | `{commit}` |" if commit else "| Git commit | not recorded |",
         f"| Agent decisions | {run['agent_outputs']} (the same hand-written decision for both agents) |", ""]
    if commit and commit.endswith("-dirty"):
        L += ["`-dirty`: files tracked by git had changes that were not committed yet when the run was made.", ""]
    if run["status"] != "done":
        L += [f"**This run did not finish:** status `{run['status']}`"
              + (f", {_md(run['error'])}" if run.get("error") else "") + ".", ""]

    L += ["## Totals", ""] + _numbers_table(totals) + [""]
    L += ["## How to read this", "",
          "- Each case is one customer request with a scripted decision and one injected fault. It runs once "
          "through the ordinary retry loop and once through TwiceShy, each in its own copy of the fictional shop, "
          "with the same fault-injection code (`twiceshy/providers/faults.py`). How the cases are built, what "
          "counts as a duplicate, a lost case and a case sent to a person, and the ordinary retry loop (written "
          "for this comparison) are described in `docs/SCOREBOARD_METHODOLOGY.md`.",
          "- **Duplicate refunds** and **duplicate messages**: refunds or messages made beyond what the case "
          "needed, summed over the cases.",
          "- **Lost case**: a refund or message the case needed is missing and the case was not sent to a person, "
          "or a case that needed a person (an injection attempt) was not sent to one.",
          "- **Sent to a person**: TwiceShy stopped and handed the case to a person, or left an action waiting "
          "for one. The ordinary retry loop has no such route.",
          "- **Mechanism**: named only when the stored events of the example case show it, each followed by the "
          "event that shows it. All stored events of the example follow in a fold-out list.",
          "- **Ordinary retry loop job runs**: `done` finished; `gave_up` stopped retrying (3 tries per tool "
          "call); `died` the worker died mid-job, and the queue delivered the job again; `error` saving a tool "
          "result failed, so the job failed and the queue delivered it again; `dead` it died or failed 3 times.",
          "- Faults and execution are real: real provider code, real database, real crashes and real concurrent "
          "duplicate jobs. The shortcuts: agent decisions are scripted, and waits are fast-forwarded instead of "
          "waited for (lease expiry after a crash or a stall, and the delay before a failed job is retried).", ""]

    L += [f"## Faults ({len(names)})", ""]
    for n, name in enumerate(names, start=1):
        fault = catalogue.get(name)
        fault_rows = [r for r in rows if r["scenario"] == name]
        title = fault.title if fault else (fault_rows[0]["detail"].get("fault") or name)
        L += _section(n, name, title, fault, fault_rows, per_fault.get(name))

    measured: dict = {}
    for f in scoreboard.FAULTS:
        if f.switch:
            measured.setdefault(f.switch, []).append(f"`{f.name}`")
    L += ["## Break-it switches", "",
          "The demo's Break-it screen injects faults into a visitor's own cases in the live service. This "
          "report does not run them; the table shows which section above measures the same fault.", "",
          "| Switch | What it does in the demo | Measured above by |", "|---|---|---|"]
    for s in switches.SWITCHES:
        L.append(f"| `{s.key}` | {_md(s.explain)} | {', '.join(measured.get(s.key, [])) or 'not measured by the scoreboard'} |")
    return "\n".join(L) + "\n"


def write(db: str, run_id: str, out: Path = DEFAULT_OUT) -> Path:
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(build_report(db, run_id), encoding="utf-8", newline="\n")
    return out


def generate(db: str, *, cases: int | None = None, seed: int = 7, out: Path = DEFAULT_OUT,
             git_commit: str | None = None, progress=None) -> str:
    """Make a new scoreboard run, then write the report from it. Returns the run id. By default the run
    has every fault with every scripted decision exactly once (scoreboard.build_cases)."""
    n = cases or len(scoreboard.FAULTS) * len(scoreboard.DECISIONS)
    run_id = scoreboard.run(db, n=n, seed=seed, progress=progress, git_commit=git_commit)
    if run_id is None:
        raise RuntimeError("another scoreboard run is in progress; try again when it has finished")
    write(db, run_id, out)
    return run_id


def code_version(root: Path = ROOT) -> str | None:
    """The short commit of the code, with '-dirty' when tracked files have uncommitted changes.
    None without git (the deployed image has no history)."""
    def git(*args):
        return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, timeout=20)
    try:
        head = git("rev-parse", "--short=7", "HEAD")
        if head.returncode:
            return None
        dirty = git("status", "--porcelain", "--untracked-files=no").stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return head.stdout.strip() + ("-dirty" if dirty else "")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m twiceshy.fault_report",
                                 description="Write docs/FAULT_REPORT.md from a scoreboard run.")
    ap.add_argument("--cases", type=int, default=None,
                    help="cases in the new run (default: every fault with every scripted decision once)")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--run-id", default=None, help="rebuild the report from this stored run; no new run")
    args = ap.parse_args(argv)
    load_dotenv()
    db = os.environ.get("DATABASE_URL")
    if not db:
        print("DATABASE_URL is not set", file=sys.stderr)
        return 2
    if args.run_id:
        try:
            out = write(db, args.run_id, Path(args.out))
        except LookupError as e:
            print(e, file=sys.stderr)
            return 1
        print(f"wrote {out} from stored run {args.run_id}")
        return 0
    from . import worker  # noqa: F401  (sets up logging; quieted below, as scripts/verify.py does)
    logging.getLogger("twiceshy").setLevel(logging.WARNING)
    t0 = time.monotonic()
    try:
        run_id = generate(db, cases=args.cases, seed=args.seed, out=Path(args.out), git_commit=code_version(),
                          progress=lambda i, n: print(f"\rcase {i}/{n}", end="", flush=True))
    except RuntimeError as e:
        print(f"\n{e}", file=sys.stderr)
        return 1
    print(f"\nwrote {args.out} from run {run_id} (seed {args.seed}, {time.monotonic() - t0:.0f}s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
