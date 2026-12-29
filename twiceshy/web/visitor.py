"""Per-visitor isolation, CSRF and rate limits. No login: each browser gets its own sandbox (a
signed cookie), with its own copy of the fictional shop data, its own cases and its own Break-it
switches. Nothing one visitor does touches another visitor's sandbox.

Rate limits count per sandbox, per client address and, for the costly actions, for everyone
together. The client address comes from X-Forwarded-For only as far as the configured number of
proxies in front of the app (apply_proxy_hops): anything further left was written by the client."""
import hashlib
import hmac
import os
import secrets
import uuid
from urllib.parse import parse_qs

from fastapi import HTTPException, Request

from .. import sandbox
from ..db import connect

SECRET = (os.environ.get("SECRET_KEY") or secrets.token_hex(32)).encode()
SANDBOX_COOKIE = "ts_sb"
CSRF_COOKIE = "ts_csrf"
COOKIE_MAX_AGE = 24 * 3600

# (limit, window seconds). Limits per sandbox and per client address stop one visitor from crowding
# out the others. The global ones (key ALL) bound the total whatever address a request comes from:
# rows copied into new sandboxes and jobs queued for the shared workers.
ALL = "all"
LIMITS = {
    "new_sandbox_ip": (20, 3600),
    "new_sandbox_global": (300, 3600),
    "new_case_sandbox": (8, 600),
    "new_case_ip": (40, 600),
    "new_case_global": (120, 600),
    "post_sandbox": (60, 60),
    "kill_sandbox": (3, 60),
    "kill_ip": (5, 600),
    "kill_global": (10, 600),
    "resolve_sandbox": (10, 60),     # resolve panel: each "check provider again" asks the provider
    "scoreboard_global": (1, 600),
}


class RateLimited(HTTPException):
    def __init__(self, what: str):
        super().__init__(status_code=429, detail=f"Too many requests ({what}). Please wait a little and try again.")


def sign(value: str) -> str:
    mac = hmac.new(SECRET, value.encode(), hashlib.sha256).hexdigest()[:32]
    return f"{value}.{mac}"


def unsign(signed: str | None) -> str | None:
    if not signed or "." not in signed:
        return None
    value, mac = signed.rsplit(".", 1)
    good = hmac.new(SECRET, value.encode(), hashlib.sha256).hexdigest()[:32]
    return value if hmac.compare_digest(mac.encode(), good.encode()) else None


def _header_entries(scope: dict, name: bytes) -> list[str]:
    """Comma-separated entries of a header, left to right, across repeated headers."""
    out: list[str] = []
    for key, value in scope.get("headers") or []:
        if key == name:
            out += [v.strip() for v in value.decode("latin-1").split(",") if v.strip()]
    return out


def forwarded_for(scope: dict) -> list[str]:
    return _header_entries(scope, b"x-forwarded-for")


def forwarded_proto(scope: dict) -> list[str]:
    return _header_entries(scope, b"x-forwarded-proto")


def apply_proxy_hops(scope: dict, hops: int) -> None:
    """Set the request's client address and scheme, trusting only the `hops` proxies in front of us.

    Each proxy appends the address that connected to it to X-Forwarded-For, after whatever was already
    there. So the entry `hops` places from the right was written by our outermost proxy; everything to
    its left is the client's own text and is ignored, however it looks. With 0 hops both headers are
    ignored and the TCP peer is the client. With fewer entries than hops the request did not pass
    through all our proxies, and the TCP peer is kept.

    X-Forwarded-Proto is read at the same position. Many proxies do not append to it but pass one value
    along: then the last entry counts, if X-Forwarded-For shows that the request came through all of them.
    A client that forges it changes only the HSTS header and the Secure flag of its own answers.

    On Render three X-Forwarded-For entries reach the app (TRUSTED_PROXY_HOPS=3 in render.yaml), as the
    `visitor_new` log line shows; docs/THREAT_MODEL.md says how to check that after a deploy."""
    if hops <= 0:
        return
    fwd = forwarded_for(scope)
    if len(fwd) >= hops:
        scope["client"] = (fwd[-hops], 0)
    proto = [p.lower() for p in forwarded_proto(scope)]
    if len(proto) >= hops:
        scheme = proto[-hops]
    else:
        scheme = proto[-1] if proto and len(fwd) >= hops else ""
    if scheme in ("http", "https"):
        scope["scheme"] = scheme


def client_ip_bucket(request: Request) -> str:
    """The client address as apply_proxy_hops decided it. Only a keyed hash is ever stored."""
    ip = request.client.host if request.client else "unknown"
    return "ip:" + hmac.new(SECRET, ip.encode(), hashlib.sha256).hexdigest()[:16]  # never store the IP


def hit(db_url: str, name: str, key: str) -> None:
    """Fixed-window counter in Postgres (works across processes). Raises RateLimited."""
    limit, window = LIMITS[name]
    with connect(db_url) as conn:
        n = conn.execute(
            """insert into rate_limits (bucket, window_start, count)
               values (%s, to_timestamp(floor(extract(epoch from now()) / %s) * %s), 1)
               on conflict (bucket, window_start) do update set count = rate_limits.count + 1
               returning count""", (f"{name}:{key}", window, window)).fetchone()["count"]
    if n > limit:
        raise RateLimited(name.replace("_", " "))


def resolve_sandbox(db_url: str, request: Request) -> tuple[str, bool]:
    """Returns (sandbox_id, is_new). Creates a sandbox for a new visitor (rate limited per IP)."""
    raw = unsign(request.cookies.get(SANDBOX_COOKIE))
    if raw:
        try:
            uuid.UUID(raw)
            with connect(db_url) as conn:
                row = conn.execute("""update sandboxes set last_seen_at = now()
                                      where id = %s and kind = 'visitor' returning id""", (raw,)).fetchone()
            if row:
                return str(row["id"]), False
        except ValueError:
            pass
    count_new_sandbox(db_url, request)
    return sandbox.create_sandbox(db_url, kind="visitor"), True


def count_new_sandbox(db_url: str, request: Request) -> None:
    """Every new sandbox, for a new visitor or a reset, counts per client address and globally."""
    hit(db_url, "new_sandbox_ip", client_ip_bucket(request))
    hit(db_url, "new_sandbox_global", ALL)


def csrf_token(request: Request) -> str:
    return request.cookies.get(CSRF_COOKIE) or secrets.token_urlsafe(24)


async def read_form(request: Request, max_bytes: int = 16_384) -> dict:
    """The posted fields. Whatever a client sends gives a dict or a 4xx, never a server error."""
    body = b""
    async for chunk in request.stream():      # a chunked body has no length to check beforehand
        body += chunk
        if len(body) > max_bytes:
            raise HTTPException(status_code=413, detail="Request too large.")
    try:
        fields = parse_qs(body.decode("utf-8", "replace"), max_num_fields=20)
    except ValueError:
        raise HTTPException(status_code=400, detail="That form has too many fields.")
    return {k: v[0].replace("\x00", "\ufffd") for k, v in fields.items()}      # Postgres text cannot hold a NUL


def check_csrf(request: Request, form: dict) -> None:
    cookie = request.cookies.get(CSRF_COOKIE, "")
    sent = form.get("csrf", "")
    if not cookie or not hmac.compare_digest(cookie.encode(), sent.encode()):
        raise HTTPException(status_code=403, detail="The form expired or came from another site. Reload the page and try again.")
