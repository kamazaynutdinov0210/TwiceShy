"""Append-only event log writer. Always called inside the same transaction as the change it records."""
from psycopg.types.json import Jsonb


def log(conn, *, sandbox_id, kind: str, actor: str, case_id=None, action_id=None,
        from_state: str | None = None, to_state: str | None = None, detail: dict | None = None):
    conn.execute(
        """insert into events (sandbox_id, case_id, action_id, kind, from_state, to_state, actor, detail)
           values (%s, %s, %s, %s, %s, %s, %s, %s)""",
        (sandbox_id, case_id, action_id, kind, from_state, to_state, actor, Jsonb(detail or {})))
