"""One command to check everything, with no keys and no paid service.

    make verify            (Linux/macOS)
    .\\verify.ps1           (Windows)
    uv run python scripts/verify.py [--skip-docker-image]

Needs Docker (for a throwaway Postgres and the image build) and network access for the dependency
audit. Prints PASS or FAIL for each check and exits non-zero if any check fails."""
import argparse
import json
import os
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
os.chdir(ROOT)

PG_NAME, PG_PORT = "twiceshy-verify-db", 55499
DB = f"postgresql://verify:verify@127.0.0.1:{PG_PORT}/verify"
APP_PORT, IMG_PORT = 8099, 8098
RESULTS: list[tuple[str, bool, str]] = []
FAST_ENV = {"WORKER_LEASE_SECONDS": "8", "PROVIDER_TIMEOUT_SECONDS": "2", "SETTLE_SECONDS": "1"}


def check(name):
    def wrap(fn):
        def run(*a, **kw):
            t0 = time.monotonic()
            try:
                ok, note = fn(*a, **kw)
            except Exception as e:  # a crashing check is a failing check, with the reason
                ok, note = False, f"{type(e).__name__}: {e}"
            RESULTS.append((name, ok, note))
            print(f"{'PASS' if ok else 'FAIL'}  {name}  ({time.monotonic() - t0:.0f}s)  {note}", flush=True)
            return ok
        return run
    return wrap


def sh(cmd, env=None, timeout=900, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=timeout, cwd=ROOT,
                          encoding="utf-8", errors="replace", **kw)


def base_env(**extra):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("LLM_", "OPENROUTER", "TWICESHY_", "ANTHROPIC", "STRIPE", "PAYMENTS_", "OUTBOX_"))}
    env.update({"DATABASE_URL": DB, "TEST_DATABASE_URL": DB, "LLM_PROVIDER": "replay", "PYTHONUNBUFFERED": "1",
                "PAYMENTS_PROVIDER": "sim", "PYTHONIOENCODING": "utf-8"})
    env.update(extra)
    return env


# ------------------------------------------------------------------------------------------ checks

