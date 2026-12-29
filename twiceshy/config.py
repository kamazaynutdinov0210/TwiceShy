"""Settings from environment variables (plus an optional local .env). Secrets are never logged or rendered.

Every choice that needs a secret is validated here, at startup: if the app is told to use a provider
whose key is missing or wrong, it refuses to start. It never falls back silently."""
import os
from dataclasses import dataclass, field
from pathlib import Path

from . import rules

ROOT = Path(__file__).resolve().parent.parent
DOTENV_PATH = ROOT / ".env"
RECORDINGS_DIR = ROOT / "recordings"

STRIPE_TEST_PREFIXES = ("sk_test_", "rk_test_")
ANTHROPIC_API_URL = "https://api.anthropic.com"   # pinned: ANTHROPIC_BASE_URL is deliberately ignored
ANTHROPIC_KEY_PREFIX = "sk-ant-"
OPENROUTER_API_URL = "https://openrouter.ai/api/v1"   # pinned
OPENROUTER_KEY_PREFIX = "sk-or-"

# Model providers. 'scripted' is for automated tests and is never presented as AI.
LLM_PROVIDERS = ("replay", "scripted", "ollama", "openrouter", "claude")
DEFAULT_MODELS = {"replay": None, "scripted": "scripted", "ollama": "qwen3.5:4b",
                  "openrouter": "z-ai/glm-5.3:free", "claude": "claude-opus-5-5"}
PAYMENT_PROVIDERS = ("sim", "stripe")
MAX_PROXY_HOPS = 5


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Settings:
    database_url: str = field(repr=False)
    llm_provider: str = "replay"
    llm_model: str | None = None
    payments_provider: str = "sim"
    stripe_secret_key: str | None = field(default=None, repr=False)
    ollama_url: str = "http://127.0.0.1:11434"
    recordings_dir: Path = RECORDINGS_DIR
    trusted_proxy_hops: int = 0       # proxies in front of the app that append to X-Forwarded-For


def load_dotenv(path: Path = DOTENV_PATH) -> None:
    """Minimal .env reader for local runs. Real environment variables always win.
    The file is git-ignored and docker-ignored; hosts set real environment variables instead."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and value and key not in os.environ:
            os.environ[key] = value


def load_settings() -> Settings:
    """Read and validate. Raises ConfigError with a plain message when something is wrong."""
    if os.environ.get("TWICESHY_DESKTOP") != "1":   # the desktop app passes every setting itself
        load_dotenv()
    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        raise ConfigError("DATABASE_URL is not set")

    provider = (os.environ.get("LLM_PROVIDER") or "replay").strip().lower()
    if provider == "anthropic":
        provider = "claude"
    if provider not in LLM_PROVIDERS:
        raise ConfigError(f"LLM_PROVIDER must be one of {', '.join(LLM_PROVIDERS)} (got {provider!r})")
    model = os.environ.get("LLM_MODEL") or DEFAULT_MODELS[provider]
    if provider == "openrouter":
        openrouter_api_key()          # raises if missing or wrong
    elif provider == "claude":
        anthropic_api_key()

    payments = (os.environ.get("PAYMENTS_PROVIDER") or "sim").strip().lower()
    if payments not in PAYMENT_PROVIDERS:
        raise ConfigError(f"PAYMENTS_PROVIDER must be one of {', '.join(PAYMENT_PROVIDERS)}")
    stripe_key = os.environ.get("STRIPE_SECRET_KEY") or None
    if stripe_key and not stripe_key.startswith(STRIPE_TEST_PREFIXES):
        # Hard stop: this project only ever talks to Stripe test mode.
        raise ConfigError("STRIPE_SECRET_KEY must be a test-mode key (sk_test_ or rk_test_)")
    if payments == "stripe" and not stripe_key:
        raise ConfigError("PAYMENTS_PROVIDER=stripe needs STRIPE_SECRET_KEY (a test-mode key)")

    # Too many hops would trust an entry the client wrote, so only a small whole number is accepted.
    hops = (os.environ.get("TRUSTED_PROXY_HOPS") or "0").strip()
    if hops not in {str(n) for n in range(MAX_PROXY_HOPS + 1)}:
        raise ConfigError(f"TRUSTED_PROXY_HOPS must be a whole number from 0 to {MAX_PROXY_HOPS}: the number "
                          f"of proxies in front of the app (3 on Render), got {hops!r}")

    try:
        rules.self_check()
    except (ValueError, rules.RustRulesError) as e:
        raise ConfigError(str(e)) from e

    return Settings(
        database_url=database_url,
        llm_provider=provider,
        llm_model=model,
        payments_provider=payments,
        stripe_secret_key=stripe_key,
        ollama_url=os.environ.get("OLLAMA_URL") or "http://127.0.0.1:11434",
        recordings_dir=Path(os.environ.get("RECORDINGS_DIR") or RECORDINGS_DIR),
        trusted_proxy_hops=int(hops),
    )


def anthropic_api_key() -> str:
    """TWICESHY_ANTHROPIC_API_KEY first (so a machine-wide ANTHROPIC_API_KEY meant for another tool
    is never picked up by accident), then ANTHROPIC_API_KEY. Must look like an Anthropic key."""
    key = os.environ.get("TWICESHY_ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise ConfigError("LLM_PROVIDER=claude but no Anthropic API key: set TWICESHY_ANTHROPIC_API_KEY")
    if not key.startswith(ANTHROPIC_KEY_PREFIX):
        raise ConfigError(f"the Anthropic API key does not start with {ANTHROPIC_KEY_PREFIX}; "
                          "it looks like a key for another service")
    return key


def openrouter_api_key() -> str:
    key = os.environ.get("TWICESHY_OPENROUTER_API_KEY") or os.environ.get("OPENROUTER_API_KEY")
    if not key:
        raise ConfigError("LLM_PROVIDER=openrouter but no OpenRouter API key: set OPENROUTER_API_KEY")
    if not key.startswith(OPENROUTER_KEY_PREFIX):
        raise ConfigError(f"the OpenRouter API key does not start with {OPENROUTER_KEY_PREFIX}")
    return key


def env_float(name: str, default: float) -> float:
    return float(os.environ.get(name) or default)


def env_int(name: str, default: int) -> int:
    return int(os.environ.get(name) or default)
