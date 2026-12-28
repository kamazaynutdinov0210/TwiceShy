"""Recorded model runs.

RecordingLLM wraps a real model and writes down every call: the request (as a fingerprint) and the
answer (or the error). ReplayLLM plays those answers back, in order, for the same sample request.

A replayed answer is only used if the request is the same as when it was recorded, apart from
values that differ between sandboxes (UUIDs, timestamps, simulated charge ids). If anything else
differs, replay refuses (LLMError) and the case goes to a human: a recording is never stretched to
fit a conversation it did not come from."""
import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .llm import LLMError, LLMResponse, ToolCall

_UUID = re.compile(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b")
_TS = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}(?::?\d{2})?)?")
_SIM_ID = re.compile(r"\bsim_(ch|re)_[0-9a-f]{8,16}")


class NoRecording(Exception):
    """There is no recorded run for this request (free text, or a sample never recorded)."""


def normalize(text: str) -> str:
    text = _UUID.sub("<uuid>", text)
    text = _TS.sub("<ts>", text)
    return _SIM_ID.sub(r"sim_\1_<id>", text)


def fingerprint(*, agent: str, system: str, messages: list, schema: dict, tools) -> str:
    raw = json.dumps({"agent": agent, "system": system, "messages": messages, "schema": schema,
                      "tools": tools}, sort_keys=True, default=_jsonable)
    return hashlib.sha256(normalize(raw).encode()).hexdigest()


def _jsonable(o):
    if hasattr(o, "model_dump"):
        return o.model_dump()
    if isinstance(o, (set, tuple)):
        return list(o)
    return str(o)


def _plain(o):
    return json.loads(json.dumps(o, default=_jsonable))


# ------------------------------------------------------------------------------------ record

@dataclass
class RecordingLLM:
    inner: object
    calls: list = field(default_factory=list)

    def call(self, *, agent, system, messages, schema, tools=None, effort="medium") -> LLMResponse:
        fp = fingerprint(agent=agent, system=system, messages=messages, schema=schema, tools=tools)
        entry = {"agent": agent, "request": fp}
        try:
            resp = self.inner.call(agent=agent, system=system, messages=messages, schema=schema,
                                   tools=tools, effort=effort)
        except LLMError as e:
            entry["error"] = str(e)
            self.calls.append(entry)
            raise
        resp.assistant_content = _plain(resp.assistant_content)
        entry["response"] = {
            "text": resp.text, "stop_reason": resp.stop_reason,
            "tool_calls": [{"id": t.id, "name": t.name, "input": t.input} for t in resp.tool_calls],
            "assistant_content": resp.assistant_content, "input_tokens": resp.input_tokens,
            "output_tokens": resp.output_tokens, "cost_usd_micros": resp.cost_usd_micros,
            "model": resp.model,
        }
        self.calls.append(entry)
        return resp


def save_recording(directory: Path, *, sample_id: str, provider: str, model: str, calls: list,
                   outcome: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{sample_id}.json"
    path.write_text(json.dumps({
        "sample_id": sample_id, "provider": provider, "model": model,
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "outcome": outcome, "calls": calls}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def write_manifest(directory: Path, *, provider: str, model: str, samples: list[str]) -> None:
    (directory / "manifest.json").write_text(json.dumps({
        "provider": provider, "model": model,
        "recorded_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "samples": samples,
        "note": "Real model outputs recorded with `python -m twiceshy.record`. Replayed in the public demo."},
        indent=1) + "\n", encoding="utf-8")


def load_manifest(directory: Path) -> dict | None:
    p = directory / "manifest.json"
    if not p.is_file():
        return None
    m = json.loads(p.read_text(encoding="utf-8"))
    m["samples"] = [s for s in m.get("samples", []) if (directory / f"{s}.json").is_file()]
    return m if m["samples"] else None


# ------------------------------------------------------------------------------------ replay

class ReplayLLM:
    """Plays back a recording. Bind it to a case with for_case(case) before use."""

    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.manifest = load_manifest(self.directory)
        if self.manifest is None:
            raise NoRecording(f"no recordings in {self.directory}")
        self.model = self.manifest["model"]

    def for_case(self, case: dict) -> "_BoundReplay":
        sample_id = case.get("sample_id")
        if not sample_id or sample_id not in self.manifest["samples"]:
            raise NoRecording("free-text requests cannot be answered in the recorded demo")
        data = json.loads((self.directory / f"{sample_id}.json").read_text(encoding="utf-8"))
        return _BoundReplay(data["calls"], data["model"])

    def call(self, **kw):
        raise LLMError("replay needs a case: call for_case(case) first")


class _BoundReplay:
    def __init__(self, calls: list, model: str, *, check_requests: bool = True):
        self.calls = list(calls)
        self.model = model
        self.check_requests = check_requests

    def call(self, *, agent, system, messages, schema, tools=None, effort="medium") -> LLMResponse:
        if not self.calls:
            raise LLMError("recording has no more answers for this case")
        entry = self.calls.pop(0)
        if entry["agent"] != agent:
            raise LLMError(f"recording mismatch: expected a {entry['agent']} call, got {agent}")
        if self.check_requests and entry.get("request"):
            fp = fingerprint(agent=agent, system=system, messages=messages, schema=schema, tools=tools)
            if fp != entry["request"]:
                raise LLMError("recording mismatch: this request differs from the recorded one")
        if "error" in entry:
            raise LLMError(f"(recorded) {entry['error']}")
        r = entry["response"]
        return LLMResponse(text=r["text"], stop_reason=r["stop_reason"],
                           tool_calls=[ToolCall(t["id"], t["name"], t["input"]) for t in r["tool_calls"]],
                           input_tokens=r["input_tokens"], output_tokens=r["output_tokens"],
                           cost_usd_micros=0,  # replay costs nothing
                           assistant_content=r["assistant_content"], model=r.get("model") or self.model)
