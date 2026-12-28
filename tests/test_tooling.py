"""The test tooling itself: the suite passes however many times it runs in a day, verify.ps1 survives redirected
output in Windows PowerShell 5.1, and a test does not depend on the tests that ran before it."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from twiceshy.db import connect

ROOT = Path(__file__).resolve().parent.parent


def _new_session(*node_ids):
    """Run some tests in a new pytest session, as a separate run of the suite would."""
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *node_ids],
                          cwd=ROOT, env=dict(os.environ), capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=300)


def test_model_spend_left_by_earlier_test_runs_never_stops_a_new_run(db_url):
    """The scripted test model books a placeholder 1000 micro-dollars per call against the daily spend cap for
    real model calls ($5.00 by default). About a dozen runs of the suite in one day used to fill that cap, and
    from then on every scripted case went to a person until midnight UTC. A new run must not inherit that."""
    with connect(db_url) as conn:   # today's counter far past the cap, as a busy day of test runs leaves it
        conn.execute("""insert into daily_spend (day, cost_usd_micros) values (current_date, 10^12)
                        on conflict (day) do update set cost_usd_micros = daily_spend.cost_usd_micros + 10^12""")
    try:
        r = _new_session("tests/test_agents_pipeline.py::test_every_model_call_records_tokens_latency_and_cost")
        assert r.returncode == 0, r.stdout[-3000:]
    finally:
        with connect(db_url) as conn:
            conn.execute("update daily_spend set cost_usd_micros = greatest(cost_usd_micros - 10^12, 0)"
                         " where day = current_date")


def _text(path):
    """A file written by PowerShell: UTF-16 or UTF-8, with or without a byte order mark."""
    data = path.read_bytes()
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    return data.decode("utf-8-sig", errors="replace")


@pytest.mark.skipif(os.name != "nt" or not shutil.which("powershell.exe"),
                    reason="verify.ps1 is for Windows PowerShell 5.1")
def test_verify_ps1_keeps_going_when_its_output_is_redirected(tmp_path):
    """Windows PowerShell 5.1 turns each line that a native program writes to stderr into an error record when
    the output is redirected (*>, 2>&1, > file). verify.ps1 used to stop at the first one, and the scoreboard
    check prints a traceback on purpose for each injected database blip. Here an unknown option makes verify.py
    print two lines on stderr and exit with code 2 before it starts any check."""
    log, wrapper = tmp_path / "verify.log", tmp_path / "redirected.ps1"
    quote = lambda p: "'" + str(p).replace("'", "''") + "'"
    wrapper.write_text(f"& {quote(ROOT / 'verify.ps1')} --no-such-option *> {quote(log)}\n"
                       "exit $LASTEXITCODE\n", encoding="utf-8")
    r = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                        "-File", str(wrapper)], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=120)
    out = _text(log) if log.exists() else ""
    assert "unrecognized arguments: --no-such-option" in out, (out + r.stdout + r.stderr)[-2000:]
    assert r.returncode == 2, (out + r.stdout + r.stderr)[-2000:]
