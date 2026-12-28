"""Desktop settings: which model, payment provider and database TwiceShy uses on this computer.

Only the desktop app reads or writes this file; the public web demo never does. API keys, the database URL and
the database password are encrypted with Windows DPAPI for the signed-in Windows user, so the file is useless to
another account or on another computer. They are never sent back to the browser: the page only learns whether a
key is saved and its last four characters."""
import base64
import json
import os
import re
import secrets
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ..config import ANTHROPIC_KEY_PREFIX, DEFAULT_MODELS, OPENROUTER_KEY_PREFIX, STRIPE_TEST_PREFIXES

MODEL_PROVIDERS = ("replay", "ollama", "openrouter", "claude")   # 'scripted' is for tests only
PAYMENT_PROVIDERS = ("sim", "stripe")
DB_MODES = ("bundled", "docker", "url")
KEY_NAMES = ("claude", "openrouter", "stripe")
BUNDLED_PORT = 55440
DOCKER_PORT = 55441
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@-]{0,99}")
_ENTROPY = b"TwiceShy desktop settings v1"   # binds the encrypted values to this app as well as to the user


class StoreError(ValueError):
    """A plain message for the person: a wrong key, a bad URL, a file that cannot be read."""


def home() -> Path:
    """%LOCALAPPDATA%\\TwiceShy, or TWICESHY_HOME (tests and development use a folder of their own)."""
    base = os.environ.get("TWICESHY_HOME")
    if base:
        return Path(base)
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "TwiceShy"


def settings_path() -> Path:
    return home() / "settings.json"


# ------------------------------------------------------------------------------------- DPAPI

def _dpapi(data: bytes, protect: bool) -> bytes:
    if sys.platform != "win32":
        raise StoreError("Saved keys are encrypted with Windows DPAPI, so the desktop app runs on Windows only.")
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    def blob(raw: bytes):
        buf = ctypes.create_string_buffer(raw, len(raw))
        return Blob(len(raw), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf

    crypt32, kernel32 = ctypes.windll.crypt32, ctypes.windll.kernel32
    kernel32.LocalFree.argtypes, kernel32.LocalFree.restype = [ctypes.c_void_p], ctypes.c_void_p
    fn = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                   wintypes.DWORD, ctypes.POINTER(Blob)]
    fn.restype = wintypes.BOOL
    data_in, keep_in = blob(data)
    entropy, keep_entropy = blob(_ENTROPY)
    out = Blob()
    descr = ctypes.c_wchar_p("TwiceShy") if protect else None
    if not fn(ctypes.byref(data_in), descr, ctypes.byref(entropy), None, None, 0x1, ctypes.byref(out)):   # UI_FORBIDDEN
        raise StoreError("Windows could not " + ("encrypt" if protect else "decrypt") + " a saved value. "
                         "Saved keys only open for the Windows user who saved them; enter them again.")
    try:
        return ctypes.string_at(out.pbData, out.cbData)
    finally:
        kernel32.LocalFree(ctypes.cast(out.pbData, ctypes.c_void_p))


def protect(plain: str) -> str:
    return base64.b64encode(_dpapi(plain.encode("utf-8"), True)).decode("ascii")


def unprotect(sealed: str) -> str:
    return _dpapi(base64.b64decode(sealed), False).decode("utf-8")


# ---------------------------------------------------------------------------------- settings

