"""The overview's reconciliation, queue, recent-activity and system panels, and the event log page.
All are read-only views of the visitor's own sandbox: another visitor's rows never show, not even in a count."""
import re

import pytest

from twiceshy.db import connect
from test_dashboard import _figures, _num, _visitor, _visitor_a_with_a_finished_case, _visitor_b_with_other_data


@pytest.fixture
def web(db_url):
    from twiceshy.web import app as webapp
    with connect(db_url) as conn:
        conn.execute("delete from rate_limits")
    return webapp


def _jobs(web, sid) -> dict:
    with connect(web.DB) as conn:
        return {r["status"]: r["n"] for r in conn.execute(
            "select status, count(*)::int n from jobs where sandbox_id = %s group by 1", (sid,))}


def test_overview_counts_the_visitors_own_reconciliations_and_jobs(web):
    a, _, a_sid = _visitor_a_with_a_finished_case(web)      # 'lose the reply' armed: reconciliation finds the refund
    b, _, b_sid = _visitor_b_with_other_data(web)
    ka, kb = _figures(a.get("/dashboard").text), _figures(b.get("/dashboard").text)
    assert _num(ka["recon-found"]) == 1
    assert _num(ka["recon-confirmed_absent"]) == 0 and _num(ka["recon-cannot_tell"]) == 0
    assert _num(kb["recon-found"]) == 0 and _num(kb["recon-cannot_tell"]) == 0
    assert {k[len("queue-"):]: _num(v) for k, v in ka.items() if k.startswith("queue-")} == _jobs(web, a_sid)
    assert {k[len("queue-"):]: _num(v) for k, v in kb.items() if k.startswith("queue-")} == _jobs(web, b_sid) == {"done": 1}


def test_overview_recent_activity_and_system_panel(web):
    a, a_case, _ = _visitor_a_with_a_finished_case(web)
    _, b_case, _ = _visitor_b_with_other_data(web)
    page = a.get("/dashboard").text
    assert f"/cases/{a_case}" in page and b_case not in page and "only in sandbox B" not in page
    k = _figures(page)
    assert k["system-db"] == "ok" and _num(k["system-workers"]) >= 0
    assert _num(k["system-migrations"]) == len(web._status()["migrations"])


def test_a_new_visitor_sees_empty_overview_panels(web):
    _visitor_a_with_a_finished_case(web)
    c, _ = _visitor(web)
    k = _figures(c.get("/dashboard").text)
    assert _num(k["recon-found"]) == 0 and not any(name.startswith("queue-") for name in k)


def test_nav_links_to_the_event_log(web):
    c, _ = _visitor(web)
    assert 'href="/events"' in c.get("/").text


def test_event_log_lists_the_visitors_own_events_newest_first(web):
    a, a_case, a_sid = _visitor_a_with_a_finished_case(web)
    r = a.get("/events")
    assert r.status_code == 200
    with connect(web.DB) as conn:
        ids = [row["id"] for row in conn.execute(
            "select id from events where sandbox_id = %s order by id desc limit 200", (a_sid,))]
    assert [int(x) for x in re.findall(r'data-event="(\d+)"', r.text)] == ids and len(ids) > 10
    assert f"/cases/{a_case}" in r.text and "append-only" in r.text


def test_event_log_never_shows_another_visitors_events(web):
    a, a_case, _ = _visitor_a_with_a_finished_case(web)
    b, b_case, _ = _visitor_b_with_other_data(web)
    page_a, page_b = a.get("/events").text, b.get("/events").text
    for secret in (b_case, "b-model", "424242", "only in sandbox B"):
        assert secret not in page_a, secret
    for secret in (a_case, "lose_reply"):
        assert secret not in page_b, secret


def test_a_new_visitor_sees_an_empty_event_log(web):
    _visitor_a_with_a_finished_case(web)
    c, _ = _visitor(web)
    r = c.get("/events")
    assert r.status_code == 200 and not re.findall(r'data-event="(\d+)"', r.text) and "No events yet" in r.text
