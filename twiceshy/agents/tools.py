"""Read-only tools for the Investigator. Every query runs in a READ ONLY transaction, is scoped to
the case's sandbox, and only answers about the case's own order."""
import json

from ..db import connect
from ..states import MONEY_AT_RISK


def _order_arg(description="The order ID for this case, e.g. ORD-1004."):
    return {"type": "object", "properties": {"order_id": {"type": "string", "description": description}},
            "required": ["order_id"], "additionalProperties": False}


TOOL_DEFS = [
    {"name": "get_order", "description": "Order status, total and date.", "input_schema": _order_arg()},
    {"name": "get_payment", "description": "What the customer paid for the order.", "input_schema": _order_arg()},
    {"name": "get_shipment", "description": "Carrier, delivery status and tracking events.",
     "input_schema": _order_arg()},
    {"name": "get_past_refunds", "description": "Refunds already made or in progress for the order.",
     "input_schema": _order_arg()},
    {"name": "get_policy", "description": "The shop's refund policy.",
     "input_schema": {"type": "object", "properties": {}, "required": [], "additionalProperties": False}},
]


class ToolBox:
    def __init__(self, db_url: str, sandbox_id, order_id: str, auto_approve_limit_minor: int):
        self.db_url = db_url
        self.sandbox_id = sandbox_id
        self.order_id = order_id
        self.auto_approve_limit_minor = auto_approve_limit_minor

    def run(self, name: str, args: dict) -> tuple[dict | None, str | None]:
        """Returns (result, error). Never raises for bad model input."""
        handler = getattr(self, f"_{name}", None)
        if name not in {t["name"] for t in TOOL_DEFS} or handler is None:
            return None, f"unknown tool: {name}"
        if name != "get_policy":
            requested = str(args.get("order_id", "")).strip().upper()
            if requested != self.order_id:
                return None, f"{requested or 'missing order_id'} is not the order for this case"
        try:
            with connect(self.db_url) as conn, conn.transaction():
                conn.execute("set transaction read only")
                result = handler(conn)
            return json.loads(json.dumps(result, default=str)), None
        except Exception as e:  # report to the model as a tool error; never crash the case
            return None, f"tool failed: {type(e).__name__}"

    def _get_order(self, conn):
        r = conn.execute("""select id, status, total_minor, currency, placed_at, fictional
                            from orders where sandbox_id = %s and id = %s""",
                         (self.sandbox_id, self.order_id)).fetchone()
        return r or {"found": False}

    def _get_payment(self, conn):
        rows = conn.execute("""select id, amount_minor, currency, captured_at from payments
                               where sandbox_id = %s and order_id = %s""",
                            (self.sandbox_id, self.order_id)).fetchall()
        return {"payments": rows, "total_paid_minor": sum(r["amount_minor"] for r in rows)}

    def _get_shipment(self, conn):
        rows = conn.execute("""select id, carrier, status, events from shipments
                               where sandbox_id = %s and order_id = %s""",
                            (self.sandbox_id, self.order_id)).fetchall()
        return {"shipments": rows}

    def _get_past_refunds(self, conn):
        rows = conn.execute(
            """select amount_minor, currency, state, created_at from actions
               where sandbox_id = %s and order_id = %s and type = 'refund' and state = any(%s)""",
            (self.sandbox_id, self.order_id, list(MONEY_AT_RISK))).fetchall()
        return {"refunds": rows, "total_refunded_or_in_progress_minor": sum(r["amount_minor"] for r in rows)}

    def _get_policy(self, conn):
        return {
            "refund_ceiling": "A refund can never exceed the amount paid minus refunds already made or in progress.",
            "not_received": "Lost or undelivered parcels may be refunded in full.",
            "damaged_or_wrong_item": "Damaged or wrong items may be refunded in full or in part.",
            "in_transit": "Parcels still in transit are not refunded; tell the customer the status.",
            "approval": f"Refunds of {self.auto_approve_limit_minor} minor units or more need a human approver.",
            "currency": "Refunds are made in the order's currency.",
        }
