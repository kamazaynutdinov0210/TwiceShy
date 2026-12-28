"""The Claude client can only ever talk to Anthropic, with an Anthropic key."""
import pytest

from twiceshy.config import ConfigError, anthropic_api_key, load_dotenv
from twiceshy.llm import ClaudeLLM, cost_micros

FAKE_ANT_KEY = "sk-ant-test-not-a-real-key"


def test_rejects_a_key_for_another_service(monkeypatch):
    monkeypatch.delenv("TWICESHY_ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-or-v1-something")
    with pytest.raises(ConfigError, match="another service"):
        anthropic_api_key()


def test_prefers_the_twiceshy_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-or-v1-something")
    monkeypatch.setenv("TWICESHY_ANTHROPIC_API_KEY", FAKE_ANT_KEY)
    assert anthropic_api_key() == FAKE_ANT_KEY


def test_missing_key(monkeypatch):
    monkeypatch.delenv("TWICESHY_ANTHROPIC_API_KEY", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ConfigError, match="no Anthropic API key"):
        anthropic_api_key()


def test_base_url_is_pinned_even_if_env_points_elsewhere(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://openrouter.ai/api")
    llm = ClaudeLLM("claude-opus-5-5", api_key=FAKE_ANT_KEY)
    assert llm.client.base_url.host == "api.anthropic.com"


def test_dotenv_does_not_override_real_env(monkeypatch, tmp_path):
    f = tmp_path / ".env"
    f.write_text('# comment\nTS_A="from file"\nTS_B=from file\nTS_EMPTY=\n', encoding="utf-8")
    monkeypatch.setenv("TS_B", "real")
    monkeypatch.delenv("TS_A", raising=False)
    monkeypatch.delenv("TS_EMPTY", raising=False)
    load_dotenv(f)
    import os
    assert os.environ["TS_A"] == "from file"
    assert os.environ["TS_B"] == "real"
    assert "TS_EMPTY" not in os.environ
    monkeypatch.delenv("TS_A")


def test_cost_is_in_micro_dollars():
    assert cost_micros("claude-opus-5-5", 1_000_000, 0) == 4_000_000
    assert cost_micros("unknown-model", 1, 1) == 60  # unknown models priced high
