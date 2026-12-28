"""OpenRouter client: request shape, message conversion, retries, errors. No network."""
import json

import httpx
import pytest

from twiceshy.config import ConfigError, openrouter_api_key
from twiceshy.llm import LLMError, OpenRouterLLM

SCHEMA = {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"],
          "additionalProperties": False}
TOOLS = [{"name": "get_order", "description": "d",
          "input_schema": {"type": "object", "properties": {"order_id": {"type": "string"}},
                           "required": ["order_id"], "additionalProperties": False}}]


def client(handler, **kw):
    return OpenRouterLLM("z-ai/glm-5.3:free", api_key="sk-or-test", transport=httpx.MockTransport(handler),
                         sleep=lambda s: None, **kw)


def ok(message, usage=None, finish="stop"):
    return httpx.Response(200, json={"model": "z-ai/glm-5.3:free",
                                     "choices": [{"message": message, "finish_reason": finish}],
                                     "usage": usage or {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0}})


def test_request_shape_and_json_answer():
    seen = {}

    def handler(req):
        seen["url"] = str(req.url)
        seen["auth"] = req.headers["authorization"]
        seen["body"] = json.loads(req.content)
        return ok({"role": "assistant", "content": '{"a": "x"}'})

    r = client(handler).call(agent="intake", system="sys", messages=[{"role": "user", "content": "hi"}],
                             schema=SCHEMA, tools=TOOLS)
    assert seen["url"] == "https://openrouter.ai/api/v1/chat/completions"
    assert seen["auth"] == "Bearer sk-or-test"
    b = seen["body"]
    assert b["response_format"]["json_schema"]["schema"] == SCHEMA
    assert b["response_format"]["json_schema"]["strict"] is True
    assert b["provider"] == {"require_parameters": True}
    assert b["messages"][0] == {"role": "system", "content": "sys"}
    assert b["tools"][0]["function"]["parameters"] == TOOLS[0]["input_schema"]
    assert r.text == '{"a": "x"}' and r.cost_usd_micros == 0


def test_tool_calls_and_tool_results_round_trip():
    def handler(req):
        return ok({"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_1", "type": "function",
             "function": {"name": "get_order", "arguments": '{"order_id": "ORD-1"}'}}]}, finish="tool_calls")

    llm = client(handler)
    r = llm.call(agent="investigator", system="s", messages=[{"role": "user", "content": "go"}], schema=SCHEMA,
                 tools=TOOLS)
    assert r.tool_calls[0].name == "get_order" and r.tool_calls[0].input == {"order_id": "ORD-1"}
    history = [{"role": "user", "content": "go"},
               {"role": "assistant", "content": r.assistant_content},
               {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "call_1",
                                             "content": '{"id": "ORD-1"}', "is_error": False}]}]
    msgs = OpenRouterLLM.to_openai_messages("s", history)
    assert msgs[2]["tool_calls"][0]["id"] == "call_1"
    assert msgs[3] == {"role": "tool", "tool_call_id": "call_1", "content": '{"id": "ORD-1"}'}


def test_bad_tool_arguments_are_an_error():
    def handler(req):
        return ok({"role": "assistant", "content": None, "tool_calls": [
            {"id": "c", "type": "function", "function": {"name": "get_order", "arguments": "{oops"}}]})

    with pytest.raises(LLMError, match="not valid JSON"):
        client(handler).call(agent="i", system="s", messages=[{"role": "user", "content": "x"}], schema=SCHEMA)


def test_429_is_retried_then_succeeds():
    calls = []

    def handler(req):
        calls.append(1)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "1"}, json={"error": {"code": 429, "message": "Rate limit exceeded"}})
        return ok({"role": "assistant", "content": '{"a": "x"}'})

    assert client(handler).call(agent="i", system="s", messages=[{"role": "user", "content": "x"}],
                                schema=SCHEMA).text == '{"a": "x"}'
    assert len(calls) == 2


def test_429_after_retries_is_an_error():
    def handler(req):
        return httpx.Response(429, json={"error": {"code": 429, "message": "Rate limit exceeded"}})

    with pytest.raises(LLMError, match="HTTP 429"):
        client(handler, max_retries=1).call(agent="i", system="s", messages=[{"role": "user", "content": "x"}],
                                            schema=SCHEMA)


def test_401_is_not_retried():
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response(401, json={"error": {"code": 401, "message": "No auth"}})

    with pytest.raises(LLMError, match="HTTP 401"):
        client(handler).call(agent="i", system="s", messages=[{"role": "user", "content": "x"}], schema=SCHEMA)
    assert len(calls) == 1


def test_cut_off_output_is_an_error():
    def handler(req):
        return ok({"role": "assistant", "content": '{"a": "x'}, finish="length")

    with pytest.raises(LLMError, match="cut off"):
        client(handler).call(agent="i", system="s", messages=[{"role": "user", "content": "x"}], schema=SCHEMA)


def test_code_fences_are_stripped():
    def handler(req):
        return ok({"role": "assistant", "content": '```json\n{"a": "x"}\n```'})

    assert client(handler).call(agent="i", system="s", messages=[{"role": "user", "content": "x"}],
                                schema=SCHEMA).text == '{"a": "x"}'


def test_base_url_is_pinned():
    llm = OpenRouterLLM("m", api_key="sk-or-test")
    assert str(llm.http.base_url) == "https://openrouter.ai/api/v1/"


def test_openrouter_key_guard(monkeypatch):
    monkeypatch.delenv("TWICESHY_OPENROUTER_API_KEY", raising=False)
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-ant-wrong")
    with pytest.raises(ConfigError):
        openrouter_api_key()
    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-v1-ok")
    assert openrouter_api_key() == "sk-or-v1-ok"
