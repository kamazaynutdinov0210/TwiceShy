"""Break-it switches, saved per visitor sandbox in sandboxes.faults.

Each switch is armed by a visitor and fires on that visitor's own cases only. A counted switch
fires that many times, then disarms itself. Firing is an atomic decrement in Postgres, so two
worker processes can never both fire the same single shot. Every firing is written to the event
log, so the case timeline shows exactly what was injected."""
from dataclasses import dataclass

from psycopg.types.json import Jsonb

from . import events
from .db import connect


@dataclass(frozen=True)
class Switch:
    key: str
    title: str
    explain: str
    shots: int          # how many times it fires once armed
    effect: str         # what TwiceShy should do about it


SWITCHES = [
    Switch("lose_reply", "Lose the provider's reply after success",
           "The payment provider makes the refund, then the reply is lost on the way back.", 1,
           "The action becomes unknown. TwiceShy asks the provider, finds the refund, marks it succeeded."),
    Switch("kill_worker", "Kill the worker mid-action",
           "The worker process is really killed (exit 137) right after the provider call, before it "
           "saves the result.", 1,
           "The supervisor starts a new worker. When the old lease expires, reconciliation finds the refund."),
    Switch("duplicate_job", "Deliver the job twice",
           "The next action job is put in the queue twice, so two workers may pick it up at once.", 1,
           "Row lock and lease: only one worker executes; the other sees it is taken or done."),
    Switch("model_rubbish", "Model returns rubbish",
           "The next model call returns text that is not valid JSON. Arm it twice to fail both attempts.", 1,
           "Once: the output is rejected and the call retried. Twice: the case goes to a human."),
    Switch("rate_limit", "Provider returns 429",
           "The provider answers 429 Too Many Requests twice before doing anything.", 2,
           "Back to ready with backoff, same idempotency key; succeeds after the limit clears."),
    Switch("kill_before_call", "Kill the worker before the provider call",
           "The worker process is really killed (exit 137) after it saved 'executing', before it calls the "
           "provider.", 1,
           "When the lease expires, reconciliation asks the provider, finds nothing, and sends the action once, "
           "with the same idempotency key."),
    Switch("lookup_down", "Provider cannot be asked",
           "The provider makes your next change, its reply is lost, and it refuses the next 3 lookups, so nobody "
           "can tell whether the change happened.", 1,
           "Not retried blindly: the action waits for you. Check provider again on the case finds the change "
           "without a second call."),
    Switch("slow_worker", "Slow worker",
           "After the provider call, the worker stalls until its lease runs out and another worker takes the "
           "action over. Then it tries to save its old result.", 1,
           "The other worker reconciles and finds the change; the slow worker's late result is discarded as stale."),
    Switch("db_blip", "Database blip before the save",
           "The database connection drops just as the worker saves the provider's result, so the save is "
           "rolled back.", 1,
           "The action stays executing. When its lease runs out (about 20 s), reconciliation finds the change. "
           "No second call."),
    Switch("reviewer_objects", "Reviewer objects",
           "On your next refund, the reviewer model's answer is replaced in code with an objection, after the "
           "model call. The model call and its prompt are unchanged.", 1,
           "The policy does not approve the refund automatically: it waits for your approval."),
    Switch("late_reply", "Refund request arrives late",
           "Your next refund request is held back: it reaches the provider about 8 s later, after the worker "
           "has given up waiting for a reply.", 1,
           "The action becomes unknown and is reconciled. Any retry carries the same idempotency key, so the "
           "late request cannot make a second refund."),
]
BY_KEY = {s.key: s for s in SWITCHES}

# lookup_down refuses this many lookups for the action it fired on: as many as the worker's reconciliation
# makes (worker.build_executor: lookup_retries 2, so 3 lookups). A person's "Check provider again" comes after.
LOOKUP_DOWN_LOOKUPS = 3
# Hidden state some switches keep in sandboxes.faults once fired. Turning the switch off clears it too.
_HIDDEN = {"lookup_down": ("_lookup_down_action", "_lookup_down_left")}


def get(db_url: str, sandbox_id) -> dict:
    with connect(db_url) as conn:
        row = conn.execute("select faults from sandboxes where id = %s", (sandbox_id,)).fetchone()
    return dict(row["faults"]) if row else {}


def arm(db_url: str, sandbox_id, key: str, shots: int | None = None) -> dict:
    if key not in BY_KEY:
        raise ValueError(f"unknown switch {key}")
    shots = BY_KEY[key].shots if shots is None else max(0, min(int(shots), 5))
    hidden = list(_HIDDEN.get(key, ())) if shots == 0 else []
    with connect(db_url) as conn, conn.transaction():
        row = conn.execute(
            """update sandboxes set faults = (faults - %s::text[]) || jsonb_build_object(%s::text, %s::int)
               where id = %s returning faults""", (hidden, key, shots, sandbox_id)).fetchone()
        events.log(conn, sandbox_id=sandbox_id, kind="fault", actor="visitor",
                   detail={"switch": key, "armed": shots})
    return dict(row["faults"]) if row else {}


