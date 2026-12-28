"""The outbox message service, as real HTTP endpoints (mounted at /outbox by the web app).

Deliberately NO idempotency: POSTing the same message twice sends two messages. Its only safety
feature is search, so it is the executor's reconciliation that prevents duplicates.
Callers need the shared OUTBOX_TOKEN (generated at startup if not set), so visitors cannot post
messages directly."""
import hmac
import os
import secrets
import uuid

from fastapi import Depends, FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from .db import connect
from .providers.outbox import search_messages, send_message


def token() -> str:
    t = os.environ.get("OUTBOX_TOKEN")
    if not t:
        t = os.environ["OUTBOX_TOKEN"] = secrets.token_hex(16)
    return t


class SendBody(BaseModel):
    sandbox_id: uuid.UUID
    to: str = Field(max_length=200)
    subject: str = Field(max_length=200)
    body: str = Field(max_length=4000)
    metadata: dict = Field(default_factory=dict)


def create_app(db_url: str) -> FastAPI:
    app = FastAPI(title="TwiceShy outbox (no idempotency)", docs_url=None, redoc_url=None, openapi_url=None)

    def auth(authorization: str = Header(default="")):
        if not hmac.compare_digest(authorization.encode(), f"Bearer {token()}".encode()):
            raise HTTPException(status_code=401, detail="missing or wrong outbox token")

    @app.post("/messages", dependencies=[Depends(auth)], status_code=201)
    def post_message(b: SendBody):
        with connect(db_url) as conn:
            mid = send_message(conn, b.sandbox_id, to=b.to, subject=b.subject, body=b.body,
                               metadata={k: str(v)[:200] for k, v in list(b.metadata.items())[:10]})
        return {"id": str(mid)}

    @app.get("/messages", dependencies=[Depends(auth)])
    def get_messages(sandbox_id: uuid.UUID, intent_key: str):
        with connect(db_url) as conn:
            rows = search_messages(conn, sandbox_id, intent_key=intent_key[:200])
        return {"data": [{"id": str(r["id"]), "to": r["to_address"], "subject": r["subject"],
                          "created_at": r["created_at"].isoformat()} for r in rows]}

    return app