SECRET_PATTERNS = [
    ("Anthropic key", re.compile(r"sk-ant-[A-Za-z0-9_-]{24,}")),
    ("OpenRouter key", re.compile(r"sk-or-v1-[0-9a-f]{32,}")),
    ("Stripe key", re.compile(r"\b[sr]k_(?:live|test)_[A-Za-z0-9]{20,}")),
    ("AWS key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("private key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("database password", re.compile(r"postgres(?:ql)?://(?!twiceshy:twiceshy@|verify:verify@)[^:@\s/]+:[^@\s]+@")),
]


@check("secret scan (tracked and untracked files)")
def secret_scan():
    tracked = sh(["git", "ls-files"]).stdout.split()
    untracked = sh(["git", "ls-files", "--others", "--exclude-standard"]).stdout.split()
    if ".env" in tracked:
        return False, ".env is tracked by git"
    hits = []
    for f in tracked + untracked:
        p = ROOT / f
        if not p.is_file() or p.stat().st_size > 2_000_000:
            continue
        text = p.read_text(encoding="utf-8", errors="ignore")
        for label, rx in SECRET_PATTERNS:
            for m in rx.finditer(text):
                hits.append(f"{f}: {label}")
    ignored = sh(["git", "check-ignore", ".env"]).returncode == 0
    if hits:
        return False, "; ".join(sorted(set(hits)))
    return ignored, f"{len(tracked) + len(untracked)} files clean; .env git-ignored: {ignored}"


@check("throwaway Postgres + migrations on an empty database")
def throwaway_db():
    sh(["docker", "rm", "-f", PG_NAME])
    r = sh(["docker", "run", "-d", "--rm", "--name", PG_NAME, "-e", "POSTGRES_USER=verify",
            "-e", "POSTGRES_PASSWORD=verify", "-e", "POSTGRES_DB=verify", "-p", f"127.0.0.1:{PG_PORT}:5432",
            "postgres:17"])
    if r.returncode:
        return False, r.stderr.strip()[-300:]
    import psycopg
    for _ in range(60):
        try:
            psycopg.connect(DB, connect_timeout=2).close()
            break
        except psycopg.OperationalError:
            time.sleep(1)
    time.sleep(1)
    from twiceshy.migrate import migrate
    first = migrate(DB)
    second = migrate(DB)
    files = sorted(p.name for p in (ROOT / "migrations").glob("*.sql"))
    ok = first == files and second == []
    return ok, f"applied {len(first)}/{len(files)} on empty DB; second run applied {len(second)}"


@check("test suite")
def tests():
    # A temp folder of its own: pytest's shared one can hold a link that Windows refuses to delete, and pytest
    # then exits with an error after every test has passed.
    with tempfile.TemporaryDirectory(prefix="twiceshy-verify-", ignore_cleanup_errors=True) as tmp:
        r = sh([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--basetemp", str(Path(tmp) / "pytest")],
               env=base_env(LLM_PROVIDER="scripted"))
    last = [l for l in r.stdout.splitlines() if " passed" in l or " failed" in l or " error" in l]
    if r.returncode:
        fails = [l for l in r.stdout.splitlines() if l.startswith(("FAILED", "ERROR"))]
        return False, (last[-1] if last else (r.stderr or r.stdout)[-300:]) + " | " + " | ".join(fails[:5])
    return True, last[-1] if last else "ok"


@check("scoreboard: 36 scripted cases, naive vs TwiceShy (real run)")
def scoreboard_run():
    import logging
    from twiceshy import scoreboard, worker  # noqa: F401  (worker sets up logging; quiet it after)
    logging.getLogger("twiceshy").setLevel(logging.WARNING)
    run_id = scoreboard.run(DB, n=36, seed=7)
    s = scoreboard.summarize(DB, run_id)
    t, n = s["twiceshy"], s["naive"]
    ok = t["duplicate_refunds"] == 0 and t["duplicate_messages"] == 0 and t["lost_cases"] == 0 and t["cases"] == 36
    fmt = lambda r: (f"dup refunds {r['duplicate_refunds']}, dup messages {r['duplicate_messages']}, "
                     f"lost {r['lost_cases']}, to human {r['sent_to_human']}")
    return ok, f"naive: {fmt(n)} | twiceshy: {fmt(t)}"


@check("app refuses to start when the chosen provider has no key")
def fail_fast():
    r = sh([sys.executable, "-m", "twiceshy.serve", "--port", "8097"],
           env=base_env(LLM_PROVIDER="openrouter"), timeout=60)
    msg = (r.stderr.strip().splitlines() or [""])[-1]
    return r.returncode == 2 and "OPENROUTER_API_KEY" in r.stderr, f"exit {r.returncode}: {msg}"


class Service:
    def __init__(self, port):
        self.port = port
        self.proc = None
        self.log = open(ROOT / ".verify-app.log", "a", encoding="utf-8")

    def start(self):
        kw = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        self.proc = subprocess.Popen([sys.executable, "-m", "twiceshy.serve", "--port", str(self.port),
                                      "--host", "127.0.0.1"], env=base_env(**FAST_ENV), cwd=ROOT,
                                     stdout=self.log, stderr=subprocess.STDOUT, **kw)

    def kill_all(self):
        """Stop the whole service at once: web, supervisor and workers (a crash, not a clean stop)."""
        if not self.proc:
            return
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(self.proc.pid), "/T", "/F"], capture_output=True)
        else:
            os.killpg(self.proc.pid, signal.SIGKILL)
        self.proc.wait(timeout=30)
        self.proc = None


def wait_health(port, seconds=90):
    import httpx
    last = None
    for _ in range(seconds):
        try:
            r = httpx.get(f"http://127.0.0.1:{port}/healthz", timeout=5)
            last = r.json()
            if r.status_code == 200 and last.get("workers_alive", 0) >= 1:
                return True, last
        except Exception as e:
            last = type(e).__name__
        time.sleep(1)
    return False, last


@check("app start + health check (database and worker processes)")
def app_start(svc):
    svc.start()
    ok, h = wait_health(svc.port)
    if not ok:
        return False, f"health: {h}"
    return True, f"db {h['db']}, {h['workers_alive']} worker processes alive, model {h['model']}, payments {h['payments']}"