@dataclass
class Desktop:
    model_provider: str = "replay"
    models: dict = field(default_factory=dict)        # provider -> model name; empty means the default
    ollama_url: str = "http://127.0.0.1:11434"
    payments: str = "sim"
    db_mode: str = "bundled"
    sealed: dict = field(default_factory=dict)        # name -> DPAPI-encrypted value (base64)
    hints: dict = field(default_factory=dict)         # name -> last four characters, for the page

    def model_for(self, provider: str) -> str:
        return self.models.get(provider) or DEFAULT_MODELS.get(provider) or ""

    def has(self, name: str) -> bool:
        return name in self.sealed

    def secret(self, name: str) -> str | None:
        return unprotect(self.sealed[name]) if name in self.sealed else None

    def set_secret(self, name: str, value: str, hint: bool = True) -> None:
        self.sealed[name] = protect(value)
        if hint:
            self.hints[name] = value[-4:]
        else:
            self.hints.pop(name, None)

    def forget(self, name: str) -> None:
        self.sealed.pop(name, None)
        self.hints.pop(name, None)

    def internal_secret(self, name: str, make=lambda: secrets.token_urlsafe(32)) -> str:
        """A value the app makes for itself (database password, cookie signing key), created on first use."""
        if name not in self.sealed:
            self.set_secret(name, make(), hint=False)
        return self.secret(name)


def load(path: Path | None = None) -> Desktop:
    path = path or settings_path()
    if not path.is_file():
        return Desktop()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        known = {k: raw[k] for k in Desktop.__dataclass_fields__ if k in raw}
        d = Desktop(**known)
    except (ValueError, TypeError) as e:
        raise StoreError(f"The settings file {path} could not be read ({type(e).__name__}). "
                         "Move it away and TwiceShy starts with the default settings.") from e
    if d.model_provider not in MODEL_PROVIDERS:
        d.model_provider = "replay"
    if d.payments not in PAYMENT_PROVIDERS:
        d.payments = "sim"
    if d.db_mode not in DB_MODES:
        d.db_mode = "bundled"
    return d


def save(d: Desktop, path: Path | None = None) -> None:
    path = path or settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(asdict(d), indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)   # never a half-written file


# -------------------------------------------------------------------------------- validation

def check_key(name: str, value: str) -> str:
    value = value.strip()
    if not value:
        raise StoreError("The key is empty.")
    if any(c.isspace() for c in value) or len(value) > 400:
        raise StoreError("That does not look like an API key.")
    prefixes = {"claude": (ANTHROPIC_KEY_PREFIX,), "openrouter": (OPENROUTER_KEY_PREFIX,),
                "stripe": STRIPE_TEST_PREFIXES}[name]
    if not value.startswith(prefixes):
        if name == "stripe":
            raise StoreError("Only Stripe test-mode keys (sk_test_ or rk_test_) are accepted. TwiceShy never "
                             "uses a live key.")
        raise StoreError(f"A {'Claude (Anthropic)' if name == 'claude' else 'OpenRouter'} key starts with "
                         f"{prefixes[0]}. This one looks like a key for another service.")
    return value


def check_model(value: str) -> str:
    value = value.strip()
    if value and not MODEL_NAME.fullmatch(value):
        raise StoreError("A model name uses letters, digits and . _ : / @ - only.")
    return value


def check_url(value: str, kind: str) -> str:
    value = value.strip()
    if kind == "ollama":
        if not re.fullmatch(r"https?://[A-Za-z0-9.\-\[\]:]+(:\d{1,5})?/?", value):
            raise StoreError("The Ollama address looks like http://127.0.0.1:11434")
        return value.rstrip("/")
    if not re.match(r"postgres(ql)?://", value) or any(c.isspace() for c in value) or len(value) > 1000:
        raise StoreError("A Postgres URL starts with postgresql:// (for example the one Supabase shows).")
    return value


