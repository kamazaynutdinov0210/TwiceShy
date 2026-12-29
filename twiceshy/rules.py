"""Which version of the rule core answers: Python or its Rust port (RULES_ENGINE).

  python  (default) twiceshy/rulecore.py. The Rust module is not loaded and need not be built.
  shadow  Python answers. Rust is asked the same question, and a different answer is logged (rules_mismatch).
  rust    Rust answers. If it fails on a call, that is always logged (rules_failed), and then:
            policy              raises. No money has moved yet, and the pipeline gives the case to a person.
            state steps, key    Python answers. The provider may already have been called, so stopping here would
                                leave a refund that was made unrecorded. Both versions give the same answers, and
                                the database trigger actions_guard still refuses an illegal action step.

The Rust module runs inside this process: no port, no second service, no extra timeout. It is pure code, so it
cannot reach the database or a provider. Build it with `rust-anything build rust/rulecore-rs` (see
docs/RUST_MIGRATION.md). Rolling back is RULES_ENGINE=python and a restart."""
import importlib
import logging
import os
import sys
from itertools import product
from pathlib import Path

from . import intent, logs, rulecore, states

ENGINES = ("python", "shadow", "rust")
MODULE = "rulecore_rs"
_BUILT = Path(__file__).resolve().parent.parent / "rust" / "rulecore-rs" / "python"
# Not logs.setup: config imports this module, and the desktop launcher imports config before it has a stdout.
log = logging.getLogger("twiceshy.rules")


class RustRulesError(RuntimeError):
    """The Rust module is missing, or it failed on a call."""


def engine() -> str:
    name = (os.environ.get("RULES_ENGINE") or "python").strip().lower()
    if name not in ENGINES:
        raise ValueError(f"RULES_ENGINE must be one of {', '.join(ENGINES)} (got {name!r})")
    return name


def policy_decision(*args) -> dict:
    return _ask("policy_decision", *args)


def intent_key(**fields) -> str:
    """intent.intent_key, hashed by the chosen engine."""
    return _ask("intent_digest", *intent.fields(**fields))


def check_action_step(from_state: str, to_state: str) -> None:
    """states.check, answered by the chosen engine."""
    if not _ask("action_step_allowed", from_state, to_state):
        raise states.IllegalTransition(f"{from_state} -> {to_state}")


def case_step_allowed(from_status: str, to_status: str, *, by_person: bool) -> bool:
    return _ask("case_step_allowed", from_status, to_status, by_person)


def self_check() -> None:
    """Run at startup unless the engine is python: ask both versions about every state and status pair, the
    policy's limits and a few keys. Raises RustRulesError if the module is missing or gives another answer, for
    example because it was built before a rule changed. These are samples: tests/test_rules.py checks every
    recorded case, so run it after each build."""
    if engine() == "python":
        return
    for name, args in _samples():
        ours, theirs = getattr(rulecore, name)(*args), _rust(name, *args)
        if not _same(ours, theirs):
            raise RustRulesError(f"the Rust rules do not agree with the Python rules on {name}{args}: rebuild the "
                                 "module, or set RULES_ENGINE=python")


def _ask(name: str, *args):
    mode = engine()
    if mode == "rust":
        try:
            return _rust(name, *args)
        except RustRulesError as e:
            log.error(logs.kv("rules_failed", rule=name, error=e))
            if name == "policy_decision":
                raise
    answer = getattr(rulecore, name)(*args)
    if mode == "shadow":
        try:
            other = _rust(name, *args)
        except RustRulesError as e:
            log.error(logs.kv("rules_mismatch", rule=name, python=answer, rust_error=e))
        else:
            if not _same(answer, other):
                log.error(logs.kv("rules_mismatch", rule=name, python=answer, rust=other))
    return answer


def _same(a, b) -> bool:
    return type(a) is type(b) and a == b     # 1 == True in Python, but they are different answers


def _rust(name: str, *args):
    module = _module()
    try:
        return getattr(module, name)(*args)
    except BaseException as e:
        # A Rust panic arrives as a BaseException, which would end the worker process. It must not.
        if isinstance(e, (KeyboardInterrupt, SystemExit, GeneratorExit)):
            raise
        raise RustRulesError(f"the Rust version of {name} failed: {type(e).__name__}: {e}") from e


def _module():
    module = sys.modules.get(MODULE)
    if module is None:
        if _BUILT.is_dir() and str(_BUILT) not in sys.path:
            sys.path.insert(0, str(_BUILT))     # first, so that an installed copy cannot hide the one built here
        try:
            module = importlib.import_module(MODULE)
        except Exception as e:      # not only ImportError: a half-rebuilt module fails with AttributeError
            raise RustRulesError(f"the Rust rules module is not built or cannot be loaded ({e}): build it, or set "
                                 "RULES_ENGINE=python") from e
    return module


def _samples():
    for pair in product((*states.TRANSITIONS, "no_such_state"), repeat=2):
        yield "action_step_allowed", pair
    for pair in product((*states.CASE_TRANSITIONS, "no_such_status"), repeat=2):
        yield "case_step_allowed", (*pair, False)
        yield "case_step_allowed", (*pair, True)
    for paid, used, amount, today, cap in product((0, 12900), (0, 10400, 20000), (0, 2500, 4999, 5000, 12901),
                                                  (0, 17500, 17501), (None, 20000)):
        yield "policy_decision", ("MYR", paid, used, amount, "MYR", 5000, True, False, today, cap, [])
    for approved, suspicious, problems in product((True, False), (True, False), ([], ["a", "b"])):
        yield "policy_decision", ("MYR", 12900, 0, 2500, "MYR", 5000, approved, suspicious, 0, 20000, problems)
    yield "policy_decision", ("MYR", 12900, 0, 2500, "USD", 5000, True, False, 0, 20000, [])
    for amount, currency in ((2500, "MYR"), (None, None)):
        yield "intent_digest", ("shop", "ORD-1001", "refund", amount, currency, "case \"1\"\n\u00e9\U0001f600")
