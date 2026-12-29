"""The recovery demonstration against real Stripe, in test mode only.

    uv run python -m twiceshy.stripe_check

It needs STRIPE_SECRET_KEY (sk_test_ or rk_test_) in the environment or .env, and the local Postgres. It
  1. makes a test payment at Stripe with Stripe's own test card (pm_card_visa) and puts it on an order in a
     sandbox of its own;
  2. sends a refund request through the real pipeline. The agents' answers are scripted (not AI); the policy
     is the real one and asks for a person's approval;
  3. runs the refund in a worker process that really dies right after Stripe accepted it, before anything
     is saved;
  4. starts a new worker process, which has to find out what happened from Stripe;
  5. asks Stripe how many refunds the payment has, and sends the same request once more with the same
     idempotency key to see that Stripe does not refund twice.

The refund is less than half of the payment, so a second one would fit: if there is only one, that is not
because Stripe ran out of money to refund. Every line of docs/STRIPE_CHECK.md is read from Stripe's answers
and from the stored events. If a check fails, no report is written and the exit code is 1."""
import argparse
import os
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx
from psycopg.conninfo import conninfo_to_dict

from . import cases, pipeline, sandbox
from .config import ROOT, ConfigError, load_settings
from .db import connect
from .executor import Executor, Hooks
from .fault_report import code_version
from .llm import ScriptedLLM
from .providers.base import ActionRequest
from .providers.stripe import NOT_REFUNDED, STRIPE_VERSION, StripeRefundProvider, _error
from .samples import APPROVE, _intake, _investigate

DEFAULT_OUT = ROOT / "docs" / "STRIPE_CHECK.md"
ORDER, PAID, REFUND = "ORD-1001", 12900, 6000        # RM 129.00 paid, RM 60.00 back: over the approval limit
MESSAGE = f"Two of the bowls in my order {ORDER} arrived broken. Please refund RM60 for them."
TIMEOUT, LEASE = 5.0, 11.0                           # the lease must outlive two provider timeouts
KILLED = 137                                         # exit code of the 'exit' hook: os._exit, nothing is saved
LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}


class CheckFailed(RuntimeError):
    pass


def _script() -> dict:
    return {"intake": [_intake("damaged_item", ORDER, "Two bowls arrived broken; asks RM60.", amount=REFUND)],
            "investigator": _investigate(
                ORDER, "refund", REFUND, "Part of the order arrived broken; RM60 is within what was paid.",
                "We're sorry two of your bowls arrived broken. We have refunded RM 60.00.",
                [{"source": "order", "fact": f"{ORDER} total {PAID} MYR, delivered"},
                 {"source": "refunds", "fact": "no earlier refunds"}]),
            "reviewer": [APPROVE]}


# ------------------------------------------------------------------------------------------ Stripe

def _stripe(provider: StripeRefundProvider, method: str, path: str, **kw) -> dict:
    try:
        r = provider.http.request(method, path, timeout=20, **kw)
    except httpx.HTTPError as e:
        raise CheckFailed(f"Stripe {method} {path}: {type(e).__name__}") from e
    if r.status_code != 200:
        raise CheckFailed(f"Stripe {method} {path} answered {r.status_code}: {_error(r)}")
    return r.json()


def make_payment(provider: StripeRefundProvider) -> dict:
    return _stripe(provider, "POST", "/v1/payment_intents", headers={"Idempotency-Key": f"check-{uuid.uuid4()}"},
                   data={"amount": str(PAID), "currency": "myr", "confirm": "true", "payment_method": "pm_card_visa",
                         "automatic_payment_methods[enabled]": "true",
                         "automatic_payment_methods[allow_redirects]": "never",
                         "description": "TwiceShy recovery check (test mode, fictional order)"})


def refunds_at_stripe(provider: StripeRefundProvider, payment: str) -> list[dict]:
    """Every refund on the payment, whatever its metadata says: a duplicate cannot hide."""
    return _stripe(provider, "GET", "/v1/refunds", params={"payment_intent": payment, "limit": "100"})["data"]


# ------------------------------------------------------------------------------------------ workers

def worker_command(role: str, action_id) -> list[str]:
    return [sys.executable, "-m", "twiceshy.stripe_check", "--worker", role, "--action", str(action_id)]


def _spawn(role: str, action_id) -> int:
    """A worker process of its own. The key and the database address travel in the environment only."""
    try:
        return subprocess.run(worker_command(role, action_id), cwd=ROOT, timeout=120).returncode
    except subprocess.TimeoutExpired as e:
        raise CheckFailed(f"the {role} worker did not finish in {e.timeout:.0f} s") from e


