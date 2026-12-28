"""Choosing the model provider (LLM_PROVIDER) and describing it honestly on screen.

  replay      plays back recorded outputs of a real model (default for the public demo)
  scripted    hand-written outputs for automated tests; shown as "Scripted test model, not AI"
  ollama      a free local model, no key
  openrouter  needs OPENROUTER_API_KEY
  claude      needs TWICESHY_ANTHROPIC_API_KEY

build() raises ConfigError if the chosen provider cannot work (missing key, no recordings, Ollama not
running). It never falls back to another provider."""
from dataclasses import dataclass

from . import samples, switches
from .config import ConfigError, Settings, anthropic_api_key, openrouter_api_key
from .llm import ClaudeLLM, LLMError, LLMResponse, OllamaLLM, OpenRouterLLM, ScriptedLLM
from .recording import NoRecording, ReplayLLM


@dataclass(frozen=True)
class ModelInfo:
    provider: str
    model: str
    kind: str          # recorded | scripted | live
    label: str         # shown on every screen
    recorded_at: str | None = None
    samples_only: bool = False


class ScriptedSamplesLLM:
    """'scripted' provider in the running app: the hand-written outputs from samples.py."""
    model = "scripted"

    def for_case(self, case: dict):
        sample = samples.BY_ID.get(case.get("sample_id") or "")
        if sample is None:
            raise NoRecording("the scripted test model only knows the sample requests")
        return ScriptedLLM(samples.scripted_steps(sample))

    def call(self, **kw):
        raise LLMError("scripted model needs a case")


class FaultyLLM:
    """Wraps any model. When the visitor armed 'model_rubbish', the next call returns rubbish
    instead of asking the model, exactly as a broken model would."""

    RUBBISH = "Sure! Here's what I think: {refund: maybe, amount: lots"

    def __init__(self, inner, db_url: str):
        self.inner = inner
        self.db_url = db_url
        self.model = getattr(inner, "model", "")

    def for_case(self, case: dict):
        bound = self.inner.for_case(case) if hasattr(self.inner, "for_case") else self.inner
        return _BoundFaulty(bound, self.db_url, case)

    def call(self, **kw):
        return self.inner.call(**kw)


class _BoundFaulty:
    def __init__(self, inner, db_url, case):
        self.inner, self.db_url, self.case = inner, db_url, case
        self.model = getattr(inner, "model", "")

    def call(self, *, agent, **kw) -> LLMResponse:
        if switches.fire_now(self.db_url, self.case["sandbox_id"], "model_rubbish", case_id=self.case["id"],
                             effect=f"{agent} model call returned text that is not JSON"):
            return LLMResponse(text=FaultyLLM.RUBBISH, tool_calls=[], stop_reason="end_turn",
                               input_tokens=0, output_tokens=0, cost_usd_micros=0,
                               assistant_content={"role": "assistant", "content": FaultyLLM.RUBBISH},
                               model="(injected rubbish)")
        return self.inner.call(agent=agent, **kw)


def build(settings: Settings, *, check: bool = True):
    """Returns (llm, ModelInfo). Raises ConfigError if the provider cannot be used."""
    p, model = settings.llm_provider, settings.llm_model
    if p == "replay":
        try:
            llm = ReplayLLM(settings.recordings_dir)
        except NoRecording as e:
            raise ConfigError(f"LLM_PROVIDER=replay but {e}. Record some with `python -m twiceshy.record` "
                              "or choose another LLM_PROVIDER") from e
        m = llm.manifest
        return llm, ModelInfo("replay", m["model"], "recorded",
                              f"Recorded model run · {m['model']} via {m['provider']} · recorded "
                              f"{m['recorded_at'][:10]}", m["recorded_at"], samples_only=True)
    if p == "scripted":
        return ScriptedSamplesLLM(), ModelInfo("scripted", "scripted", "scripted",
                                               "Scripted test model · not AI", samples_only=True)
    if p == "ollama":
        llm = OllamaLLM(model, base_url=settings.ollama_url)
        if check:
            try:
                llm.check()
            except LLMError as e:
                raise ConfigError(f"LLM_PROVIDER=ollama: {e}") from e
        return llm, ModelInfo("ollama", model, "live", f"Live local model · {model} via Ollama")
    if p == "openrouter":
        return (OpenRouterLLM(model, api_key=openrouter_api_key()),
                ModelInfo("openrouter", model, "live", f"Live model · {model} via OpenRouter"))
    if p == "claude":
        return (ClaudeLLM(model, api_key=anthropic_api_key()),
                ModelInfo("claude", model, "live", f"Live model · {model} via the Claude API"))
    raise ConfigError(f"unknown LLM_PROVIDER {p}")


def bind(llm, case: dict):
    """Per-case view of a model (replay picks the case's recording). Raises NoRecording."""
    return llm.for_case(case) if hasattr(llm, "for_case") else llm

