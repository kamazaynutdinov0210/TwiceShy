"""The desktop app's Connections page and its settings store.

The page exists only when the desktop launcher started the service (TWICESHY_DESKTOP=1), and only for the
app window that launcher opened: a loopback connection whose Host header names this computer and that holds
the launch token in a cookie. Keys are stored encrypted with Windows DPAPI and never sent back to the browser.
Connection checks make one read-only request; here every request goes to a mock transport, so no test calls
a real provider. All key values are fake."""
import contextlib
import io
import json
import logging
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from twiceshy.db import connect
from twiceshy.desktop import access, checks, database, launcher, store

windows = pytest.mark.skipif(sys.platform != "win32", reason="saved keys use Windows DPAPI")
FAKE_CLAUDE = "sk-ant-fake-test-key-wxyz"
FAKE_OPENROUTER = "sk-or-fake-key-for-tests-1111abcd"
FAKE_STRIPE = "sk_test_fake_key_for_tests_2222"
TOKEN = "launch-token-for-tests-" + "x" * 20


@pytest.fixture
def web(db_url):
    from twiceshy.web import app as webapp
    with connect(db_url) as conn:
        conn.execute("delete from rate_limits")
    return webapp


@pytest.fixture
def desk(web, monkeypatch, tmp_path):
    monkeypatch.setattr(web, "DESKTOP", True)
    monkeypatch.setattr(web, "DESKTOP_TOKEN", TOKEN)
    monkeypatch.setenv("TWICESHY_HOME", str(tmp_path))
    return web


def _client(web, host="127.0.0.1:8000", client_ip="127.0.0.1", token=TOKEN):
    """A browser on this computer. With a token it is the app window, which holds the launch-token cookie."""
    return TestClient(web.app, base_url=f"http://{host}", client=(client_ip, 50000), follow_redirects=False,
                      cookies=None if token is None else {access.COOKIE: token})


@contextlib.contextmanager
def _captured(name):
    """Everything the logger `name` and its children write while the block runs."""
    buf, logger = io.StringIO(), logging.getLogger(name)
    handler, level = logging.StreamHandler(buf), logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        yield buf
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)


def _open(web, **kw):
    c = _client(web, **kw)
    r = c.get("/connections")
    assert r.status_code == 200, r.text[:300]
    return c, r.text.split('name="csrf" value="')[1].split('"')[0]


# ------------------------------------------------------------------------------------ who can reach it

def test_connections_does_not_exist_on_the_public_site(web):
    c = _client(web)
    assert c.get("/connections").status_code == 404
    page = c.get("/").text
    assert 'href="/connections"' not in page
    csrf = page.split('name="csrf" value="')[1].split('"')[0]
    for path in ("/connections/save", "/connections/test", "/connections/quit"):
        assert c.post(path, data={"csrf": csrf, "provider": "replay"}).status_code == 404


def test_connections_needs_a_local_client_and_a_local_host_name(desk):
    assert _client(desk, client_ip="203.0.113.9").get("/connections").status_code == 404
    # a page on another site whose DNS name now points at 127.0.0.1 (DNS rebinding) sends its own Host
    assert _client(desk, host="evil.example:8000").get("/connections").status_code == 404
    for host in ("127.0.0.1:8000", "localhost:8000", "[::1]:8000"):
        assert _client(desk, host=host).get("/connections").status_code == 200, host
    assert 'href="/connections"' in _client(desk).get("/").text


def test_the_page_is_not_cached_and_shows_no_key(desk):
    r = _client(desk).get("/connections")
    assert r.headers["cache-control"] == "no-store"
    assert "sk-ant-" in r.text and FAKE_CLAUDE not in r.text     # placeholder text only


def test_save_and_check_need_the_form_token(desk):
    c, _ = _open(desk)
    assert c.post("/connections/save", data={"provider": "replay"}).status_code == 403
    assert c.post("/connections/test", data={"section": "model"}).status_code == 403
    assert not (store.home() / "restart.request").exists()


