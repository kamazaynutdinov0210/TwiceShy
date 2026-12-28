"""Cases: one customer request each."""
from . import events

MAX_MESSAGE_CHARS = 2000


def create_case(conn, sandbox_id, shop_id: str, customer_message: str, order_id: str | None = None,
                sample_id: str | None = None):
    if len(customer_message) > MAX_MESSAGE_CHARS:
        raise ValueError(f"message longer than {MAX_MESSAGE_CHARS} characters")
    with conn.transaction():
        case = conn.execute(
            """insert into cases (sandbox_id, shop_id, order_id, customer_message, sample_id)
               values (%s, %s, %s, %s, %s) returning *""",
            (sandbox_id, shop_id, order_id, customer_message, sample_id)).fetchone()
        events.log(conn, sandbox_id=sandbox_id, case_id=case["id"], kind="case", actor="customer",
                   to_state="new", detail={"order_id": order_id, "sample_id": sample_id})
    return case
