"""Database access: plain SQL over psycopg 3."""
from contextlib import contextmanager

import psycopg
from psycopg.rows import dict_row


def connect(database_url: str) -> psycopg.Connection:
    # prepare_threshold=None keeps us compatible with Supabase's transaction pooler.
    return psycopg.connect(database_url, row_factory=dict_row, prepare_threshold=None,
                           connect_timeout=10)


@contextmanager
def transaction(database_url: str):
    with connect(database_url) as conn:
        with conn.transaction():
            yield conn