# ------------------------------------------------------------------------------------ the launch token

ROUTES = [("GET", "/connections"), ("POST", "/connections/test"), ("POST", "/connections/save"),
          ("POST", "/connections/quit"), ("GET", "/connections/boot")]


def _statuses(c):
    """Every Connections route; each POST carries a valid form token, so only the launch token decides."""
    csrf = c.get("/").text.split('name="csrf" value="')[1].split('"')[0]
    form = {"csrf": csrf, "section": "model", "provider": "replay", "payments": "sim", "db_mode": "bundled"}
    return {path: (c.get(path) if method == "GET" else c.post(path, data=form)).status_code for method, path in ROUTES}


def test_a_proxy_on_this_computer_without_the_launch_token_gets_404(desk):
    # What nginx or Apache on the same machine sends by default: a loopback peer, and Host 127.0.0.1.
    c = _client(desk, token=None)
    assert set(_statuses(c).values()) == {404}
    assert 'href="/connections"' not in c.get("/").text
    for name in ("settings.pending.json", "restart.request", "quit.request"):
        assert not (store.home() / name).exists(), name


def test_a_wrong_launch_token_gets_404(desk):
    for wrong in ("", "x", TOKEN[:-1], TOKEN + "x", TOKEN.upper()):
        c = _client(desk, token=wrong)
        assert set(_statuses(c).values()) == {404}, wrong
        assert 'href="/connections"' not in c.get("/").text


def test_the_launch_token_opens_every_route(desk):
    c = _client(desk)
    assert _statuses(c) == {"/connections": 200, "/connections/test": 200, "/connections/save": 200,
                            "/connections/quit": 200, "/connections/boot": 200}
    assert 'href="/connections"' in c.get("/").text


def test_desktop_mode_without_a_launch_token_stays_closed(desk, monkeypatch):
    monkeypatch.setattr(desk, "DESKTOP_TOKEN", "")
    for token in (None, "", TOKEN):
        c = _client(desk, token=token)
        assert set(_statuses(c).values()) == {404}, token
        assert 'href="/connections"' not in c.get("/").text
    assert _client(desk, token=None).get(f"/desktop/open?code={access.open_code('')}").status_code == 404


def _set_cookie(r, name):
    return next(v for v in r.headers.get_list("set-cookie") if v.startswith(name + "="))


def test_the_window_gets_the_token_once_through_a_one_time_code(desk):
    window = _client(desk, token=None)
    code = access.open_code(TOKEN)
    assert TOKEN not in code
    r = window.get(f"/desktop/open?code={code}&to=connections")
    assert r.status_code == 303 and r.headers["location"] == "/connections"
    assert r.headers["cache-control"] == "no-store"
    cookie = _set_cookie(r, access.COOKIE)
    assert cookie.startswith(f"{access.COOKIE}={TOKEN};")
    low = cookie.lower()
    assert "httponly" in low and "samesite=strict" in low and "path=/" in low
    assert "max-age" not in low and "expires" not in low        # gone when the window's browser closes
    assert window.get("/connections").status_code == 200
    assert 'href="/connections"' in window.get("/").text
    # The code works once: another browser that copies the address gets nothing.
    assert _client(desk, token=None).get(f"/desktop/open?code={code}").status_code == 404
    # The window itself may come back to it (Back), and is let through on its cookie.
    assert window.get(f"/desktop/open?code={code}").status_code == 303


def test_an_expired_or_foreign_code_gets_404(desk):
    c = _client(desk, token=None)
    for code in (access.open_code(TOKEN, now=time.time() - 3600),     # expired an hour ago
                 access.open_code("another launch's token"),
                 "9999999999.nonce." + "0" * 64, "nonsense", ""):
        assert c.get("/desktop/open", params={"code": code}).status_code == 404, code
    assert c.get("/desktop/open").status_code == 404
    assert 'href="/connections"' not in c.get("/").text
    # A good code is not enough from another computer, or under another host name (DNS rebinding).
    for other in (_client(desk, token=None, client_ip="203.0.113.9"), _client(desk, token=None, host="evil.example:8000")):
        assert other.get("/desktop/open", params={"code": access.open_code(TOKEN)}).status_code == 404


