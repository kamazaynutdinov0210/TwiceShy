"""The Stripe test-mode check, run against a fake Stripe on this computer. The worker processes are real:
one really dies after the fake accepted the refund. This does not show that it works against real Stripe;
only the owner's run with their own test key does (docs/STRIPE_CHECK.md, written by that run)."""
import json
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from twiceshy import stripe_check
from twiceshy.db import connect
from twiceshy.providers import stripe

KEY = "sk_test_mock"


class FakeStripeServer(ThreadingHTTPServer):
    """Payment intents and refunds, with idempotency keys, as Stripe documents them."""
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), _Handler)
        self.lock = threading.Lock()
        self.payments, self.refunds, self.by_key, self.refund_posts = {}, [], {}, 0
        self.keep_keys = True          # False: a provider that forgets idempotency keys
        self.livemode = False
        self.url = f"http://127.0.0.1:{self.server_address[1]}"


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _answer(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _refuse(self, message):
        self._answer(400, {"error": {"type": "invalid_request_error", "message": message}})

    def do_POST(self):
        s = self.server
        form = dict(urllib.parse.parse_qsl(self.rfile.read(int(self.headers["Content-Length"])).decode()))
        key = self.headers["Idempotency-Key"]
        with s.lock:
            if self.path == "/v1/refunds":
                s.refund_posts += 1
            if s.keep_keys and key in s.by_key:
                return self._answer(200, s.by_key[key])
            if self.path == "/v1/payment_intents":
                if any(k.startswith("payment_method_types") for k in form):    # removed in 2026-09-30.endive
                    return self._refuse("payment_method_types_no_longer_supported")
                r = {"id": "pi_1", "object": "payment_intent", "amount": int(form["amount"]), "livemode": s.livemode,
                     "currency": form["currency"], "status": "succeeded"}
                s.payments[r["id"]] = r
            else:
                p = s.payments.get(form.get("payment_intent"))
                if p is None:
                    return self._refuse("No such payment_intent")
                if sum(x["amount"] for x in s.refunds) + int(form["amount"]) > p["amount"]:
                    return self._refuse("Refund amount is greater than unrefunded amount")
                r = {"id": f"re_{len(s.refunds) + 1}", "object": "refund", "amount": int(form["amount"]),
                     "currency": p["currency"], "payment_intent": p["id"], "status": "succeeded",
                     "metadata": {"intent_key": form["metadata[intent_key]"], "action_id": form["metadata[action_id]"]}}
                s.refunds.insert(0, r)
            s.by_key[key] = r
        self._answer(200, r)

    def do_GET(self):
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.path).query))
        with self.server.lock:
            data = [r for r in self.server.refunds if r["payment_intent"] == q.get("payment_intent")]
        self._answer(200, {"object": "list", "data": data, "has_more": False})


@pytest.fixture
def fake(monkeypatch, db_url):
    server = FakeStripeServer()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(stripe, "STRIPE_API", server.url)
    monkeypatch.setenv("STRIPE_SECRET_KEY", KEY)
    # The worker processes talk to the fake too. The app has no setting for this on purpose: the address
    # that receives the key is pinned in the code.
    monkeypatch.setattr(stripe_check, "worker_command", lambda role, action_id: [
        sys.executable, "-c",
        "import sys\nfrom twiceshy.providers import stripe\n"
        f"stripe.STRIPE_API = {server.url!r}\n"
        "from twiceshy import stripe_check\n"
        "stripe_check.TIMEOUT, stripe_check.LEASE = 2.0, 4.5\n"      # the dead worker's lease runs out sooner
        f"sys.exit(stripe_check.main(['--worker', {role!r}, '--action', {str(action_id)!r}]))"])
    yield server
    server.shutdown()
    server.server_close()


def _sandboxes(db_url):
    with connect(db_url) as conn:
        return conn.execute("select count(*) as n from sandboxes").fetchone()["n"]


def test_the_whole_check_with_a_worker_that_really_dies(fake, db_url, tmp_path, capfd):
    before, out = _sandboxes(db_url), tmp_path / "report.md"
    assert stripe_check.main(["--yes", "--out", str(out)]) == 0
    assert len(fake.refunds) == 1
    assert fake.refund_posts == 2          # the refund, and the deliberate resend with the same key at the end
    text = out.read_text(encoding="utf-8")
    assert "exit code 137" in text and "reconciled: found" in text and "`re_1`" in text
    assert "scripted, not AI" in text and "--yes on the command line" in text
    seen = capfd.readouterr()
    assert KEY not in text + seen.out + seen.err
    assert _sandboxes(db_url) == before    # it cleans up its own sandbox


def test_a_second_refund_fails_the_check_and_leaves_no_report(fake, db_url, tmp_path, capfd):
    """The fake forgets idempotency keys, so the resend makes a second refund: the check must say so."""
    fake.keep_keys = False
    out = tmp_path / "report.md"
    assert stripe_check.main(["--yes", "--out", str(out)]) == 1
    assert len(fake.refunds) == 2 and not out.exists()
    assert "no report was written" in capfd.readouterr().err


def test_nothing_is_refunded_without_a_person(fake, tmp_path, monkeypatch, capfd):
    monkeypatch.setattr(sys, "stdin", open(tmp_path / "empty", "w+"))      # not a terminal
    assert stripe_check.main(["--out", str(tmp_path / "report.md")]) == 1
    assert fake.refund_posts == 0 and "needs a person's approval" in capfd.readouterr().err


def test_a_live_mode_payment_stops_the_check(fake, tmp_path, capfd):
    fake.livemode = True
    assert stripe_check.main(["--yes", "--out", str(tmp_path / "report.md")]) == 1
    assert fake.refund_posts == 0 and "livemode=True" in capfd.readouterr().err


@pytest.mark.parametrize("name, value, message", [
    ("STRIPE_SECRET_KEY", "", "test-mode key"),
    ("STRIPE_SECRET_KEY", "sk_live_mock", "test-mode key"),
    ("DATABASE_URL", "postgresql://u@db.example.com/x", "on this computer"),
])
def test_it_will_not_start_without_a_test_key_and_a_local_database(monkeypatch, capsys, name, value, message):
    monkeypatch.setattr("twiceshy.config.load_dotenv", lambda: None)
    monkeypatch.setenv("STRIPE_SECRET_KEY", KEY)
    monkeypatch.setenv(name, value)
    assert stripe_check.main(["--yes"]) == 2
    assert message in capsys.readouterr().err
