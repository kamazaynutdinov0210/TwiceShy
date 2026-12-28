"""The launch token: only the app window that the launcher opened may use the Connections page.

A loopback connection whose Host header names this computer is not proof enough: a reverse proxy on the same
machine with default settings sends exactly that for every visitor. So the launcher makes one random token per
launch and gives it to every server process it starts, in the environment (TWICESHY_DESKTOP_TOKEN). The token
is never logged, never saved and never put in a URL. The app window comes in through /desktop/open with a
one-time code made from the token, which works once and for two minutes. That route puts the token in an
HttpOnly, SameSite=Strict cookie, and the Connections routes compare the cookie with the token."""
import hashlib
import hmac
import secrets
import time

ENV = "TWICESHY_DESKTOP_TOKEN"
COOKIE = "ts_desk"
CODE_SECONDS = 120


def new_token() -> str:
    return secrets.token_urlsafe(32)


def _mac(token: str, expires: int, nonce: str) -> str:
    return hmac.new(token.encode(), f"open|{expires}|{nonce}".encode(), hashlib.sha256).hexdigest()


def open_code(token: str, now: float | None = None) -> str:
    """A code for /desktop/open: proof that the launcher sent this window, without the token itself."""
    expires = int((time.time() if now is None else now) + CODE_SECONDS)
    nonce = secrets.token_urlsafe(12)
    return f"{expires}.{nonce}.{_mac(token, expires, nonce)}"


def check_code(token: str, code: str, now: float | None = None) -> str | None:
    """The code's nonce if `token` made it and it has not expired; otherwise None."""
    parts = code.split(".")
    if not token or len(parts) != 3 or not (parts[0].isascii() and parts[0].isdigit() and len(parts[0]) <= 12):
        return None
    expires, nonce, mac = int(parts[0]), parts[1], parts[2]
    if expires < (time.time() if now is None else now):
        return None
    return nonce if hmac.compare_digest(_mac(token, expires, nonce).encode(), mac.encode()) else None


def matches(token: str, presented: str | None) -> bool:
    """The cookie against the launch token, in constant time. With no token configured nothing matches."""
    return bool(token) and presented is not None and secrets.compare_digest(presented.encode(), token.encode())
