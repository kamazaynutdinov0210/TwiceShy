"""Thin model interface: Claude, OpenRouter and Ollama clients, plus a scripted fake for tests.

Models only ever return JSON that matches a schema, or ask for one of our read-only tools.
Nothing a model returns can change anything: the pipeline validates it and code decides.
"""
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

import anthropic
import httpx

from .config import ANTHROPIC_API_URL, OPENROUTER_API_URL


class LLMError(Exception):
    """The model call failed or gave no usable answer (transport error, refusal, cut off)."""


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    input: dict


@dataclass
class LLMResponse:
    text: str | None                      # the JSON answer, when the model finished
    tool_calls: list[ToolCall]
    stop_reason: str
    input_tokens: int
    output_tokens: int
    cost_usd_micros: int
    assistant_content: Any = None         # opaque; appended back verbatim in tool loops
    model: str = ""


class LLM(Protocol):
    def call(self, *, agent: str, system: str, messages: list, schema: dict,
             tools: list | None = None, effort: str = "medium") -> LLMResponse: ...


# USD per million tokens (input, output). Unknown models are priced high, never low.
PRICES = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-2": (8.0, 40.0),
}
_UNKNOWN_PRICE = (10.0, 50.0)

# Models that accept server-side refusal fallbacks (beta). A refused request is re-run on a
# fallback model inside the same call instead of simply stopping.
_FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-fable-5-1", "claude-fable-5-2",
                    "claude-sonnet-5-5"}
_FALLBACK_BETA = "server-side-fallback-2026-07-01"


def cost_micros(model: str, input_tokens: int, output_tokens: int) -> int:
    pin, pout = PRICES.get(model, _UNKNOWN_PRICE)
    return int(round(input_tokens * pin + output_tokens * pout))  # $/1M tokens == micro-$/token


class ClaudeLLM:
    def __init__(self, model: str, *, api_key: str, base_url: str = ANTHROPIC_API_URL,
                 timeout: float = 60.0, max_retries: int = 2, max_tokens: int = 8000):
        self.model = model
        self.max_tokens = max_tokens
        # base_url is passed explicitly so an ANTHROPIC_BASE_URL in the environment (for example one
        # pointing at a third-party proxy) can never redirect our key elsewhere.
        # The SDK retries transient errors with backoff itself; timeout bounds each attempt.
        self.client = anthropic.Anthropic(api_key=api_key, base_url=base_url, timeout=timeout,
                                          max_retries=max_retries)

    def call(self, *, agent, system, messages, schema, tools=None, effort="medium") -> LLMResponse:
        kwargs: dict = dict(
            model=self.model, max_tokens=self.max_tokens, system=system, messages=messages,
            output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        )
        if tools:
            kwargs["tools"] = [{**t, "strict": True} for t in tools]
        try:
            if self.model in _FALLBACK_MODELS:
                resp = self.client.beta.messages.create(betas=[_FALLBACK_BETA], fallbacks="default",
                                                        **kwargs)
            else:
                resp = self.client.messages.create(**kwargs)
        except anthropic.APIConnectionError as e:   # includes timeouts
            raise LLMError(f"connection: {type(e).__name__}") from e
        except anthropic.RateLimitError as e:
            raise LLMError("rate limited after SDK retries") from e
        except anthropic.APIStatusError as e:
            raise LLMError(f"API status {e.status_code}") from e

        usage = resp.usage
        cost = cost_micros(resp.model or self.model, usage.input_tokens, usage.output_tokens)
        if resp.stop_reason == "refusal":
            raise LLMError("model refused")
        if resp.stop_reason == "max_tokens":
            raise LLMError("output cut off at max_tokens")
        text = next((b.text for b in resp.content if b.type == "text"), None)
        calls = [ToolCall(b.id, b.name, dict(b.input)) for b in resp.content if b.type == "tool_use"]
        return LLMResponse(text=text, tool_calls=calls, stop_reason=resp.stop_reason,
                           input_tokens=usage.input_tokens, output_tokens=usage.output_tokens,
                           cost_usd_micros=cost, assistant_content=resp.content, model=resp.model)


