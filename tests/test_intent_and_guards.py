"""Intent key, unique constraint, and database guards."""
import psycopg
import pytest

from twiceshy.db import connect
from twiceshy.intent import intent_key

BASE = dict(shop_id="shop-1", order_id="ORD-1", action_type="refund",
            amount_minor=1500, currency="MYR", case_id="case-1")


def test_intent_key_is_deterministic():
    assert intent_key(**BASE) == intent_key(**BASE)
    assert len(intent_key(**BASE)) == 64


@pytest.mark.parametrize("field,value", [
    ("shop_id", "shop-2"), ("order_id", "ORD-2"), ("action_type", "message"),
    ("amount_minor", 1501), ("currency", "USD"), ("case_id", "case-2"),
])
def test_intent_key_changes_with_every_field(field, value):
    assert intent_key(**{**BASE, field: value}) != intent_key(**BASE)


def test_intent_key_normalises_currency_case():
    assert intent_key(**{**BASE, "currency": "myr"}) == intent_key(**BASE)


def test_intent_key_fields_cannot_collide_by_concatenation():
    a = intent_key(**{**BASE, "shop_id": "a|b", "order_id": "c"})
    b = intent_key(**{**BASE, "shop_id": "a", "order_id": "b|c"})
    assert a != b


def test_proposing_same_intent_twice_returns_one_action(world):
    case = world.new_case()
    first = world.refund_action(1000, case=case, ready=False)
    second = world.refund_action(1000, case=case, ready=False)
    assert first["id"] == second["id"]
    with connect(world.db_url) as conn:
        n = conn.execute("select count(*) as n from actions where case_id = %s",
                         (case["id"],)).fetchone()["n"]
    assert n == 1


def test_database_rejects_illegal_transition(world):
    action = world.refund_action(1000, ready=False)
    with pytest.raises(psycopg.errors.RaiseException, match="illegal action transition"):
        with connect(world.db_url) as conn:
            conn.execute("update actions set state = 'succeeded' where id = %s", (action["id"],))


def test_database_rejects_amount_change_after_proposal(world):
    action = world.refund_action(1000, ready=False)
    with pytest.raises(psycopg.errors.RaiseException, match="immutable"):
        with connect(world.db_url) as conn:
            conn.execute("update actions set amount_minor = 999999 where id = %s", (action["id"],))


def test_database_rejects_insert_not_in_proposed(world):
    case = world.new_case()
    with pytest.raises(psycopg.errors.RaiseException, match="inserted as proposed"):
        with connect(world.db_url) as conn:
            conn.execute(
                "insert into actions (sandbox_id, case_id, type, amount_minor, currency,"
                " intent_key, state) values (%s, %s, 'refund', 100, 'MYR', 'k-x', 'ready')",
                (world.sandbox_id, case["id"]))


def test_event_log_rejects_edits(world):
    action = world.refund_action(1000)
    with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
        with connect(world.db_url) as conn:
            conn.execute("update events set actor = 'x' where action_id = %s", (action["id"],))