def work(db: str, provider, role: str, action_id) -> int:
    hooks = Hooks({"after_provider_call": "exit"}) if role == "crash" else Hooks()
    executor = Executor(db, {"refund": provider}, worker_id=f"stripe-check-{role}-{os.getpid()}",
                        lease_seconds=LEASE, provider_timeout=TIMEOUT, hooks=hooks)
    for _ in range(60):
        outcome = executor.run(action_id)
        if outcome.status not in ("busy", "retry_later"):
            break
        time.sleep(max(outcome.delay, 1.0))
    print(f"  worker {role}: {outcome.status} {outcome.detail}".rstrip(), flush=True)
    return 0 if outcome.status == "succeeded" else 1


# ------------------------------------------------------------------------------------------ the check

def _action(db: str, action_id) -> dict:
    with connect(db) as conn:
        return conn.execute("select * from actions where id = %s", (action_id,)).fetchone()


def _ask_person(amount: int) -> str:
    if not sys.stdin.isatty():
        raise CheckFailed("the refund needs a person's approval: run this in a terminal, or pass --yes")
    if input(f"  Approve this test refund of RM {amount / 100:.2f}? [y/N] ").strip().lower() not in ("y", "yes"):
        raise CheckFailed("the refund was not approved, so nothing was refunded")
    return "a person at the keyboard"


def run_check(db: str, provider: StripeRefundProvider, *, approver=_ask_person, spawn=_spawn, say=print) -> dict:
    """Returns the evidence. Raises CheckFailed at the first check that does not hold."""
    ev: dict = {"started": datetime.now(timezone.utc), "checks": []}

    def check(what: str, ok: bool, seen) -> None:
        say(f"{'PASS' if ok else 'FAIL'}  {what}: {seen}")
        if not ok:
            raise CheckFailed(f"{what}: {seen}")
        ev["checks"].append((what, str(seen)))

    payment = make_payment(provider)
    ev["payment"] = payment["id"]
    check("Stripe says this is test mode", payment.get("livemode") is False, f"livemode={payment.get('livemode')}")
    check("The test payment succeeded",
          (payment["status"], payment["amount"], payment["currency"]) == ("succeeded", PAID, "myr"),
          f"{payment['id']} {payment['status']}, {payment['amount']} {payment['currency']}")

    sid = sandbox.create_sandbox(db, kind="test")      # the live workers take visitor sandboxes only
    try:
        with connect(db) as conn, conn.transaction():
            conn.execute("update payments set provider = 'stripe', provider_payment_id = %s"
                         " where sandbox_id = %s and order_id = %s", (payment["id"], sid, ORDER))
            case = cases.create_case(conn, sid, sandbox.SHOP_ID, MESSAGE)
        status = pipeline.run_case(db, case["id"], ScriptedLLM(_script(), cost_usd_micros=0),
                                   pipeline.PipelineSettings(daily_max_cost_usd_micros=None))
        check("The policy asks for a person's approval", status == "awaiting_approval", status)
        with connect(db) as conn:
            a = conn.execute("select * from actions where case_id = %s and type = 'refund'", (case["id"],)).fetchone()
        ev["by"] = approver(a["amount_minor"])
        check("The refund was approved", pipeline.approve_action(db, a["id"], by=ev["by"]), f"by {ev['by']}")

        code = spawn("crash", a["id"])
        check("The first worker process died before saving anything", code == KILLED, f"exit code {code}")
        a = _action(db, a["id"])
        check("Our database does not know what happened", a["state"] == "executing" and a["provider_ref"] is None,
              f"state={a['state']}, provider reference={a['provider_ref']}")
        held = refunds_at_stripe(provider, payment["id"])
        check("Stripe had already made the refund", len(held) == 1, f"{len(held)} refund(s) at Stripe")

        say(f"  starting a new worker process; the dead one's lease runs out within {LEASE:.0f} s")
        code = spawn("recover", a["id"])
        check("A new worker process recovered the action", code == 0, f"exit code {code}")
        a = _action(db, a["id"])
        with connect(db) as conn:
            ev["events"] = conn.execute("""select created_at, actor, from_state, to_state, detail from events
                                           where action_id = %s and kind = 'state' order by id""", (a["id"],)).fetchall()
        last = ev["events"][-1]
        check("It asked Stripe and found the refund; it did not send another",
              (last["from_state"], last["to_state"], last["detail"].get("reconciled")) == ("unknown", "succeeded", "found")
              and a["attempts"] == 1,
              f"{last['from_state']} -> {last['to_state']}, reconciled={last['detail'].get('reconciled')}, "
              f"sent {a['attempts']} time(s)")

        code = spawn("again", a["id"])
        check("Running the finished action again changes nothing", code == 0 and _action(db, a["id"]) == a,
              f"exit code {code}, state={a['state']}")
        resent = provider.execute(ActionRequest.from_action(a), TIMEOUT)
        check("The same request with the same idempotency key returns the same refund", resent == a["provider_ref"], resent)

        held = refunds_at_stripe(provider, payment["id"])
        check("Stripe holds exactly one refund for the payment", len(held) == 1, f"{len(held)} refund(s) at Stripe")
        r = held[0]
        ev["refund"], ev["intent_key"] = r, a["intent_key"]
        check("It is the refund we recorded, with the right amount",
              (r["id"], r["amount"], r["currency"], (r.get("metadata") or {}).get("intent_key"))
              == (a["provider_ref"], REFUND, "myr", a["intent_key"]) and r["status"] not in NOT_REFUNDED,
              f"{r['id']}, {r['amount']} {r['currency']}, status {r['status']}, same intent key")
    finally:
        sandbox.purge_sandbox(db, sid)
    ev["finished"] = datetime.now(timezone.utc)
    return ev