class OpenRouterLLM:
    """OpenRouter chat-completions (OpenAI-compatible) client, used for free models.

    The pipeline speaks one message format (Anthropic-style: tool_result blocks in a user turn);
    this class converts it. require_parameters makes OpenRouter route only to providers that support
    every parameter we send (tools and the JSON schema), so the schema is not silently ignored.
    Our own pydantic validation still checks every answer: free models can be unreliable."""

    def __init__(self, model: str, *, api_key: str, base_url: str = OPENROUTER_API_URL,
                 timeout: float = 90.0, max_retries: int = 2, max_tokens: int = 8000,
                 transport: httpx.BaseTransport | None = None, sleep=time.sleep):
        self.model = model
        self.max_tokens = max_tokens
        self.max_retries = max_retries
        self._sleep = sleep
        self.http = httpx.Client(
            base_url=base_url, timeout=timeout, transport=transport,
            headers={"Authorization": f"Bearer {api_key}", "X-OpenRouter-Title": "TwiceShy"})

    @staticmethod
    def to_openai_messages(system: str, messages: list) -> list:
        out = [{"role": "system", "content": system}]
        for m in messages:
            content = m["content"]
            if m["role"] == "assistant" and isinstance(content, dict):
                out.append(content)                      # assistant message exactly as returned
            elif m["role"] == "user" and isinstance(content, list) and content \
                    and all(b.get("type") == "tool_result" for b in content):
                for b in content:
                    out.append({"role": "tool", "tool_call_id": b["tool_use_id"], "content": b["content"]})
            else:
                out.append({"role": m["role"], "content": content})
        return out

    @staticmethod
    def to_openai_tools(tools: list) -> list:
        return [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                  "parameters": t["input_schema"]}} for t in tools]

    def call(self, *, agent, system, messages, schema, tools=None, effort="medium") -> LLMResponse:
        body: dict = {
            "model": self.model,
            "max_tokens": self.max_tokens,
            "messages": self.to_openai_messages(system, messages),
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": f"{agent}_output", "strict": True, "schema": schema}},
            "provider": {"require_parameters": True},
            "plugins": [{"id": "response-healing"}],
        }
        if tools:
            body["tools"] = self.to_openai_tools(tools)
        data = self._post(body)
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        if choice.get("finish_reason") == "length":
            raise LLMError("output cut off at max_tokens")
        calls = []
        for tc in msg.get("tool_calls") or []:
            try:
                args = json.loads(tc["function"].get("arguments") or "{}")
            except (json.JSONDecodeError, TypeError) as e:
                raise LLMError("tool call arguments were not valid JSON") from e
            calls.append(ToolCall(tc["id"], tc["function"]["name"], args if isinstance(args, dict) else {}))
        usage = data.get("usage") or {}
        cost = int(round(float(usage.get("cost") or 0) * 1_000_000))  # OpenRouter: 1 credit = $1
        assistant = {"role": "assistant", "content": msg.get("content")}
        if msg.get("tool_calls"):
            assistant["tool_calls"] = msg["tool_calls"]
        return LLMResponse(text=_strip_fences(msg.get("content")), tool_calls=calls,
                           stop_reason=choice.get("finish_reason") or "", input_tokens=usage.get("prompt_tokens", 0),
                           output_tokens=usage.get("completion_tokens", 0), cost_usd_micros=cost,
                           assistant_content=assistant, model=data.get("model") or self.model)

    def _post(self, body: dict) -> dict:
        for attempt in range(self.max_retries + 1):
            try:
                r = self.http.post("/chat/completions", json=body)
            except httpx.TimeoutException as e:
                raise LLMError("timeout") from e
            except httpx.HTTPError as e:
                raise LLMError(f"connection: {type(e).__name__}") from e
            if r.status_code == 200:
                data = r.json()
                if "error" in data:  # errors can also arrive inside a 200 body
                    raise LLMError(f"provider error: {str(data['error'].get('message', ''))[:200]}")
                return data
            retryable = r.status_code == 429 or r.status_code >= 500
            if retryable and attempt < self.max_retries:
                wait = r.headers.get("Retry-After")
                self._sleep(min(float(wait), 20.0) if wait and wait.replace(".", "", 1).isdigit()
                            else 2.0 * (2 ** attempt))
                continue
            try:
                message = r.json().get("error", {}).get("message", "")
            except ValueError:
                message = ""
            raise LLMError(f"HTTP {r.status_code}: {str(message)[:200]}")
        raise LLMError("unreachable")


_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)


def _strip_fences(text: str | None) -> str | None:
    if text is None:
        return None
    text = text.strip()
    m = _FENCE.match(text)
    return m.group(1) if m else text


@dataclass
class ScriptedLLM:
    """Test/offline model. `script[agent]` is a list of steps, consumed in order. A step is:
      dict                          -> final JSON answer
      ("tool", name, input)         -> one tool call
      ("raw", "text")               -> raw text answer (e.g. rubbish)
      ("error", "message")          -> LLMError
    """
    script: dict[str, list] = field(default_factory=dict)
    calls: list[tuple[str, list]] = field(default_factory=list)
    model: str = "scripted"
    cost_usd_micros: int = 1000     # a placeholder per call; no model is called

    def call(self, *, agent, system, messages, schema, tools=None, effort="medium") -> LLMResponse:
        self.calls.append((agent, messages))
        steps = self.script.get(agent) or []
        if not steps:
            raise LLMError(f"script exhausted for {agent}")
        step = steps.pop(0)
        common = dict(stop_reason="end_turn", input_tokens=100, output_tokens=50,
                      cost_usd_micros=self.cost_usd_micros, model=self.model)
        if isinstance(step, dict):
            text = json.dumps(step)
            return LLMResponse(text=text, tool_calls=[], assistant_content=[{"type": "text", "text": text}],
                               **common)
        kind = step[0]
        if kind == "tool":
            tc = ToolCall(id=f"tu_{len(self.calls)}", name=step[1], input=step[2])
            common["stop_reason"] = "tool_use"
            return LLMResponse(text=None, tool_calls=[tc], assistant_content=[
                {"type": "tool_use", "id": tc.id, "name": tc.name, "input": tc.input}], **common)
        if kind == "raw":
            return LLMResponse(text=step[1], tool_calls=[], assistant_content=[{"type": "text", "text": step[1]}],
                               **common)
        if kind == "error":
            raise LLMError(step[1])
        raise ValueError(f"bad script step {step!r}")