def test_the_entry_only_leads_into_the_app(desk):
    for to, where in (("", "/"), ("connections", "/connections"), ("done", "/connections?done=1"),
                      ("https://evil.example/", "/"), ("//evil.example", "/")):
        r = _client(desk, token=None).get("/desktop/open", params={"code": access.open_code(TOKEN), "to": to})
        assert r.status_code == 303 and r.headers["location"] == where, to


def test_the_launch_token_never_reaches_the_logs_or_the_pages(desk):
    with _captured("twiceshy") as logged:
        window = _client(desk, token=None)
        code = access.open_code(TOKEN)
        assert window.get(f"/desktop/open?code={code}").status_code == 303
        pages = [window.get("/").text, window.get("/connections").text]
        csrf = pages[1].split('name="csrf" value="')[1].split('"')[0]
        pages.append(window.post("/connections/test", data={"csrf": csrf, "section": "model", "provider": "replay"}).text)
        pages.append(window.post("/connections/save", data={"csrf": csrf, "provider": "replay", "payments": "sim",
                                                             "db_mode": "bundled"}).text)
    text = logged.getvalue()
    assert "desktop_window_opened" in text and "desktop_settings_saved" in text     # the logs did run
    assert TOKEN not in text and code not in text
    assert all(TOKEN not in p for p in pages)
    assert TOKEN not in (store.home() / "settings.pending.json").read_text(encoding="utf-8")


# ------------------------------------------------------------------------------------ saving

@windows
def test_save_encrypts_keys_and_asks_the_launcher_to_restart(desk):
    c, csrf = _open(desk)
    r = c.post("/connections/save", data={"csrf": csrf, "provider": "claude", "key_claude": FAKE_CLAUDE,
                                          "model_claude": "claude-sonnet-5-6", "payments": "sim", "db_mode": "bundled"})
    assert r.status_code == 200 and "Restarting with your settings" in r.text
    assert FAKE_CLAUDE not in r.text
    pending = store.home() / "settings.pending.json"
    raw = pending.read_text(encoding="utf-8")
    assert FAKE_CLAUDE not in raw and "fake-test" not in raw           # encrypted, not just hidden
    d = store.load(pending)
    assert d.model_provider == "claude" and d.secret("claude") == FAKE_CLAUDE
    assert d.model_for("claude") == "claude-sonnet-5-6" and d.hints["claude"] == "wxyz"
    assert (store.home() / "restart.request").read_text(encoding="utf-8") == desk.BOOT
    assert not (store.home() / "settings.json").exists()               # the launcher promotes it once it starts


@windows
def test_a_saved_key_shows_only_its_last_four_characters(desk):
    d = store.Desktop(model_provider="openrouter")
    d.set_secret("openrouter", FAKE_OPENROUTER)
    store.save(d)
    page = _client(desk).get("/connections").text
    assert "abcd" in page and FAKE_OPENROUTER not in page and "fake-key" not in page


@windows
def test_an_empty_key_field_keeps_the_saved_key(desk):
    d = store.Desktop()
    d.set_secret("claude", FAKE_CLAUDE)
    store.save(d)
    c, csrf = _open(desk)
    r = c.post("/connections/save", data={"csrf": csrf, "provider": "claude", "payments": "sim", "db_mode": "bundled"})
    assert r.status_code == 200
    assert store.load(store.home() / "settings.pending.json").secret("claude") == FAKE_CLAUDE