class Visitor:
    def __init__(self, port):
        import httpx
        self.c = httpx.Client(base_url=f"http://127.0.0.1:{port}", follow_redirects=False, timeout=15)
        r = self.c.get("/")
        self.csrf = re.search(r'name="csrf" value="([^"]+)"', r.text).group(1)
        self.sandbox = self.c.cookies["ts_sb"].rsplit(".", 1)[0]

    def post(self, path, **data):
        return self.c.post(path, data={"csrf": self.csrf, **data})

    def new_case(self, sample_id):
        r = self.post("/cases", sample_id=sample_id)
        assert r.status_code == 303, r.status_code
        return r.headers["location"].rsplit("/", 1)[1]


def _db_one(sql, *args):
    import psycopg
    from psycopg.rows import dict_row
    with psycopg.connect(DB, row_factory=dict_row) as conn:
        return conn.execute(sql, args).fetchone()


def _wait_case(case_id, want, seconds=120, approve_with=None):
    deadline = time.monotonic() + seconds
    status = None
    while time.monotonic() < deadline:
        status = _db_one("select status from cases where id = %s", case_id)["status"]
        if status == "awaiting_approval" and approve_with:
            a = _db_one("select id from actions where case_id = %s and state = 'awaiting_approval'", case_id)
            if a:
                approve_with.post(f"/actions/{a['id']}/approve")
        if status in want:
            return status
        time.sleep(1)
    return status


def _refunds_for_case(case_id):
    return _db_one("""select count(*)::int n from sim.refunds r join actions a
                      on a.intent_key = r.metadata->>'intent_key' where a.case_id = %s""", case_id)["n"]


def _messages_for_case(case_id):
    return _db_one("""select count(*)::int n from outbox.messages m join actions a
                      on a.intent_key = m.metadata->>'intent_key' where a.case_id = %s""", case_id)["n"]


@check("one sample case end to end over HTTP (replayed model, approve if asked, execute, receipt)")
def sample_case(port):
    v = Visitor(port)
    case_id = v.new_case("broken-mug")
    status = _wait_case(case_id, {"resolved", "needs_human", "rejected", "failed"}, approve_with=v)
    page = v.c.get(f"/cases/{case_id}").text
    r, m = _refunds_for_case(case_id), _messages_for_case(case_id)
    ok = status == "resolved" and r == 1 and m == 1 and "Happened exactly once" in page
    return ok, f"case {case_id[:8]} {status}; refunds at provider {r}, messages in outbox {m}"


def _live_pids():
    import psycopg
    from psycopg.rows import dict_row
    with psycopg.connect(DB, row_factory=dict_row) as conn:
        return {r["pid"] for r in conn.execute("""select pid from worker_heartbeats where exit_reason is null
                                                   and last_beat_at > now() - interval '15 seconds'""")}


@check("Break-it: kill worker mid-action (real process exit), supervisor restart, exactly one refund")
def worker_kill(port):
    v = Visitor(port)
    before = _live_pids()
    v.post("/break", switch="kill_worker")
    case_id = v.new_case("broken-mug")
    status = _wait_case(case_id, {"resolved", "needs_human", "failed"}, seconds=150, approve_with=v)
    killed = _db_one("""select pid from worker_heartbeats where exit_reason = 'killed by Break-it switch'
                        order by started_at desc limit 1""")
    fired = _db_one("select count(*)::int n from events where sandbox_id = %s and kind = 'fault'"
                    " and detail->>'switch' = 'kill_worker' and detail ? 'effect'", v.sandbox)["n"]
    reconciled = _db_one("""select count(*)::int n from events e join actions a on a.id = e.action_id
                            where a.case_id = %s and e.detail->>'reconciled' = 'found'""", case_id)["n"]
    # The surviving worker may finish the case before the replacement has started (slow machines,
    # small cloud CPUs). Give the supervisor up to 60 s to show a new worker process.
    deadline = time.monotonic() + 60
    after = _live_pids()
    while not (after - before) and time.monotonic() < deadline:
        time.sleep(1)
        after = _live_pids()
    r = _refunds_for_case(case_id)
    ok = status == "resolved" and fired == 1 and killed and killed["pid"] in before and r == 1 \
        and reconciled == 1 and after - before
    return ok, (f"worker pid {killed['pid'] if killed else '?'} exited 137; new pid(s) {sorted(after - before)}; "
                f"reconciliation found the refund: {bool(reconciled)}; case {status}; refunds {r}")


