"""Connection checks for the Connections page: does this key, model or database answer?

Each check makes one small read-only request (list the models, read the key's own details, read the balance,
ask for the server version). Nothing is created, charged or sent to a customer. Keys and URLs are never put
into a result message."""
import re
from dataclasses import dataclass

import httpx

from ..config import ANTHROPIC_API_URL, OPENROUTER_API_URL
from ..providers.stripe import STRIPE_API

TIMEOUT = 8.0


@dataclass(frozen=True)
class Result:
    ok: bool
    message: str

    def as_dict(self) -> dict:
        return {"ok": self.ok, "message": self.message}


def _get(base: str, path: str, transport=None, **kw) -> httpx.Response:
    with httpx.Client(base_url=base, timeout=TIMEOUT, transport=transport, follow_redirects=False) as c:
        return c.get(path, **kw)


def _unreachable(who: str, e: Exception) -> Result:
    kind = "timed out" if isinstance(e, httpx.TimeoutException) else f"could not be reached ({type(e).__name__})"
    return Result(False, f"{who} {kind}. Check the internet connection or the address.")


def claude(key: str, model: str, transport=None) -> Result:
    try:
        r = _get(ANTHROPIC_API_URL, "/v1/models", transport, params={"limit": 1000},
                 headers={"x-api-key": key, "anthropic-version": "2023-06-01"})
    except httpx.HTTPError as e:
        return _unreachable("Anthropic", e)
    if r.status_code in (401, 403):
        return Result(False, f"Anthropic refused this key (HTTP {r.status_code}).")
    if r.status_code != 200:
        return Result(False, f"Anthropic answered HTTP {r.status_code}. Try again in a minute.")
    ids = {m.get("id") for m in (r.json().get("data") or []) if isinstance(m, dict)}
    if model and model not in ids:
        return Result(False, f"The key works, but the model {model} is not available to it.")
    return Result(True, f"Connected. The key works and {model} is available.")


def openrouter(key: str, model: str, transport=None) -> Result:
    try:
        r = _get(OPENROUTER_API_URL, "/key", transport, headers={"Authorization": f"Bearer {key}"})
    except httpx.HTTPError as e:
        return _unreachable("OpenRouter", e)
    if r.status_code in (401, 403):
        return Result(False, f"OpenRouter refused this key (HTTP {r.status_code}).")
    if r.status_code != 200:
        return Result(False, f"OpenRouter answered HTTP {r.status_code}. Try again in a minute.")
    data = r.json().get("data") or {}
    left = data.get("limit_remaining")
    extra = f" Credit left on this key: {left}." if isinstance(left, (int, float)) else ""
    return Result(True, f"Connected. The key works; requests will use {model}.{extra}")


def ollama(url: str, model: str, transport=None) -> Result:
    try:
        r = _get(url, "/api/tags", transport)
    except httpx.HTTPError as e:
        return _unreachable("Ollama", e)
    if r.status_code != 200:
        return Result(False, f"Ollama answered HTTP {r.status_code}.")
    names = {m.get("name") for m in (r.json().get("models") or []) if isinstance(m, dict)}
    if model and model not in names:
        return Result(False, f"Ollama answers, but {model} is not downloaded there. Run: ollama pull {model}")
    return Result(True, f"Connected. {len(names)} local model{'s' if len(names) != 1 else ''}; {model} is ready.")


def stripe(key: str, transport=None) -> Result:
    try:
        r = _get(STRIPE_API, "/v1/balance", transport, auth=(key, ""))
    except httpx.HTTPError as e:
        return _unreachable("Stripe", e)
    if r.status_code in (401, 403):
        return Result(False, f"Stripe refused this key (HTTP {r.status_code}).")
    if r.status_code != 200:
        return Result(False, f"Stripe answered HTTP {r.status_code}.")
    if r.json().get("livemode"):
        return Result(False, "That is a live Stripe key. TwiceShy only ever uses test mode.")
    return Result(True, "Connected to Stripe in test mode. No real money can move.")


def database(url: str) -> Result:
    import psycopg
    try:
        with psycopg.connect(url, connect_timeout=5) as conn:
            version = conn.execute("show server_version").fetchone()[0]
    except Exception as e:   # say what failed, never the URL (it holds the password)
        first = re.sub(r"postgres(ql)?://\S+", "[url]", str(e).strip().splitlines()[0] if str(e).strip() else "")
        return Result(False, f"Could not connect: {type(e).__name__}{': ' + first[:160] if first else ''}")
    return Result(True, f"Connected to PostgreSQL {version}.")
