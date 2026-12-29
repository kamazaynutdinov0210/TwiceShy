"""The rule core and its Rust port (twiceshy/rules.py). The recorded cases are always checked against the Python rules.
The tests that need the Rust module are skipped when it is not built. Set REQUIRE_RUST=1 after a build: a module that
does not load is then a failure, not a skip."""
import json
import os
import re
import subprocess
import sys
import types
from pathlib import Path

import pytest

from helpers import happy_script
from twiceshy import policy, rulecore, rules, states
from twiceshy.config import ConfigError, load_settings
from twiceshy.db import connect
from twiceshy.intent import intent_key
from twiceshy.llm import ScriptedLLM

CASES = Path(__file__).resolve().parent.parent / "rust" / "rulecore-rs" / "cases.jsonl"
KEY = dict(shop_id="shop", order_id="ORD-1001", action_type="refund", amount_minor=2500, currency="myr", case_id="c1")


def _built() -> bool:
    try:
        rules._module()
        return True
    except rules.RustRulesError:
        if os.environ.get("REQUIRE_RUST") == "1":
            raise
        return False


needs_rust = pytest.mark.skipif(not _built(), reason="the Rust rules module is not built")


def _plain(v):
    """A recorded value as Python has it: markers for None and for whole numbers beyond 2**53."""
    if isinstance(v, list):
        return [_plain(x) for x in v]
    if isinstance(v, dict):
        if set(v) == {"$undefined"}:
            return None
        return int(v["$int"]) if set(v) == {"$int"} else {k: _plain(x) for k, x in v.items()}
    return v


def _recorded():
    for line in CASES.read_text(encoding="utf-8").strip().split("\n"):   # splitlines would also split at U+2028
        case = json.loads(line)
        yield case["fn"], _plain(case["args"]), _plain(case["ok"])


def _fake(monkeypatch, **changed):
    """A stand-in for the Rust module: the Python rules, except for the functions given."""
    names = ("policy_decision", "intent_digest", "action_step_allowed", "case_step_allowed")
    module = types.SimpleNamespace(**{**{n: getattr(rulecore, n) for n in names}, **changed})
    monkeypatch.setattr(rules, "_module", lambda: module)


def _decide(amount=2500):
    return policy.decide_refund(facts=policy.OrderFacts("ORD-1001", "MYR", 12900, 0), amount_minor=amount, currency="MYR",
                                auto_approve_limit_minor=5000, reviewer_approved=True, suspicious=False)


# ------------------------------------------------------------------ the contract both versions keep

def test_python_rules_still_give_every_recorded_answer():
    """If this fails, a rule changed in Python: record again and change rust/rulecore-rs/src/port.rs too."""
    cases = list(_recorded())
    assert len(cases) > 2000
    for fn, args, want in cases:
        assert getattr(rulecore, fn)(*args) == want, (fn, args)


@needs_rust
def test_rust_rules_give_every_recorded_answer():
    for fn, args, want in _recorded():
        assert rules._same(rules._rust(fn, *args), want), (fn, args)


def test_the_database_trigger_has_the_same_action_steps(db_url):
    with connect(db_url) as conn:
        source = conn.execute("select prosrc from pg_proc where proname = 'actions_guard'").fetchone()["prosrc"]
    in_trigger = set(re.findall(r"'(\w+)>(\w+)'", source))
    assert in_trigger == {(a, b) for a, targets in states.TRANSITIONS.items() for b in targets}


# ------------------------------------------------------------------ choosing the engine

def test_python_is_the_default_and_never_loads_the_rust_module(monkeypatch):
    monkeypatch.delenv("RULES_ENGINE", raising=False)
    monkeypatch.setattr(rules, "_module", lambda: pytest.fail("the Rust module was asked for"))
    rules.self_check()
    assert _decide().decision == "auto_approve"
    assert rules.intent_key(**KEY) == intent_key(**KEY)


@pytest.mark.parametrize("name", ["go", "rust,python", "1"])
def test_an_unknown_engine_stops_the_start(monkeypatch, name):
    monkeypatch.setenv("RULES_ENGINE", name)
    with pytest.raises(ConfigError, match="RULES_ENGINE must be one of python, shadow, rust"):
        load_settings()


@pytest.mark.parametrize("name", ["shadow", "rust"])
def test_a_missing_module_stops_the_start(monkeypatch, name):
    monkeypatch.setenv("RULES_ENGINE", name)
    monkeypatch.setattr(rules, "MODULE", "rulecore_rs_that_is_not_built")
    with pytest.raises(ConfigError, match="not built or cannot be loaded"):
        load_settings()


@pytest.mark.parametrize("name", ["shadow", "rust"])
def test_a_module_built_before_a_rule_changed_stops_the_start(monkeypatch, name):
    """Here the module still approves amounts up to and including the limit."""
    monkeypatch.setenv("RULES_ENGINE", name)
    _fake(monkeypatch, policy_decision=lambda *a: rulecore.policy_decision(*a[:5], a[5] + 1, *a[6:]))
    with pytest.raises(ConfigError, match="do not agree"):
        load_settings()


# ------------------------------------------------------------------ shadow: Python answers, always

@pytest.mark.parametrize("answer", [{"decision": "auto_approve", "reasons": [], "refundable_minor": 0}, None, 1])
def test_shadow_returns_the_python_answer_and_logs_the_difference(monkeypatch, answer):
    monkeypatch.setenv("RULES_ENGINE", "shadow")
    _fake(monkeypatch, policy_decision=lambda *a: answer)
    logged = []
    monkeypatch.setattr(rules.log, "error", logged.append)
    assert _decide(12901).decision == "reject"
    assert len(logged) == 1 and logged[0].startswith("rules_mismatch rule=policy_decision")


