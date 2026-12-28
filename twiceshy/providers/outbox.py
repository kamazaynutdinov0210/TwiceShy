"""Outbox message service. Deliberately has NO idempotency: sending twice sends two messages.
Its only safety feature is search, so the executor's reconciliation is what prevents duplicates."""
import psycopg
from psycopg.types.json import Jsonb

from ..db import connect
from .base import ActionRequest, ProviderUnavailable, ProviderUnknown


def send_message(conn, sandbox_id, *, to: str, subject: str, body: str, metadata: dict) -> str:
    return conn.execute(
        """insert into outbox.messages (sandbox_id, to_address, subject, body, metadata)
           values (%s, %s, %s, %s, %s) returning id""",
        (sandbox_id, to, subject, body, Jsonb(metadata))).fetchone()["id"]


def search_messages(conn, sandbox_id, *, intent_key: str) -> list[dict]:
    return conn.execute(
        """select id, to_address, subject, created_at from outbox.messages
           where sandbox_id = %s and metadata->>'intent_key' = %s order by created_at""",
        (sandbox_id, intent_key)).fetchall()


class OutboxProvider:
    name = "outbox"

    def __init__(self, db_url: str):
        self.db_url = db_url

    def execute(self, req: ActionRequest, timeout: float) -> str:
        p = req.payload
        try:
            with connect(self.db_url) as conn:
                conn.execute("select set_config('statement_timeout', %s, false)",
                             (str(int(timeout * 1000)),))
                return str(send_message(conn, req.sandbox_id, to=p["to"], subject=p["subject"],
                                        body=p["body"], metadata={"intent_key": req.intent_key}))
        except psycopg.OperationalError as e:
            raise ProviderUnknown(f"outbox error: {type(e).__name__}") from e

    def lookup(self, req: ActionRequest, timeout: float) -> str | None:
        found = self.records(req, timeout)
        return found[0] if found else None

    def records(self, req: ActionRequest, timeout: float) -> list[str]:
        try:
            with connect(self.db_url) as conn:
                conn.execute("select set_config('statement_timeout', %s, false)",
                             (str(int(timeout * 1000)),))
                found = search_messages(conn, req.sandbox_id, intent_key=req.intent_key)
        except psycopg.OperationalError as e:
            raise ProviderUnavailable(f"outbox search failed: {type(e).__name__}") from e
        return [str(m["id"]) for m in found]


class HttpOutboxProvider:
    """The same outbox, reached over HTTP (what the worker uses). Network failures map to
    'unknown' on send and 'cannot tell' on search, like any remote service."""
    name = "outbox-http"

    def __init__(self, base_url: str = "", token: str = "", client=None):
        import httpx
        self._httpx = httpx
        self.client = client or httpx.Client(base_url=base_url)
        self.headers = {"Authorization": f"Bearer {token}"}

    def execute(self, req: ActionRequest, timeout: float) -> str:
        p = req.payload
        try:
            r = self.client.post("/messages", headers=self.headers, timeout=timeout, json={
                "sandbox_id": req.sandbox_id, "to": p["to"], "subject": p["subject"], "body": p["body"],
                "metadata": {"intent_key": req.intent_key, "action_id": req.action_id}})
        except self._httpx.HTTPError as e:
            raise ProviderUnknown(f"outbox HTTP error: {type(e).__name__}") from e
        if r.status_code == 201:
            return r.json()["id"]
        if 400 <= r.status_code < 500 and r.status_code != 429:
            from .base import ProviderRejected
            raise ProviderRejected(f"outbox refused: HTTP {r.status_code}")
        raise ProviderUnknown(f"outbox answered HTTP {r.status_code}")

    def lookup(self, req: ActionRequest, timeout: float) -> str | None:
        found = self.records(req, timeout)
        return found[0] if found else None

    def records(self, req: ActionRequest, timeout: float) -> list[str]:
        try:
            r = self.client.get("/messages", headers=self.headers, timeout=timeout,
                                params={"sandbox_id": req.sandbox_id, "intent_key": req.intent_key})
        except self._httpx.HTTPError as e:
            raise ProviderUnavailable(f"outbox search failed: {type(e).__name__}") from e
        if r.status_code != 200:
            raise ProviderUnavailable(f"outbox search answered HTTP {r.status_code}")
        return [str(m["id"]) for m in r.json()["data"]]
