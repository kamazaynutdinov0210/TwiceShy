"""Fault report: docs/FAULT_REPORT.md is generated from a stored scoreboard run, never typed in.

The checks here read the report the way a person would (one section per fault, a table of numbers per
section) and compare every number with sums taken straight from scoreboard_results."""
import re
from datetime import timezone

import pytest
from psycopg.types.json import Jsonb

from twiceshy import fault_report, scoreboard
from twiceshy.db import connect

AGENT_ROWS = {"Ordinary retry loop": "naive", "TwiceShy": "twiceshy"}
COLUMNS = ("cases", "duplicate_refunds", "duplicate_messages", "lost_cases", "sent_to_human")


# ------------------------------------------------------------------------------ reading the report

def sections(report: str) -> dict[str, str]:
    """Fault sections keyed by fault name, in report order. A section starts at '### <n>. `<name>`'
    and ends at the next fault section or the next '## ' heading."""
    parts = re.split(r"^### \d+\. `([^`]+)`.*$", report, flags=re.M)
    out = {}
    for name, body in zip(parts[1::2], parts[2::2]):
        out[name] = re.split(r"^## ", body, maxsplit=1, flags=re.M)[0]
    return out


def table_numbers(text: str) -> dict[str, dict[str, int]]:
    """The 'Ordinary retry loop' and 'TwiceShy' rows of the numbers table in a piece of the report."""
    out = {}
    for line in text.splitlines():
        cells = [c.strip().strip("*") for c in line.strip().strip("|").split("|")]
        if cells[0] in AGENT_ROWS and len(cells) == 1 + len(COLUMNS):
            out[AGENT_ROWS[cells[0]]] = dict(zip(COLUMNS, map(int, cells[1:])))
    return out


def stored_numbers(db, run_id) -> dict[str, dict[str, dict[str, int]]]:
    """Per fault and agent, summed straight from scoreboard_results (the definitions of summarize)."""
    with connect(db) as conn:
        rows = conn.execute(
            """select scenario, agent, count(*)::int cases,
                      sum(greatest(refunds_made - refunds_expected, 0))::int duplicate_refunds,
                      sum(greatest(messages_made - messages_expected, 0))::int duplicate_messages,
                      sum(lost::int)::int lost_cases, sum(sent_to_human::int)::int sent_to_human
               from scoreboard_results where run_id = %s group by scenario, agent""", (run_id,)).fetchall()
    out: dict = {}
    for r in rows:
        out.setdefault(r["scenario"], {})[r["agent"]] = {k: r[k] for k in COLUMNS}
    return out


def _delete_run(db, run_id) -> None:
    with connect(db) as conn:
        conn.execute("delete from scoreboard_runs where id = %s", (run_id,))   # results cascade


# ------------------------------------------------------------------------------ a stored run (test rows)

LOST_REPLY_TRAIL = [
    {"kind": "state", "actor": "executor:w1", "type": "refund", "from": "ready", "to": "executing",
     "detail": {"attempt": 1}},
    {"kind": "state", "actor": "executor:w1", "type": "refund", "from": "executing", "to": "unknown",
     "detail": {"result": "unknown", "error": "injected: reply lost after the provider succeeded"}},
    {"kind": "state", "actor": "reconciler", "type": "refund", "from": "unknown", "to": "succeeded",
     "detail": {"reconciled": "found"}},
]


def _row(run_id, agent, case_no, fault, *, made, expected=(1, 1), lost=False, human=False, trail=None):
    detail = {"order": "ORD-1001", "amount": 2000, "suspicious": False, "fault": fault.title, "status": "test"}
    if trail is not None:
        detail["trail"] = trail
    return (run_id, agent, case_no, fault.name, expected[0], made[0], expected[1], made[1], lost, human,
            Jsonb(detail))


