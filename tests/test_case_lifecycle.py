"""Case lifecycle. The pipeline never takes a case back from a person, never runs past its time
limit, and an unexpected error hands the case to a person at once instead of leaving it stuck."""
import psycopg
import pytest

from helpers import happy_script
from twiceshy import pipeline, states
from twiceshy.db import connect
from twiceshy.llm import ScriptedLLM
from twiceshy.pipeline import PipelineSettings


class SweepDuringReview:
    """A model that is so slow the sweeper hands the case to a person while the reviewer thinks."""

    def __init__(self, inner, db_url, sandbox_id):
        self.inner, self.db_url, self.sandbox_id, self.swept = inner, db_url, sandbox_id, None

    def call(self, *, agent, **kw):
        if agent == "reviewer":
            with connect(self.db_url) as conn:
                self.swept = pipeline.sweep_stuck_cases(conn, older_than_seconds=0, sandbox_id=self.sandbox_id)
        return self.inner.call(agent=agent, **kw)


def test_unexpected_error_mid_pipeline_goes_to_a_human_at_once(flow, world):
    case = flow.case()
    llm = ScriptedLLM({"intake": [("not a valid step",)]})  # raises ValueError, not LLMError
    assert flow.run(case, llm) == "needs_human"
    reason = flow.events(case, kind="case")[-1]["detail"]["reason"]
    assert "internal error" in reason and "ValueError" in reason
    assert flow.actions(case) == []


def test_database_blip_mid_pipeline_goes_to_a_human_at_once(flow, world, monkeypatch):
    def blip(*a, **kw):
        raise psycopg.OperationalError("server closed the connection unexpectedly")
    monkeypatch.setattr(pipeline, "_order_facts", blip)
    case = flow.case()
    assert flow.run(case, ScriptedLLM(happy_script("ORD-1006", 3200))) == "needs_human"
    assert "OperationalError" in flow.events(case, kind="case")[-1]["detail"]["reason"]


def test_sweeper_handoff_is_final_even_if_the_agents_finish_later(flow, world):
    case = flow.case()
    llm = SweepDuringReview(ScriptedLLM(happy_script("ORD-1006", 3200)), world.db_url, world.sandbox_id)
    assert flow.run(case, llm) == "needs_human"
    assert llm.swept == 1                    # the sweeper took the case while the reviewer was busy
    flow.drain()
    assert flow.actions(case) == []          # the late proposal created no refund
    assert world.refunds_made() == 0
    assert flow.status(case) == "needs_human"
    reasons = [e["detail"].get("reason", "") for e in flow.events(case, kind="case")]
    assert any("not applied" in r for r in reasons)


def test_case_time_limit(flow, world):
    case = flow.case()
    llm = ScriptedLLM(happy_script("ORD-1006", 3200))
    assert flow.run(case, llm, PipelineSettings(case_max_seconds=0)) == "needs_human"
    assert llm.calls == []
    assert "time limit" in flow.events(case, kind="case")[-1]["detail"]["reason"]


def test_case_states_only_move_forward(flow, world):
    case = flow.case()
    with connect(world.db_url) as conn, conn.transaction():
        assert pipeline._set_status(conn, case, "needs_human", "test")
        assert not pipeline._set_status(conn, case, "executing", "test")
        assert not pipeline._set_status(conn, case, "resolved", "test")
    assert flow.status(case) == "needs_human"


def test_case_transition_table_names_only_real_statuses(db_url):
    with connect(db_url) as conn:
        check = conn.execute("""select pg_get_constraintdef(oid) as d from pg_constraint
                                where conrelid = 'cases'::regclass and conname like '%status%'""").fetchone()["d"]
    for status, targets in states.CASE_TRANSITIONS.items():
        for s in {status, *targets}:
            assert f"'{s}'" in check, s


def test_approval_is_refused_once_the_case_is_with_a_person(flow, world):
    case = flow.case("Lost parcel ORD-1004")
    assert flow.run(case, ScriptedLLM(happy_script("ORD-1004", 8900))) == "awaiting_approval"
    pipeline._to_human(world.db_url, case, "an operator took the case over")
    refund = flow.actions(case)[0]
    assert pipeline.approve_action(world.db_url, refund["id"], by="human:judge") is False
    flow.drain()
    assert world.refunds_made() == 0
    assert flow.actions(case)[0]["state"] == "awaiting_approval"


@pytest.mark.parametrize("decide", ["approve", "reject"])
def test_double_click_on_approve_or_reject_is_harmless(flow, world, decide):
    case = flow.case("Lost parcel ORD-1004")
    flow.run(case, ScriptedLLM(happy_script("ORD-1004", 8900)))
    refund = flow.actions(case)[0]
    if decide == "approve":
        first = pipeline.approve_action(world.db_url, refund["id"], by="human:judge")
        second = pipeline.approve_action(world.db_url, refund["id"], by="human:judge")
    else:
        first = pipeline.reject_action(world.db_url, refund["id"], by="human:judge", reason="no")
        second = pipeline.reject_action(world.db_url, refund["id"], by="human:judge", reason="no")
    assert (first, second) == (True, False)
    flow.drain()
    assert world.refunds_made() == (1 if decide == "approve" else 0)