class OllamaLLM:
    """Local model through Ollama's native chat API. Free, no key, runs on this machine.

    Ollama suppresses tool calls when a JSON schema is set, so a turn that offers tools is sent
    without the schema; when the model then answers in text instead of calling a tool, one more
    call asks for the final answer constrained to the schema. Our pydantic validation still checks
    every answer: small local models make mistakes."""

    def __init__(self, model: str, *, base_url: str = "http://127.0.0.1:11434", timeout: float = 180.0,
                 think: bool = False, transport: httpx.BaseTransport | None = None):
        self.model = model
        self.think = think
        self.http = httpx.Client(base_url=base_url, timeout=timeout, transport=transport)

    def check(self) -> None:
        """Raise LLMError unless the server answers and has the model (used at startup)."""
        try:
            r = self.http.post("/api/show", json={"model": self.model}, timeout=10)
        except httpx.HTTPError as e:
            raise LLMError(f"Ollama is not reachable: {type(e).__name__}") from e
        if r.status_code != 200:
            raise LLMError(f"Ollama does not have model {self.model!r} (HTTP {r.status_code})")

    @staticmethod
    def to_ollama_messages(system: str, messages: list) -> list:
        out = [{"role": "system", "content": system}]
        names: dict[str, str] = {}
        for m in messages:
            content = m["content"]
            if m["role"] == "assistant" and isinstance(content, dict):
                for tc in content.get("tool_calls") or []:
                    names[tc.get("id", "")] = tc["function"]["name"]
                out.append(content)
            elif m["role"] == "user" and isinstance(content, list) and content \
                    and all(b.get("type") == "tool_result" for b in content):
                for b in content:
                    out.append({"role": "tool", "content": b["content"], "tool_call_id": b["tool_use_id"],
                                "tool_name": names.get(b["tool_use_id"], "")})
            else:
                out.append({"role": m["role"], "content": content})
        return out

    def _chat(self, messages: list, *, tools=None, schema=None) -> dict:
        body: dict = {"model": self.model, "messages": messages, "stream": False, "think": self.think,
                      "keep_alive": "30m", "options": {"temperature": 0, "seed": 7, "num_ctx": 8192}}
        if tools:
            body["tools"] = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                                               "parameters": t["input_schema"]}} for t in tools]
        if schema:
            body["format"] = schema
        try:
            r = self.http.post("/api/chat", json=body)
        except httpx.TimeoutException as e:
            raise LLMError("timeout") from e
        except httpx.HTTPError as e:
            raise LLMError(f"connection: {type(e).__name__}") from e
        if r.status_code != 200:
            try:
                msg = r.json().get("error", "")
            except ValueError:
                msg = ""
            raise LLMError(f"HTTP {r.status_code}: {str(msg)[:200]}")
        data = r.json()
        if data.get("done_reason") == "length":
            raise LLMError("output cut off")
        return data

    def call(self, *, agent, system, messages, schema, tools=None, effort="medium") -> LLMResponse:
        msgs = self.to_ollama_messages(system, messages)
        data = self._chat(msgs, tools=tools, schema=None if tools else schema)
        msg = data.get("message") or {}
        tokens_in, tokens_out = data.get("prompt_eval_count", 0), data.get("eval_count", 0)
        calls = []
        for i, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function") or {}
            args = fn.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError as e:
                    raise LLMError("tool call arguments were not valid JSON") from e
            tc_id = tc.get("id") or f"call_{len(messages)}_{i}"
            calls.append(ToolCall(tc_id, fn.get("name", ""), args if isinstance(args, dict) else {}))
        text = _strip_fences(msg.get("content")) or None
        if not calls and tools and not _is_json_object(text):
            # Final answer turn: ask again, constrained to the schema, without tools.
            follow = msgs + [{"role": "assistant", "content": msg.get("content") or ""},
                             {"role": "user", "content": "Give your final answer now, as JSON that matches "
                                                         "the required schema. No other text."}]
            data2 = self._chat(follow, schema=schema)
            text = _strip_fences((data2.get("message") or {}).get("content")) or None
            tokens_in += data2.get("prompt_eval_count", 0)
            tokens_out += data2.get("eval_count", 0)
        assistant = {"role": "assistant", "content": msg.get("content") or ""}
        if calls:
            assistant["tool_calls"] = [{"id": c.id, "function": {"name": c.name, "arguments": c.input}}
                                       for c in calls]
        return LLMResponse(text=None if calls else text, tool_calls=calls,
                           stop_reason="tool_use" if calls else "end_turn", input_tokens=tokens_in,
                           output_tokens=tokens_out, cost_usd_micros=0, assistant_content=assistant,
                           model=self.model)


def _is_json_object(text: str | None) -> bool:
    if not text:
        return False
    try:
        return isinstance(json.loads(text), dict)
    except json.JSONDecodeError:
        return False