def disarm_all(db_url: str, sandbox_id) -> None:
    with connect(db_url) as conn:
        conn.execute("update sandboxes set faults = '{}'::jsonb where id = %s", (sandbox_id,))


def fire(conn, sandbox_id, key: str, *, case_id=None, action_id=None, effect: str = "") -> bool:
    """Use one shot of a switch if armed. Atomic across processes. Logs the firing."""
    row = conn.execute(
        """update sandboxes set faults = jsonb_set(faults, array[%s::text],
                                                   to_jsonb((faults->>%s)::int - 1))
           where id = %s and coalesce((faults->>%s)::int, 0) > 0 returning faults""",
        (key, key, sandbox_id, key)).fetchone()
    if row is None:
        return False
    if case_id is None and action_id is not None:   # so the firing shows on the action's case timeline
        found = conn.execute("select case_id from actions where id = %s", (action_id,)).fetchone()
        case_id = found["case_id"] if found else None
    events.log(conn, sandbox_id=sandbox_id, case_id=case_id, action_id=action_id, kind="fault",
               actor="break-it", detail={"switch": key, "effect": effect or BY_KEY[key].explain})
    return True


def fire_now(db_url: str, sandbox_id, key: str, **kw) -> bool:
    with connect(db_url) as conn, conn.transaction():
        return fire(conn, sandbox_id, key, **kw)


def note(db_url: str, sandbox_id, key: str, *, action_id, effect: str, actor: str = "break-it", **extra) -> None:
    """Log something a fault caused later, such as a held request reaching the provider. The event goes
    on the action's case, so it shows in the case timeline."""
    with connect(db_url) as conn:
        row = conn.execute("select case_id from actions where id = %s", (action_id,)).fetchone()
        events.log(conn, sandbox_id=sandbox_id, case_id=row["case_id"] if row else None, action_id=action_id,
                   kind="fault", actor=actor, detail={"switch": key, "effect": effect, **extra})


class SandboxFaults:
    """Fault source for FaultyProvider that reads each visitor's switches from the database."""

    def __init__(self, db_url: str):
        self.db_url = db_url

    def fire(self, req, key: str) -> bool:
        if key not in BY_KEY:
            return False
        if key == "late_reply" and req.type != "refund":
            return False  # the outbox has no idempotency keys: see providers/faults.py
        if fire_now(self.db_url, req.sandbox_id, key, action_id=req.action_id, effect=_EFFECTS.get(key, "")):
            return True
        if key == "lose_reply":
            return self._lookup_down(req)
        return False

    def _lookup_down(self, req) -> bool:
        """'Provider cannot be asked': the reply is lost, and lookups for this action are refused next."""
        with connect(self.db_url) as conn, conn.transaction():
            if not fire(conn, req.sandbox_id, "lookup_down", action_id=req.action_id,
                        effect=f"provider made the change; its reply was lost, and it will refuse the next "
                               f"{LOOKUP_DOWN_LOOKUPS} lookups"):
                return False
            conn.execute("""update sandboxes set faults = faults || jsonb_build_object(
                                '_lookup_down_action', %s::text, '_lookup_down_left', %s::int)
                            where id = %s""", (str(req.action_id), LOOKUP_DOWN_LOOKUPS, req.sandbox_id))
        return True

    def flag(self, req, key: str) -> bool:
        if key != "lookup_down":
            return False
        with connect(self.db_url) as conn:      # one refused lookup used up; atomic across processes
            row = conn.execute(
                """update sandboxes set faults = jsonb_set(faults, '{_lookup_down_left}',
                                                           to_jsonb((faults->>'_lookup_down_left')::int - 1))
                   where id = %s and faults->>'_lookup_down_action' = %s
                     and coalesce((faults->>'_lookup_down_left')::int, 0) > 0 returning id""",
                (req.sandbox_id, str(req.action_id))).fetchone()
        return row is not None

    def number(self, req, key: str) -> float:
        return 0.0

    def note(self, req, key: str, effect: str, **extra) -> None:
        note(self.db_url, req.sandbox_id, key, action_id=req.action_id, effect=effect, **extra)

    def save(self, sandbox_id, faults: dict) -> None:
        with connect(self.db_url) as conn:
            conn.execute("update sandboxes set faults = %s where id = %s", (Jsonb(faults), sandbox_id))


_EFFECTS = {
    "lose_reply": "provider made the change; its reply was dropped before it reached us",
    "rate_limit": "provider answered 429 Too Many Requests without doing anything",
    "late_reply": "the refund request is held back; the worker gets no reply in time",
}