@pytest.fixture
def stored_run(db_url):
    """A run written straight into the tables with hand-made test rows. Two catalogue faults are in
    it, the others are not, and one scenario is no longer in the catalogue."""
    by_name = {f.name: f for f in scoreboard.FAULTS}
    lose, rate = by_name["lose_reply"], by_name["rate_limit"]
    retired = scoreboard.Fault("retired_fault", "A fault that was taken out of the catalogue")
    with connect(db_url) as conn:
        run_id = conn.execute(
            """insert into scoreboard_runs (seed, case_count, agent_outputs, status, finished_at, git_commit)
               values (11, 4, 'scripted', 'done', now(), 'abc1234-dirty') returning id""").fetchone()["id"]
        rows = [
            _row(run_id, "naive", 1, lose, made=(2, 1)),
            _row(run_id, "twiceshy", 1, lose, made=(1, 1), trail=LOST_REPLY_TRAIL),
            _row(run_id, "naive", 2, lose, made=(1, 0), lost=True),
            _row(run_id, "twiceshy", 2, lose, made=(1, 0), human=True, trail=[]),
            _row(run_id, "naive", 3, rate, made=(1, 1)),
            _row(run_id, "twiceshy", 3, rate, made=(1, 1)),
            _row(run_id, "naive", 4, retired, made=(0, 2), expected=(0, 1)),
            _row(run_id, "twiceshy", 4, retired, made=(0, 1), expected=(0, 1)),
        ]
        for r in rows:
            conn.execute("""insert into scoreboard_results (run_id, agent, case_no, scenario, refunds_expected,
                                refunds_made, messages_expected, messages_made, lost, sent_to_human, detail)
                            values (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""", r)
    yield str(run_id)
    _delete_run(db_url, run_id)


# ------------------------------------------------------------------------------ tests

def test_report_has_one_section_per_fault_with_the_stored_numbers(db_url, stored_run):
    report = fault_report.build_report(db_url, stored_run)
    got = sections(report)
    names = [f.name for f in scoreboard.FAULTS]
    assert list(got) == names + ["retired_fault"]       # catalogue order, then scenarios no longer in it
    stored = stored_numbers(db_url, stored_run)
    for name, body in got.items():
        if name in stored:
            assert table_numbers(body) == stored[name], name
        else:                                            # in the catalogue, not in this run: no numbers
            assert table_numbers(body) == {} and fault_report.NOT_RUN in body, name
    assert fault_report.NO_LONGER_IN_CATALOGUE in got["retired_fault"]


def test_report_header_and_totals_come_from_the_stored_run(db_url, stored_run):
    report = fault_report.build_report(db_url, stored_run)
    head = report.split("\n### ", 1)[0]
    with connect(db_url) as conn:
        run = conn.execute("select * from scoreboard_runs where id = %s", (stored_run,)).fetchone()
    assert f"| Seed | {run['seed']} |" in head
    assert f"| Cases | {run['case_count']} |" in head
    assert "| Git commit | `abc1234-dirty` |" in head
    assert run["started_at"].astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC") in head
    assert stored_run in head
    assert table_numbers(head) == {agent: {k: v for k, v in totals.items()}
                                   for agent, totals in scoreboard.summarize(db_url, stored_run).items()}


def test_mechanism_is_read_from_the_example_case_events(db_url, stored_run):
    got = sections(fault_report.build_report(db_url, stored_run))
    lose = got["lose_reply"]
    assert fault_report.MECHANISMS["reconciled_found"] in lose
    assert "injected: reply lost after the provider succeeded" in lose      # the event, quoted
    assert "case 1" in lose                                                  # the example case is named
    assert fault_report.NO_EVENTS in got["rate_limit"]                       # old row: nothing is made up


def test_a_new_catalogue_fault_gets_its_own_section(db_url, stored_run, monkeypatch):
    """Phase 6 adds faults to scoreboard.FAULTS: each must appear without touching the report code."""
    new = scoreboard.Fault("slow_lookup", "Every lookup waits a second first", provider={"delay": 1.0})
    monkeypatch.setattr(scoreboard, "FAULTS", scoreboard.FAULTS + [new])
    got = sections(fault_report.build_report(db_url, stored_run))
    assert "slow_lookup" in got and fault_report.NOT_RUN in got["slow_lookup"]


