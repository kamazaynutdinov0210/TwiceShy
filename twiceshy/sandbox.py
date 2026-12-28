"""Sandboxes isolate visitors, scoreboard runs and tests. Each gets its own copy of the FICTIONAL seed."""
from psycopg.types.json import Jsonb

from .db import connect

SHOP_ID = "shop-kedai-contoh"   # fictional shop
CURRENCY = "MYR"
# Fixed dates, so every sandbox sees exactly the same facts (recorded model runs replay cleanly).
SEED_EPOCH = "2026-12-01T10:00:00+08:00"

# Fictional orders. Names and emails are invented; example.com is reserved for documentation.
SEED_ORDERS = [
    {"id": "ORD-1001", "customer": "Aina Rahman", "total_minor": 12900, "status": "delivered",
     "shipment": ("Pos Laju", "delivered")},
    {"id": "ORD-1002", "customer": "Daniel Tan", "total_minor": 4550, "status": "delivered",
     "shipment": ("J&T", "delivered")},
    {"id": "ORD-1003", "customer": "Priya Nair", "total_minor": 23800, "status": "in_transit",
     "shipment": ("DHL", "in_transit")},
    {"id": "ORD-1004", "customer": "Hafiz Ismail", "total_minor": 8900, "status": "lost",
     "shipment": ("Pos Laju", "lost_in_transit")},
    {"id": "ORD-1005", "customer": "Mei Ling Wong", "total_minor": 15600, "status": "delivered",
     "shipment": ("Ninja Van", "delivered")},
    {"id": "ORD-1006", "customer": "Arjun Pillai", "total_minor": 3200, "status": "delivered",
     "shipment": ("J&T", "delivered")},
    {"id": "ORD-1007", "customer": "Nurul Huda", "total_minor": 51000, "status": "delivered",
     "shipment": ("DHL", "delivered")},
    {"id": "ORD-1008", "customer": "Kevin Lim", "total_minor": 7400, "status": "returned",
     "shipment": ("Ninja Van", "returned_to_sender")},
]


def create_sandbox(db_url: str, kind: str = "visitor", faults: dict | None = None) -> str:
    with connect(db_url) as conn, conn.transaction():
        sid = conn.execute("insert into sandboxes (kind, faults) values (%s, %s) returning id",
                           (kind, Jsonb(faults or {}))).fetchone()["id"]
        short = str(sid).replace("-", "")[:8]
        for i, o in enumerate(SEED_ORDERS):
            email = o["customer"].lower().replace(" ", ".") + "@example.com"
            conn.execute(
                """insert into orders (sandbox_id, id, shop_id, customer_name, customer_email,
                                       currency, total_minor, status, placed_at)
                   values (%s, %s, %s, %s, %s, %s, %s, %s, %s::timestamptz + make_interval(days => %s))""",
                (sid, o["id"], SHOP_ID, o["customer"], email, CURRENCY, o["total_minor"],
                 o["status"], SEED_EPOCH, i))
            charge_id = f"sim_ch_{short}_{o['id']}"
            conn.execute(
                "insert into sim.charges (sandbox_id, id, amount_minor, currency) values (%s, %s, %s, %s)",
                (sid, charge_id, o["total_minor"], CURRENCY))
            conn.execute(
                """insert into payments (sandbox_id, id, order_id, amount_minor, currency, provider,
                                         provider_payment_id, captured_at)
                   values (%s, %s, %s, %s, %s, 'sim', %s, %s::timestamptz + make_interval(days => %s))""",
                (sid, f"PAY-{o['id'][4:]}", o["id"], o["total_minor"], CURRENCY, charge_id, SEED_EPOCH, i))
            carrier, status = o["shipment"]
            conn.execute(
                """insert into shipments (sandbox_id, id, order_id, carrier, status, events)
                   values (%s, %s, %s, %s, %s, %s)""",
                (sid, f"SHP-{o['id'][4:]}", o["id"], carrier, status,
                 Jsonb([{"status": status, "note": "fictional tracking event"}])))
    return str(sid)


def purge_sandbox(db_url: str, sandbox_id: str) -> None:
    """Delete a sandbox and everything in it. The only path allowed to delete events."""
    with connect(db_url) as conn, conn.transaction():
        conn.execute("set local twiceshy.allow_purge = 'on'")
        conn.execute("delete from sandboxes where id = %s", (sandbox_id,))