def apply_form(d: Desktop, form: dict) -> Desktop:
    """The Connections form, checked. Blank key fields keep the saved key."""
    provider = form.get("provider", d.model_provider)
    if provider not in MODEL_PROVIDERS:
        raise StoreError("Choose one of the listed model providers.")
    payments = form.get("payments", d.payments)
    if payments not in PAYMENT_PROVIDERS:
        raise StoreError("Choose simulated payments or Stripe test mode.")
    db_mode = form.get("db_mode", d.db_mode)
    if db_mode not in DB_MODES:
        raise StoreError("Choose one of the listed databases.")
    for p in ("ollama", "openrouter", "claude"):   # an empty field (the browser leaves it out) means the default
        d.models[p] = check_model(form.get(f"model_{p}", ""))
    if "ollama_url" in form and form["ollama_url"].strip():
        d.ollama_url = check_url(form["ollama_url"], "ollama")
    for name in KEY_NAMES:
        typed = form.get(f"key_{name}", "").strip()
        if typed:
            d.set_secret(name, check_key(name, typed))
    typed_url = form.get("db_url", "").strip()
    if typed_url:
        d.set_secret("database_url", check_url(typed_url, "postgres"), hint=False)
    if provider in ("openrouter", "claude") and not d.has(provider):
        raise StoreError(f"{'Claude' if provider == 'claude' else 'OpenRouter'} needs an API key.")
    if payments == "stripe" and not d.has("stripe"):
        raise StoreError("Stripe test mode needs a test-mode key (sk_test_ or rk_test_).")
    if db_mode == "url" and not d.has("database_url"):
        raise StoreError("Enter the Postgres URL to use.")
    d.model_provider, d.payments, d.db_mode = provider, payments, db_mode
    return d


def shown_choices(d: Desktop, form: dict) -> Desktop:
    """The saved settings with the form's choices on top, for showing the form again. Only listed choices and
    valid names are taken; typed keys and URLs are not (they are never sent back to the browser)."""
    d = Desktop(**{**asdict(d), "models": dict(d.models)})
    if form.get("provider") in MODEL_PROVIDERS:
        d.model_provider = form["provider"]
    if form.get("payments") in PAYMENT_PROVIDERS:
        d.payments = form["payments"]
    if form.get("db_mode") in DB_MODES:
        d.db_mode = form["db_mode"]
    for p in ("ollama", "openrouter", "claude"):
        if MODEL_NAME.fullmatch(form.get(f"model_{p}", "")):
            d.models[p] = form[f"model_{p}"]
    try:
        d.ollama_url = check_url(form.get("ollama_url", ""), "ollama")
    except StoreError:
        pass
    return d


def server_env(d: Desktop, database_url: str) -> dict:
    """Environment for `twiceshy.serve`: only what the chosen providers need."""
    env = {"TWICESHY_DESKTOP": "1", "LLM_PROVIDER": d.model_provider, "PAYMENTS_PROVIDER": d.payments,
           "DATABASE_URL": database_url, "OLLAMA_URL": d.ollama_url, "TRUSTED_PROXY_HOPS": "0",
           "SECRET_KEY": d.internal_secret("secret_key"),   # the same visitor cookie, and so the same cases
           "WORKER_PROCESSES": "2"}
    if d.model_provider != "replay":
        env["LLM_MODEL"] = d.model_for(d.model_provider)
    if d.model_provider == "claude":
        env["TWICESHY_ANTHROPIC_API_KEY"] = d.secret("claude")
    if d.model_provider == "openrouter":
        env["TWICESHY_OPENROUTER_API_KEY"] = d.secret("openrouter")
    if d.payments == "stripe":
        env["STRIPE_SECRET_KEY"] = d.secret("stripe")
    return env


# Variables the server must not inherit from the machine: the desktop settings decide them.
CLEARED_ENV = ("LLM_PROVIDER", "LLM_MODEL", "OLLAMA_URL", "PAYMENTS_PROVIDER", "STRIPE_SECRET_KEY", "DATABASE_URL",
               "ANTHROPIC_API_KEY", "TWICESHY_ANTHROPIC_API_KEY", "OPENROUTER_API_KEY", "TWICESHY_OPENROUTER_API_KEY",
               "TRUSTED_PROXY_HOPS", "SECRET_KEY", "OUTBOX_TOKEN", "OUTBOX_URL", "RECORDINGS_DIR", "HOST", "PORT")