@pytest.mark.parametrize("form, message", [
    ({"provider": "claude", "key_claude": FAKE_OPENROUTER}, "starts with sk-ant-"),
    ({"provider": "openrouter", "key_openrouter": FAKE_CLAUDE}, "starts with sk-or-"),
    ({"provider": "claude"}, "Claude needs an API key"),
    ({"provider": "replay", "payments": "stripe", "key_stripe": "sk_live_fake_key_for_tests"}, "test-mode keys"),
    ({"provider": "replay", "db_mode": "url", "db_url": "mysql://nope"}, "postgresql://"),
    ({"provider": "nonsense"}, "listed model providers"),
    ({"provider": "ollama", "model_ollama": "bad name; rm -rf"}, "model name"),
])
def test_save_refuses_wrong_settings_and_changes_nothing(desk, form, message):
    c, csrf = _open(desk)
    r = c.post("/connections/save", data={"csrf": csrf, **form})
    assert r.status_code == 400 and message in r.text
    assert not (store.home() / "settings.pending.json").exists()
    assert not (store.home() / "restart.request").exists()
    for v in form.values():
        if v.startswith(("sk-", "sk_")):
            assert v not in r.text


def test_quit_asks_the_launcher_to_stop(desk):
    c, csrf = _open(desk)
    r = c.post("/connections/quit", data={"csrf": csrf})
    assert r.status_code == 200 and "TwiceShy is closing" in r.text
    assert (store.home() / "quit.request").exists()


def test_the_restart_page_can_see_a_new_start(desk):
    j = _client(desk).get("/connections/boot").json()
    assert j == {"boot": desk.BOOT}


# ------------------------------------------------------------------------------------ connection checks

def test_check_uses_the_key_typed_in_the_form_and_never_echoes_it(desk, monkeypatch):
    seen = {}

    def fake_claude(key, model, transport=None):
        seen.update(key=key, model=model)
        return checks.Result(True, f"Connected. The key works and {model} is available.")
    monkeypatch.setattr(checks, "claude", fake_claude)
    c, csrf = _open(desk)
    r = c.post("/connections/test", headers={"Accept": "application/json"},
               data={"csrf": csrf, "section": "model", "provider": "claude", "key_claude": FAKE_CLAUDE,
                     "model_claude": "claude-opus-5-6"})
    assert r.status_code == 200 and r.json() == {"model": {"ok": True, "message":
                                                          "Connected. The key works and claude-opus-5-6 is available."}}
    assert seen == {"key": FAKE_CLAUDE, "model": "claude-opus-5-6"} and FAKE_CLAUDE not in r.text
    assert not (store.home() / "settings.pending.json").exists()       # a check saves nothing


def test_check_refuses_a_wrong_key_before_sending_it_anywhere(desk, monkeypatch):
    monkeypatch.setattr(checks, "openrouter", lambda *a, **k: pytest.fail("the key must not be sent"))
    c, csrf = _open(desk)
    r = c.post("/connections/test", headers={"Accept": "application/json"},
               data={"csrf": csrf, "section": "model", "provider": "openrouter", "key_openrouter": FAKE_CLAUDE})
    assert r.json()["model"]["ok"] is False and "sk-or-" in r.json()["model"]["message"]


def test_check_without_a_key_says_what_to_do(desk):
    c, csrf = _open(desk)
    r = c.post("/connections/test", headers={"Accept": "application/json"},
               data={"csrf": csrf, "section": "model", "provider": "claude"})
    assert r.json() == {"model": {"ok": False, "message": "No key saved yet. Paste one above, then check."}}


def test_replay_and_simulated_payments_need_no_connection(desk):
    c, csrf = _open(desk)
    model = c.post("/connections/test", headers={"Accept": "application/json"},
                   data={"csrf": csrf, "section": "model", "provider": "replay"}).json()["model"]
    pay = c.post("/connections/test", headers={"Accept": "application/json"},
                 data={"csrf": csrf, "section": "payments", "payments": "sim"}).json()["payments"]
    assert model["ok"] and pay["ok"] and "No real money" in pay["message"]


def test_check_works_without_javascript(desk, monkeypatch):
    monkeypatch.setattr(checks, "ollama", lambda url, model, transport=None: checks.Result(False, "Ollama refused."))
    c, csrf = _open(desk)
    r = c.post("/connections/test", data={"csrf": csrf, "section": "model", "provider": "ollama"})
    assert r.status_code == 200 and "Ollama refused." in r.text and 'class="check is-bad"' in r.text