def test_one_is_not_taken_for_true(monkeypatch):
    monkeypatch.setenv("RULES_ENGINE", "shadow")
    _fake(monkeypatch, action_step_allowed=lambda a, b: 1)
    logged = []
    monkeypatch.setattr(rules.log, "error", logged.append)
    rules.check_action_step("ready", "executing")
    assert len(logged) == 1


class Panic(BaseException):
    """Like PyO3's PanicException, which `except Exception` does not catch."""


def _panics(*args):
    raise Panic("index out of bounds")


def test_a_panic_in_shadow_changes_nothing(monkeypatch):
    monkeypatch.setenv("RULES_ENGINE", "shadow")
    _fake(monkeypatch, policy_decision=_panics)
    logged = []
    monkeypatch.setattr(rules.log, "error", logged.append)
    assert _decide().decision == "auto_approve"
    assert "Panic: index out of bounds" in logged[0]


# ------------------------------------------------------------------ rust: Rust answers, or the call fails

def test_a_panic_in_rust_mode_is_an_ordinary_error_and_python_does_not_step_in(monkeypatch):
    monkeypatch.setenv("RULES_ENGINE", "rust")
    _fake(monkeypatch, policy_decision=_panics)
    with pytest.raises(rules.RustRulesError, match="policy_decision failed"):
        _decide()


def test_a_failing_rust_rule_sends_the_case_to_a_person_and_moves_no_money(flow, monkeypatch):
    monkeypatch.setenv("RULES_ENGINE", "rust")
    _fake(monkeypatch, policy_decision=_panics)
    case = flow.case(order_id="ORD-1006")
    assert flow.run(case, ScriptedLLM(happy_script("ORD-1006", 3200))) == "needs_human"
    assert flow.actions(case) == [] and flow.w.refunds_made() == 0


@pytest.mark.parametrize("broken", ["action_step_allowed", "case_step_allowed", "intent_digest"])
def test_a_rust_failure_after_the_provider_was_called_loses_nothing(flow, monkeypatch, broken):
    """The refund is made while the rule works, then the rule breaks: the result must still be saved, the customer
    told, and the provider not asked for a second refund."""
    monkeypatch.setenv("RULES_ENGINE", "rust")
    logged = []
    monkeypatch.setattr(rules.log, "error", logged.append)
    real = flow.w.refunds.execute

    def then_break(*args):
        result = real(*args)
        _fake(monkeypatch, **{broken: _panics})
        return result

    _fake(monkeypatch)
    monkeypatch.setattr(flow.w.refunds, "execute", then_break)
    case = flow.case(order_id="ORD-1006")
    assert flow.run(case, ScriptedLLM(happy_script("ORD-1006", 3200))) == "executing"
    flow.drain()
    assert flow.status(case) == "resolved" and flow.w.refunds_made() == 1
    assert [a["state"] for a in flow.actions(case)] == ["succeeded", "succeeded"]
    assert any(line.startswith(f"rules_failed rule={broken}") for line in logged)


def test_a_half_rebuilt_module_is_reported_and_not_a_raw_error(monkeypatch):
    """The wrapper knows a function that the compiled part does not have."""
    monkeypatch.setenv("RULES_ENGINE", "shadow")
    monkeypatch.setattr(rules, "_module", lambda: types.SimpleNamespace())
    with pytest.raises(ConfigError, match="AttributeError"):
        load_settings()


def test_importing_the_settings_sets_up_no_log_handler():
    """The desktop launcher imports the settings before it has a stdout; a handler made then can never write."""
    code = "import logging, twiceshy.config; assert not logging.getLogger('twiceshy').handlers"
    subprocess.run([sys.executable, "-c", code], check=True, timeout=60)


def test_an_illegal_step_is_refused_whichever_engine_answers(monkeypatch):
    for name in ("python", "shadow", "rust"):
        monkeypatch.setenv("RULES_ENGINE", name)
        _fake(monkeypatch)
        with pytest.raises(states.IllegalTransition, match="succeeded -> ready"):
            rules.check_action_step("succeeded", "ready")


@needs_rust
@pytest.mark.parametrize("name", ["shadow", "rust"])
def test_a_refund_runs_to_the_end_with_the_built_module(flow, monkeypatch, name):
    monkeypatch.setenv("RULES_ENGINE", name)
    logged = []
    monkeypatch.setattr(rules.log, "error", logged.append)
    load_settings()                                   # the start-up check passes with the real module
    case = flow.case(order_id="ORD-1006")
    assert flow.run(case, ScriptedLLM(happy_script("ORD-1006", 3200))) == "executing"
    flow.drain()
    assert flow.status(case) == "resolved" and flow.w.refunds_made() == 1
    refund = next(a for a in flow.actions(case) if a["type"] == "refund")
    assert refund["intent_key"] == intent_key(
        shop_id=case["shop_id"], order_id="ORD-1006", action_type="refund", amount_minor=3200, currency="MYR",
        case_id=case["id"])                           # the same key as Python's: refunds stay findable
    assert logged == []


@needs_rust
def test_a_number_rust_cannot_hold_is_never_cut_short(monkeypatch):
    """Rust refuses it. The policy then raises, and the key is Python's: never the key of another amount."""
    monkeypatch.setenv("RULES_ENGINE", "rust")
    logged = []
    monkeypatch.setattr(rules.log, "error", logged.append)
    big = {**KEY, "amount_minor": 2**63}
    assert rules.intent_key(**big) == intent_key(**big)
    with pytest.raises(rules.RustRulesError, match="OverflowError"):
        _decide(2**63)
    assert len(logged) == 2 and all("OverflowError" in line for line in logged)
