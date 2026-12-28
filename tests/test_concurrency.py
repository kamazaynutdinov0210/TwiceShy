"""Two workers, same action or same job, same moment."""
import threading

from twiceshy import jobs
from twiceshy.db import connect
from twiceshy.worker import process_one


def _run_together(*fns):
    barrier = threading.Barrier(len(fns))
    results, errors = [None] * len(fns), []

    def wrap(i, fn):
        try:
            barrier.wait()
            results[i] = fn()
        except BaseException as e:  # surface thread errors in the test
            errors.append(e)

    threads = [threading.Thread(target=wrap, args=(i, fn)) for i, fn in enumerate(fns)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert not errors, errors
    return results


def test_same_action_two_workers_same_moment(world):
    action = world.refund_action(2500)
    world.faults["delay"] = 0.5  # keep the first call in flight while the second worker arrives
    a, b = world.executor("wA"), world.executor("wB")
    outs = _run_together(lambda: a.run(action["id"]).status, lambda: b.run(action["id"]).status)
    assert "succeeded" in outs
    assert world.refunds_made(action["intent_key"]) == 1
    assert sum(1 for c in world.refunds.calls if c.op == "execute") == 1


def test_same_job_delivered_twice_same_moment(world):
    action = world.refund_action(2500)
    world.faults["delay"] = 0.5
    with connect(world.db_url) as conn:
        jobs.enqueue(conn, world.sandbox_id, "execute_action", action_id=action["id"])
        jobs.enqueue(conn, world.sandbox_id, "execute_action", action_id=action["id"])
    a, b = world.executor("wA"), world.executor("wB")
    _run_together(lambda: process_one(world.db_url, "wA", a, sandbox_id=world.sandbox_id),
                  lambda: process_one(world.db_url, "wB", b, sandbox_id=world.sandbox_id))
    # drain anything re-queued (e.g. the 'busy' duplicate)
    for _ in range(5):
        process_one(world.db_url, "wA", a, sandbox_id=world.sandbox_id)
    assert world.action(action["id"])["state"] == "succeeded"
    assert world.refunds_made(action["intent_key"]) == 1
    with connect(world.db_url) as conn:
        statuses = [r["status"] for r in conn.execute(
            "select status from jobs where action_id = %s", (action["id"],))]
    assert statuses == ["done", "done"]


def test_job_claims_never_overlap(world):
    with connect(world.db_url) as conn:
        for _ in range(2):
            jobs.enqueue(conn, world.sandbox_id, "reconcile")
    got = _run_together(
        lambda: jobs.claim(world.db_url, "wA", lease_seconds=30, sandbox_id=world.sandbox_id),
        lambda: jobs.claim(world.db_url, "wB", lease_seconds=30, sandbox_id=world.sandbox_id))
    assert all(got) and got[0]["id"] != got[1]["id"]


def test_expired_job_lease_is_redelivered(world):
    with connect(world.db_url) as conn:
        jobs.enqueue(conn, world.sandbox_id, "reconcile")
    first = jobs.claim(world.db_url, "wA", lease_seconds=30, sandbox_id=world.sandbox_id)
    assert jobs.claim(world.db_url, "wB", lease_seconds=30, sandbox_id=world.sandbox_id) is None
    with connect(world.db_url) as conn:
        conn.execute("update jobs set lease_expires_at = now() - interval '1 second' where id = %s",
                     (first["id"],))
    again = jobs.claim(world.db_url, "wB", lease_seconds=30, sandbox_id=world.sandbox_id)
    assert again["id"] == first["id"] and again["attempts"] == 2