def build_report(ev: dict, commit: str | None) -> str:
    L = ["# Stripe test-mode check", "",
         "Generated by `uv run python -m twiceshy.stripe_check` from one run against Stripe's API in test mode. "
         "No real money moved. Every value below was read from Stripe's answers or from the stored events. "
         "One run shows that this recovery works against Stripe; it is not a measure of reliability in general.", "",
         "| Run | |", "|---|---|",
         f"| Started | {ev['started']:%Y-%m-%d %H:%M:%S} UTC |", f"| Finished | {ev['finished']:%Y-%m-%d %H:%M:%S} UTC |",
         f"| Git commit | `{commit or 'unknown'}` |", f"| Stripe API version | `{STRIPE_VERSION}` |",
         f"| Test payment | `{ev['payment']}`, {PAID} myr |",
         f"| Refund | `{ev['refund']['id']}`, {ev['refund']['amount']} {ev['refund']['currency']} |",
         f"| Intent key | `{ev['intent_key']}` |", f"| Approved by | {ev['by']} |",
         "| Agent answers | scripted, not AI; the policy, payment, refund, crash and lookup are real |", "",
         "A second refund of the same amount would have fitted in what was left of the payment.", "",
         "## Checks", "", "| Check | Seen |", "|---|---|"]
    L += [f"| {what} | {seen} |" for what, seen in ev["checks"]]
    L += ["", "## What the event log stored for the refund", "", "| Time (UTC) | Actor | From | To | Detail |",
          "|---|---|---|---|---|"]
    for e in ev["events"]:
        d = e["detail"] or {}
        note = "; ".join(f"{k}: {d[k]}" for k in ("reason", "reconciled", "provider_ref", "attempt") if d.get(k) is not None)
        L.append(f"| {e['created_at'].astimezone(timezone.utc):%H:%M:%S.%f} | {e['actor']} | {e['from_state'] or ''} "
                 f"| {e['to_state']} | {note} |")
    return "\n".join(L) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python -m twiceshy.stripe_check",
                                 description="Lose a refund's result on purpose against Stripe test mode, and recover it.")
    ap.add_argument("--yes", action="store_true", help="approve the test refund without asking")
    ap.add_argument("--out", default=str(DEFAULT_OUT))
    ap.add_argument("--worker", choices=("crash", "recover", "again"), help=argparse.SUPPRESS)
    ap.add_argument("--action", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    try:
        settings = load_settings()
        if not settings.stripe_secret_key:
            raise ConfigError("set STRIPE_SECRET_KEY to a Stripe test-mode key (sk_test_ or rk_test_)")
        provider = StripeRefundProvider(settings.stripe_secret_key)
        host = conninfo_to_dict(settings.database_url).get("host")
        if host not in LOCAL_HOSTS:
            raise ConfigError("this check runs only against a database on this computer")
    except ConfigError as e:
        print(f"Stripe check will not start: {e}", file=sys.stderr)
        return 2
    if args.worker:
        return work(settings.database_url, provider, args.worker, args.action)
    from .migrate import migrate
    migrate(settings.database_url)
    try:
        ev = run_check(settings.database_url, provider,
                       **({"approver": lambda amount: "--yes on the command line"} if args.yes else {}))
    except CheckFailed as e:
        print(f"\nThe check failed, and no report was written. {e}", file=sys.stderr)
        return 1
    out = Path(args.out)
    out.write_text(build_report(ev, code_version()), encoding="utf-8", newline="\n")
    print(f"\n{len(ev['checks'])} checks passed. Wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