def _transport(status, body, seen=None):
    def handle(request):
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, json=body)
    return httpx.MockTransport(handle)


def test_claude_check_reads_the_model_list():
    seen = []
    ok = checks.claude(FAKE_CLAUDE, "claude-opus-5-5",
                       _transport(200, {"data": [{"id": "claude-opus-5-5"}, {"id": "claude-haiku-5-5"}]}, seen))
    assert ok.ok and seen[0].method == "GET" and seen[0].url.path == "/v1/models"
    assert seen[0].headers["x-api-key"] == FAKE_CLAUDE and seen[0].url.host == "api.anthropic.com"
    missing = checks.claude(FAKE_CLAUDE, "claude-made-up", _transport(200, {"data": [{"id": "claude-opus-5-5"}]}))
    assert not missing.ok and "not available" in missing.message
    refused = checks.claude(FAKE_CLAUDE, "claude-opus-5-5", _transport(401, {"error": {}}))
    assert not refused.ok and "refused this key" in refused.message and FAKE_CLAUDE not in refused.message


def test_openrouter_check_reads_the_key_details():
    seen = []
    r = checks.openrouter(FAKE_OPENROUTER, "z-ai/glm-5.3:free", _transport(200, {"data": {"limit_remaining": 3}}, seen))
    assert r.ok and "3" in r.message and seen[0].url.host == "openrouter.ai" and seen[0].url.path == "/api/v1/key"
    assert seen[0].headers["authorization"] == f"Bearer {FAKE_OPENROUTER}"


def test_ollama_check_says_how_to_get_a_missing_model():
    r = checks.ollama("http://127.0.0.1:11434", "qwen3.5:4b", _transport(200, {"models": [{"name": "llama3:8b"}]}))
    assert not r.ok and "ollama pull qwen3.5:4b" in r.message


def test_stripe_check_refuses_a_live_account():
    seen = []
    assert checks.stripe(FAKE_STRIPE, _transport(200, {"livemode": False}, seen)).ok
    assert seen[0].url.path == "/v1/balance" and seen[0].method == "GET"
    live = checks.stripe(FAKE_STRIPE, _transport(200, {"livemode": True}))
    assert not live.ok and "live" in live.message


def test_an_unreachable_provider_is_reported_without_the_key():
    def boom(request):
        raise httpx.ConnectError("no route")
    r = checks.claude(FAKE_CLAUDE, "claude-opus-5-5", httpx.MockTransport(boom))
    assert not r.ok and "could not be reached" in r.message and FAKE_CLAUDE not in r.message


def test_a_database_error_never_shows_the_password():
    # a fake password, joined at run time so the repository's secret scan does not report this file
    password = "not-a-real-" + "password"
    r = checks.database("postgresql://someone:" + password + "@127.0.0.1:1/nothing")
    assert not r.ok and password not in r.message


# ------------------------------------------------------------------------------------ the settings file

@windows
def test_server_env_passes_only_what_the_chosen_providers_need(tmp_path, monkeypatch):
    monkeypatch.setenv("TWICESHY_HOME", str(tmp_path))
    d = store.Desktop(model_provider="claude", payments="sim")
    d.set_secret("claude", FAKE_CLAUDE)
    d.set_secret("openrouter", FAKE_OPENROUTER)
    d.set_secret("stripe", FAKE_STRIPE)
    env = store.server_env(d, "postgresql://twiceshy:twiceshy@127.0.0.1:55440/twiceshy")
    assert env["LLM_PROVIDER"] == "claude" and env["TWICESHY_ANTHROPIC_API_KEY"] == FAKE_CLAUDE
    assert env["LLM_MODEL"] == "claude-opus-5-5" and env["TWICESHY_DESKTOP"] == "1"
    assert "TWICESHY_OPENROUTER_API_KEY" not in env and "STRIPE_SECRET_KEY" not in env
    first = env["SECRET_KEY"]
    assert store.server_env(d, "postgresql://x")["SECRET_KEY"] == first    # same cookie key: same cases
    replay = store.server_env(store.Desktop(), "postgresql://x")
    assert replay["LLM_PROVIDER"] == "replay" and "LLM_MODEL" not in replay