def test_command_rebuilds_the_report_from_a_stored_run(db_url, stored_run, tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", db_url)
    out = tmp_path / "FAULT_REPORT.md"
    assert fault_report.main(["--run-id", stored_run, "--out", str(out)]) == 0
    assert out.read_text(encoding="utf-8") == fault_report.build_report(db_url, stored_run)


def test_generated_report_matches_a_real_run(db_url, tmp_path, monkeypatch):
    """A real scoreboard run: one refund decision through every fault in the catalogue, then the report.
    Every section's numbers must equal the stored results, and each mechanism must be the one the
    example case's recorded events show."""
    monkeypatch.setattr(scoreboard, "DECISIONS", [scoreboard.Decision("ORD-1001", 2000)])
    out = tmp_path / "FAULT_REPORT.md"
    run_id = fault_report.generate(db_url, seed=3, out=out, git_commit="test-commit")
    try:
        report = out.read_text(encoding="utf-8")
        got = sections(report)
        assert list(got) == [f.name for f in scoreboard.FAULTS]
        stored = stored_numbers(db_url, run_id)
        for name, body in got.items():
            assert table_numbers(body) == stored[name], name
            assert stored[name]["twiceshy"]["cases"] == 1          # every fault ran exactly once
        expect = {"none": "clean", "lose_reply": "reconciled_found", "timeout_before_send": "reconciled_absent",
                  "rate_limit": "rate_limited", "crash_after_provider": "lease_expired",
                  "duplicate_delivery": "duplicate_job", "message_reply_lost": "reconciled_found",
                  "model_rubbish": "invalid_output", "lookup_down": "cannot_tell",
                  "crash_before_provider": "crash_before_call", "slow_worker": "stale",
                  "db_blip_before_save": "job_error", "reviewer_objects": "reviewer_objected",
                  "late_reply": "late_arrival"}
        for name, key in expect.items():
            assert fault_report.MECHANISMS[key] in got[name], name
        with connect(db_url) as conn:
            rows = conn.execute("select detail from scoreboard_results where run_id = %s and agent = 'twiceshy'",
                                (run_id,)).fetchall()
            run = conn.execute("select * from scoreboard_runs where id = %s", (run_id,)).fetchone()
        assert all(r["detail"]["trail"] for r in rows)              # events kept before the sandbox purge
        assert run["git_commit"] == "test-commit" and run["case_count"] == len(scoreboard.FAULTS)
    finally:
        _delete_run(db_url, run_id)


def test_scoreboard_cases_neither_add_to_nor_stop_at_the_daily_model_spend_cap(db_url):
    """Scoreboard decisions are scripted: no model is called and nothing is spent. A scoreboard case must not
    add to the daily spend cap for real model calls, nor go to a person because other cases used that cap up."""
    def spent():
        with connect(db_url) as conn:
            return conn.execute("select coalesce((select cost_usd_micros from daily_spend"
                                " where day = current_date), 0) as c").fetchone()["c"]
    with connect(db_url) as conn:
        conn.execute("""insert into daily_spend (day, cost_usd_micros) values (current_date, 10^12)
                        on conflict (day) do update set cost_usd_micros = daily_spend.cost_usd_micros + 10^12""")
    try:
        before = spent()
        got = scoreboard.run_twiceshy(db_url, scoreboard.Decision("ORD-1006", 3200), scoreboard.FAULTS[0])
        assert (got["refunds"], got["messages"], got["human"], got["status"]) == (1, 1, False, "resolved")
        assert spent() == before
    finally:
        with connect(db_url) as conn:
            conn.execute("update daily_spend set cost_usd_micros = greatest(cost_usd_micros - 10^12, 0)"
                         " where day = current_date")