@check("whole service killed mid-action, restarted, recovers with exactly one refund")
def service_restart(svc):
    v = Visitor(svc.port)
    v.post("/break", switch="kill_worker")
    case_id = v.new_case("broken-mug")
    deadline = time.monotonic() + 90
    fired = 0
    while time.monotonic() < deadline and not fired:
        status = _db_one("select status from cases where id = %s", case_id)["status"]
        if status == "awaiting_approval":
            a = _db_one("select id from actions where case_id = %s and state = 'awaiting_approval'", case_id)
            if a:
                v.post(f"/actions/{a['id']}/approve")
        fired = _db_one("select count(*)::int n from events where case_id = %s and kind = 'fault'", case_id)["n"]
        time.sleep(0.3)
    if not fired:
        return False, "kill switch never fired"
    svc.kill_all()           # web, supervisor and the replacement worker all go down at once
    state_down = _db_one("select state from actions where case_id = %s and type = 'refund'", case_id)["state"]
    svc.start()
    ok, _ = wait_health(svc.port)
    status = _wait_case(case_id, {"resolved", "needs_human", "failed"}, seconds=120)
    r = _refunds_for_case(case_id)
    return (ok and status == "resolved" and r == 1,
            f"refund was '{state_down}' when everything died; after restart case {status}, refunds {r}")


@check("Docker image builds and runs (health check inside the container)")
def docker_image():
    r = sh(["docker", "build", "-q", "-t", "twiceshy-verify", "."], timeout=1200)
    if r.returncode:
        return False, r.stderr.strip()[-300:]
    sh(["docker", "rm", "-f", "twiceshy-verify-app"])
    r = sh(["docker", "run", "-d", "--rm", "--name", "twiceshy-verify-app", "-p", f"127.0.0.1:{IMG_PORT}:8000",
            "-e", f"DATABASE_URL=postgresql://verify:verify@host.docker.internal:{PG_PORT}/verify",
            "--add-host", "host.docker.internal:host-gateway", "twiceshy-verify"])
    if r.returncode:
        return False, r.stderr.strip()[-300:]
    try:
        ok, h = wait_health(IMG_PORT, 120)
        size = sh(["docker", "image", "inspect", "twiceshy-verify", "--format", "{{.Size}}"]).stdout.strip()
        return ok, f"health {h if not ok else 'ok, ' + str(h['workers_alive']) + ' workers'}; image {int(size or 0) // 1_000_000} MB"
    finally:
        sh(["docker", "rm", "-f", "twiceshy-verify-app"])


@check("dependencies pinned (uv.lock) and audited (pip-audit)")
def audit():
    lock = sh(["uv", "lock", "--check"])
    if lock.returncode:
        return False, "uv.lock is out of date: " + lock.stderr.strip()[-200:]
    req = ROOT / ".verify-requirements.txt"
    exp = sh(["uv", "export", "--frozen", "--no-dev", "--no-emit-project", "--no-hashes", "-o", str(req)])
    if exp.returncode:
        return False, exp.stderr.strip()[-200:]
    r = sh([sys.executable, "-m", "pip_audit", "-r", str(req), "--progress-spinner", "off", "--disable-pip", "--no-deps"],
           timeout=600)
    req.unlink(missing_ok=True)
    out = (r.stdout + r.stderr).strip().splitlines()
    pinned = sum(1 for line in exp.stdout.splitlines() if "==" in line) or "all"
    return r.returncode == 0, (out[-1] if out else "no output") + f" (runtime packages pinned: {pinned})"


# ------------------------------------------------------------------------------------------ main

def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-docker-image", action="store_true")
    args = ap.parse_args()
    print(f"TwiceShy verify · {time.strftime('%Y-%m-%d %H:%M:%S')} · no keys, no paid services\n", flush=True)
    svc = Service(APP_PORT)
    try:
        secret_scan()
        if not throwaway_db():
            return summary()
        tests()
        scoreboard_run()
        fail_fast()
        if app_start(svc):
            sample_case(APP_PORT)
            worker_kill(APP_PORT)
            service_restart(svc)
        if not args.skip_docker_image:
            docker_image()
        audit()
    finally:
        svc.kill_all()
        sh(["docker", "rm", "-f", PG_NAME])
    return summary()


def summary() -> int:
    failed = [n for n, ok, _ in RESULTS if not ok]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed" + (f"; FAILED: {', '.join(failed)}" if failed else ""))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