@windows
def test_dpapi_round_trip():
    sealed = store.protect("hello")
    assert "hello" not in sealed and store.unprotect(sealed) == "hello"


def test_a_damaged_or_odd_settings_file(tmp_path):
    p = tmp_path / "settings.json"
    p.write_text("{not json", encoding="utf-8")
    with pytest.raises(store.StoreError, match="could not be read"):
        store.load(p)
    p.write_text(json.dumps({"model_provider": "scripted", "payments": "real-money", "db_mode": "ftp",
                             "unknown": 1}), encoding="utf-8")
    d = store.load(p)
    assert (d.model_provider, d.payments, d.db_mode) == ("replay", "sim", "bundled")


def test_a_refused_save_keeps_the_choices_but_not_the_typed_key(desk):
    c, csrf = _open(desk)
    r = c.post("/connections/save", data={"csrf": csrf, "provider": "claude", "key_claude": FAKE_OPENROUTER,
                                          "model_claude": "claude-haiku-5-5", "payments": "sim", "db_mode": "url"})
    assert r.status_code == 400
    assert 'value="claude" checked' in r.text and 'value="url" checked' in r.text
    assert 'value="claude-haiku-5-5"' in r.text and FAKE_OPENROUTER not in r.text


# ------------------------------------------------------------------------------------ the launcher's side

def _session(tmp_path, monkeypatch):
    monkeypatch.setenv("TWICESHY_HOME", str(tmp_path))
    s = launcher.Session(tmp_path, logging.getLogger("tests.desktop.launcher"))
    s.db = database.Running("bundled", "postgresql://twiceshy:twiceshy@127.0.0.1:55440/twiceshy")
    return s


@windows
def test_every_server_start_of_one_launch_gets_the_same_token(tmp_path, monkeypatch):
    monkeypatch.setenv(access.ENV, "planted-in-the-machine-environment")
    s = _session(tmp_path, monkeypatch)
    first = s._service_env(store.Desktop(), "")
    restart = s._service_env(store.Desktop(model_provider="ollama"), "The new settings did not start.")
    assert first[access.ENV] == restart[access.ENV] == s.token
    assert s.token != "planted-in-the-machine-environment" and len(s.token) >= 40
    assert launcher.Session(tmp_path, s.log).token != s.token          # a new launch, a new token
    store.save(store.Desktop())
    launcher._write_running(tmp_path, s.url)
    for f in tmp_path.rglob("*"):                                      # neither the settings nor running.json
        if f.is_file():
            assert s.token not in f.read_text(encoding="utf-8", errors="ignore"), f


def test_the_window_opens_with_a_one_time_code_and_nothing_is_logged(tmp_path, monkeypatch, capsys):
    s = _session(tmp_path, monkeypatch)
    monkeypatch.delenv("TWICESHY_NO_WINDOW", raising=False)
    opened = []
    monkeypatch.setattr(launcher, "_browser", lambda: Path("C:/Edge/msedge.exe"))
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda args, **kw: opened.append(args) or "a window")
    with _captured(s.log.name) as logged:
        assert s.show("connections") == "a window"
        monkeypatch.setenv("TWICESHY_NO_WINDOW", "1")             # tests: print the address for another browser
        assert s.show() is None
    url = next(a for a in opened[0] if a.startswith("--app=")).removeprefix("--app=")
    assert url.startswith(s.url + "desktop/open?code=") and url.endswith("&to=connections")
    code = url.split("code=")[1].split("&")[0]
    assert access.check_code(s.token, code) and s.token not in url
    printed = capsys.readouterr().out
    assert s.url + "desktop/open?code=" in printed and s.token not in printed
    text = logged.getvalue()
    assert "opening the app window" in text and "code=" not in text and s.token not in text
