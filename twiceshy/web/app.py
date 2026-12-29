"""FastAPI web app: cases, case detail, overview, event log, Break-it, scoreboard, health, the outbox service,
and, in the desktop app only, Connections.
Usage: uvicorn twiceshy.web.app:app"""
import os
import re
import secrets
import socket
import uuid
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteHTTPException

from .. import cases, events, jobs, logs, models, outbox_service, pipeline, sandbox, samples, scoreboard, switches
from ..config import DEFAULT_MODELS, env_float, load_settings
from ..db import connect
from ..desktop import access
from ..supervisor import kill_pid, pid_alive
from ..worker import build_providers
from . import visitor

settings = load_settings()                       # raises ConfigError: the app refuses to start
_llm, MODEL = models.build(settings)             # same check the worker does
DB = settings.database_url
PROXY_HOPS = settings.trusted_proxy_hops         # proxies in front of us whose X-Forwarded-* we trust
HOST = socket.gethostname()                      # "kill now" only kills worker processes on this host
PIPE = pipeline.PipelineSettings.from_env()
# The resolve panel asks the provider through the same providers and Break-it switches as the workers.
PROVIDERS = build_providers(settings)
PROVIDER_TIMEOUT = env_float("PROVIDER_TIMEOUT_SECONDS", 5)
PERSON = "person (demo visitor)"
log = logs.setup("twiceshy.web")
HERE = Path(__file__).parent
FINAL = {"resolved", "rejected", "needs_human", "failed", "awaiting_approval"}
# The desktop app's launcher sets this and binds 127.0.0.1 only. The public demo never has it: there, anyone
# could otherwise change the keys for everybody.
DESKTOP = os.environ.get("TWICESHY_DESKTOP") == "1"
# One random token per launch, from the launcher. Without it the Connections routes stay closed.
DESKTOP_TOKEN = os.environ.get(access.ENV, "") if DESKTOP else ""
BOOT = secrets.token_hex(8)                      # new on every start: the restart page waits for a new value

app = FastAPI(title="TwiceShy", docs_url=None, redoc_url=None, openapi_url=None)
app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
app.mount("/outbox", outbox_service.create_app(DB))
templates = Jinja2Templates(directory=HERE / "templates")
templates.env.filters["money"] = lambda m: "" if m is None else f"RM {m / 100:,.2f}"
templates.env.filters["usd"] = lambda micros: f"${(micros or 0) / 1_000_000:,.4f}"
templates.env.filters["num"] = lambda n: f"{n or 0:,}"


# --------------------------------------------------------------------------------- middleware

MAX_BODY = 16_384
HSTS = "max-age=31536000; includeSubDomains"     # one year; sent over HTTPS only (RFC 6797)


def _security_headers(request: Request, response: Response) -> Response:
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Content-Security-Policy"] = ("default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                                   "script-src 'self'; frame-ancestors 'none'")
    if request.url.scheme == "https":   # behind Render: the scheme its proxy reported (apply_proxy_hops)
        response.headers["Strict-Transport-Security"] = HSTS
    return response


@app.middleware("http")
async def guard(request: Request, call_next):
    # First decide who the client is, before anything reads the address or the scheme.
    visitor.apply_proxy_hops(request.scope, PROXY_HOPS)
    path = request.url.path
    if request.method == "POST" and int(request.headers.get("content-length") or 0) > MAX_BODY:
        return _security_headers(request, _error_page(request, 413, "That request is too large."))
    is_page = not (path.startswith(("/static", "/outbox", "/healthz", "/livez")))
    if is_page:
        try:
            sid, new = visitor.resolve_sandbox(DB, request)
        except visitor.RateLimited as e:
            return _security_headers(request, _error_page(request, 429, e.detail))
        except Exception as e:  # database down: friendly page, no stack trace
            log.error(logs.kv("visitor_error", error=type(e).__name__))
            return _security_headers(request, _error_page(
                request, 503, "The demo database is not reachable right now. Try again shortly."))
        if new:   # the entry count (never an address) shows how many proxies really sit in front
            log.info(logs.kv("visitor_new", sandbox=sid,
                             forwarded_for_entries=len(visitor.forwarded_for(request.scope)),
                             forwarded_proto_entries=len(visitor.forwarded_proto(request.scope))))
        request.state.sandbox_id = sid
        request.state.csrf = visitor.csrf_token(request)
    response = await call_next(request)
    if is_page:
        secure = request.url.scheme == "https"
        if new or visitor.unsign(request.cookies.get(visitor.SANDBOX_COOKIE)) != request.state.sandbox_id:
            response.set_cookie(visitor.SANDBOX_COOKIE, visitor.sign(request.state.sandbox_id),
                                max_age=visitor.COOKIE_MAX_AGE, httponly=True, samesite="lax", secure=secure)
        if request.cookies.get(visitor.CSRF_COOKIE) != request.state.csrf:
            response.set_cookie(visitor.CSRF_COOKIE, request.state.csrf, max_age=visitor.COOKIE_MAX_AGE,
                                httponly=True, samesite="lax", secure=secure)
    return _security_headers(request, response)


def _error_page(request: Request, status: int, message: str) -> Response:
    if request.url.path.startswith(("/outbox", "/healthz", "/livez")) or "json" in request.headers.get("accept", ""):
        return JSONResponse({"error": message}, status_code=status)
    return templates.TemplateResponse(request, "error.html", {"status": status, "message": message,
                                                              "model": MODEL, "csrf": ""}, status_code=status)


@app.exception_handler(StarletteHTTPException)
async def http_error(request: Request, exc: StarletteHTTPException):
    msg = exc.detail if isinstance(exc.detail, str) and exc.status_code != 404 else "That page does not exist."
    return _error_page(request, exc.status_code, msg)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    return _error_page(request, 400, "Something in that request was not valid.")


@app.exception_handler(Exception)
async def server_error(request: Request, exc: Exception):
    log.error(logs.kv("server_error", path=request.url.path, error=type(exc).__name__))
    return _error_page(request, 500, "Something went wrong on our side. The error was logged.")


def page(request: Request, name: str, **ctx) -> HTMLResponse:
    return templates.TemplateResponse(request, name, {"model": MODEL, "csrf": request.state.csrf,
                                                      "payments": settings.payments_provider,
                                                      "desktop": _desktop_ok(request), **ctx})


async def posted(request: Request, limit: str = "post_sandbox") -> dict:
    form = await visitor.read_form(request)
    visitor.check_csrf(request, form)
    visitor.hit(DB, limit, request.state.sandbox_id)
    return form


def _uuid(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise StarletteHTTPException(status_code=404)


# --------------------------------------------------------------------------------- health

def _status() -> dict:
    with connect(DB) as conn:
        migrations = [r["name"] for r in conn.execute("select name from schema_migrations order by name")]
        workers = conn.execute("""select count(*)::int n, min(extract(epoch from now() - last_beat_at))::int age
                                  from worker_heartbeats where last_beat_at > now() - interval '30 seconds'
                                  and exit_reason is null""").fetchone()
    return {"db": "ok", "migrations": migrations, "workers_alive": workers["n"],
            "worker_alive": workers["n"] > 0, "worker_last_beat_s": workers["age"],
            "model": MODEL.provider, "payments": settings.payments_provider}


def _backlog() -> dict:
    """Visitors' work that waits, for a person who watches the service. It does not decide the status code:
    restarting the service would not make a backlog smaller."""
    with connect(DB) as conn:
        j = conn.execute("""select count(*) filter (where j.status = 'queued' and j.run_at <= now())::int due,
                                   count(*) filter (where j.status = 'running')::int running,
                                   count(*) filter (where j.status = 'dead')::int dead,
                                   coalesce(extract(epoch from now() - min(j.run_at)
                                       filter (where j.status = 'queued' and j.run_at <= now())), 0)::int oldest
                            from jobs j join sandboxes s on s.id = j.sandbox_id where s.kind = 'visitor'""").fetchone()
        a = conn.execute("""select count(*) filter (where a.state = 'unknown')::int unknown,
                                   count(*) filter (where a.state = 'awaiting_human')::int waiting
                            from actions a join sandboxes s on s.id = a.sandbox_id where s.kind = 'visitor'""").fetchone()
    return {"jobs_due": j["due"], "oldest_due_job_s": j["oldest"], "jobs_running": j["running"], "jobs_dead": j["dead"],
            "actions_unknown": a["unknown"], "actions_awaiting_human": a["waiting"]}


@app.get("/livez")
def livez():
    """This process answers. No database, no worker: that is /healthz."""
    return {"alive": True}


@app.get("/healthz")
def healthz():
    try:
        s = {**_status(), "backlog": _backlog()}
    except Exception as exc:  # report, do not hide
        return JSONResponse({"db": "error", "error": type(exc).__name__}, status_code=503)
    return JSONResponse(s, status_code=200 if s["worker_alive"] else 503)


# --------------------------------------------------------------------------------- cases

@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    sid = request.state.sandbox_id
    with connect(DB) as conn:
        rows = conn.execute("""select id, status, order_id, sample_id, left(customer_message, 90) preview, created_at
                               from cases where sandbox_id = %s order by created_at desc limit 50""",
                            (sid,)).fetchall()
    return page(request, "index.html", cases=rows, samples=samples.SAMPLES)


@app.post("/cases")
async def create_case(request: Request):
    form = await posted(request, "new_case_sandbox")
    visitor.hit(DB, "new_case_ip", visitor.client_ip_bucket(request))
    visitor.hit(DB, "new_case_global", visitor.ALL)
    sid = request.state.sandbox_id
    sample = samples.BY_ID.get(form.get("sample_id", ""))
    message = sample.message if sample else form.get("message", "").strip()
    if not message:
        raise StarletteHTTPException(status_code=400, detail="Please choose a sample request or write a message.")
    if len(message) > cases.MAX_MESSAGE_CHARS:
        raise StarletteHTTPException(status_code=400, detail=f"Messages are limited to {cases.MAX_MESSAGE_CHARS} characters.")
    with connect(DB) as conn, conn.transaction():
        case = cases.create_case(conn, sid, sandbox.SHOP_ID, message, sample_id=sample.id if sample else None)
        jobs.enqueue(conn, sid, "run_case", case_id=case["id"])
    log.info(logs.kv("case_created", case=case["id"], sample=sample.id if sample else "free_text"))
    return RedirectResponse(f"/cases/{case['id']}", status_code=303)


def _case_view(sid: str, case_id: str) -> dict:
    with connect(DB) as conn:
        case = conn.execute("select * from cases where id = %s and sandbox_id = %s", (case_id, sid)).fetchone()
        if case is None:
            raise StarletteHTTPException(status_code=404)
        evs = conn.execute("""select id, kind, actor, from_state, to_state, detail, created_at, action_id
                              from events where case_id = %s order by id""", (case_id,)).fetchall()
        acts = conn.execute("select * from actions where case_id = %s order by created_at", (case_id,)).fetchall()
        receipts = []
        for a in acts:
            if a["type"] == "refund":
                found = conn.execute("""select id, amount_minor, created_at from sim.refunds
                                        where sandbox_id = %s and metadata->>'intent_key' = %s""",
                                     (sid, a["intent_key"])).fetchall()
            else:
                found = conn.execute("""select id::text, created_at from outbox.messages
                                        where sandbox_id = %s and metadata->>'intent_key' = %s""",
                                     (sid, a["intent_key"])).fetchall()
            receipts.append({"action": a, "found": found})
    # Model calls get their own table (tokens, latency, cost); the timeline shows everything else.
    calls = [e["detail"] for e in evs if e["kind"] == "model"]
    totals = {k: sum(c.get(k) or 0 for c in calls)
              for k in ("input_tokens", "output_tokens", "latency_ms", "cost_usd_micros")}
    return {"case": case, "events": [e for e in evs if e["kind"] != "model"], "calls": calls,
            "call_totals": totals, "actions": acts, "receipts": receipts,
            "atype": {str(a["id"]): a["type"] for a in acts},
            "final": case["status"] in FINAL and not any(a["state"] in ("ready", "executing", "unknown")
                                                         for a in acts)}


def _dashboard(sid: str) -> dict:
    """The visitor's own sandbox at a glance. Every query is limited to this one sandbox."""
    with connect(DB) as conn:
        statuses = conn.execute("""select status, count(*)::int n from cases where sandbox_id = %s
                                   group by status order by n desc, status""", (sid,)).fetchall()
        acts = conn.execute("""select type, state, count(*)::int n, coalesce(sum(amount_minor), 0)::bigint amount
                               from actions where sandbox_id = %s group by type, state order by type, state""",
                            (sid,)).fetchall()
        provider = conn.execute(
            """select (select count(*) from sim.refunds where sandbox_id = %s)::int refunds,
                      (select coalesce(sum(amount_minor), 0) from sim.refunds where sandbox_id = %s)::bigint refunded,
                      (select count(*) from outbox.messages where sandbox_id = %s)::int messages""",
            (sid, sid, sid)).fetchone()
        # A switch firing is logged by 'break-it'; a later consequence of one (a held request landing) is not
        # counted as another firing.
        fired = conn.execute("""select detail->>'switch' as switch, count(*)::int n from events
                                where sandbox_id = %s and kind = 'fault' and actor = 'break-it'
                                  and not (detail ? 'late_arrival')
                                group by 1 order by n desc, 1""", (sid,)).fetchall()
        recent = conn.execute("""select detail, created_at, case_id from events
                                 where sandbox_id = %s and kind = 'fault' and actor = 'break-it'
                                 order by id desc limit 10""", (sid,)).fetchall()
        calls = conn.execute(
            """select detail->>'agent' agent, count(*)::int n,
                      coalesce(sum((detail->>'input_tokens')::bigint), 0)::bigint input_tokens,
                      coalesce(sum((detail->>'output_tokens')::bigint), 0)::bigint output_tokens,
                      coalesce(sum((detail->>'cost_usd_micros')::bigint), 0)::bigint cost_usd_micros,
                      (count(*) filter (where detail ? 'error'))::int failed
               from events where sandbox_id = %s and kind = 'model' group by 1 order by 1""", (sid,)).fetchall()
        # Read-only panels for the overview: what reconciliation concluded, the job queue, the latest events.
        recon = conn.execute("""select detail->>'reconciled' outcome, count(*)::int n, max(created_at) last_at
                                from events where sandbox_id = %s and kind = 'state' and detail ? 'reconciled'
                                group by 1""", (sid,)).fetchall()
        queue = conn.execute("""select status, count(*)::int n from jobs where sandbox_id = %s
                                group by status order by status""", (sid,)).fetchall()
        latest = conn.execute("""select e.id, e.kind, e.actor, e.from_state, e.to_state, e.detail, e.created_at,
                                        e.case_id, a.type action_type
                                 from events e left join actions a on a.id = e.action_id
                                 where e.sandbox_id = %s and e.kind <> 'model' order by e.id desc limit 8""",
                              (sid,)).fetchall()
    armed = {k: n for k, n in switches.get(DB, sid).items() if k in switches.BY_KEY and n}
    totals = {k: sum(c[k] for c in calls) for k in ("n", "input_tokens", "output_tokens", "cost_usd_micros", "failed")}
    return {"statuses": statuses, "cases_total": sum(s["n"] for s in statuses), "actions": acts,
            "provider": provider, "fired": fired, "recent": recent, "armed": armed, "calls": calls,
            "call_totals": totals, "titles": {s.key: s.title for s in switches.SWITCHES},
            "recon": {r["outcome"]: r for r in recon}, "queue": queue, "latest": latest}


@app.get("/dashboard", response_class=HTMLResponse)
def dashboard(request: Request):
    return page(request, "dashboard.html", **_dashboard(request.state.sandbox_id), system=_status())


EVENT_LOG_ROWS = 200


def _event_log(sid: str) -> dict:
    """The visitor's own events, newest first. Read-only: the database refuses updates and deletes on events."""
    with connect(DB) as conn:
        rows = conn.execute("""select e.id, e.case_id, e.action_id, e.kind, e.actor, e.from_state, e.to_state,
                                      e.detail, e.created_at, a.type action_type
                               from events e left join actions a on a.id = e.action_id
                               where e.sandbox_id = %s order by e.id desc limit %s""", (sid, EVENT_LOG_ROWS)).fetchall()
        total = conn.execute("select count(*)::int n from events where sandbox_id = %s", (sid,)).fetchone()["n"]
    return {"events": rows, "total": total, "limit": EVENT_LOG_ROWS}


@app.get("/events", response_class=HTMLResponse)
def event_log(request: Request):
    return page(request, "events.html", **_event_log(request.state.sandbox_id))


@app.get("/cases/{case_id}", response_class=HTMLResponse)
def case_detail(request: Request, case_id: str):
    return page(request, "case.html", **_case_view(request.state.sandbox_id, _uuid(case_id)))


@app.get("/cases/{case_id}/live", response_class=HTMLResponse)
def case_live(request: Request, case_id: str):
    return page(request, "_case_live.html", **_case_view(request.state.sandbox_id, _uuid(case_id)))


def _own_action(sid: str, action_id: str) -> dict:
    with connect(DB) as conn:
        a = conn.execute("select * from actions where id = %s and sandbox_id = %s", (action_id, sid)).fetchone()
    if a is None:
        raise StarletteHTTPException(status_code=404)
    return a


@app.post("/actions/{action_id}/approve")
async def approve(request: Request, action_id: str):
    await posted(request)
    a = _own_action(request.state.sandbox_id, _uuid(action_id))
    if a["state"] == "awaiting_approval" and pipeline.approve_action(DB, a["id"], by="human (demo visitor)"):
        log.info(logs.kv("action_approved", case=a["case_id"], action=a["id"]))
    return RedirectResponse(f"/cases/{a['case_id']}", status_code=303)


@app.post("/actions/{action_id}/reject")
async def reject(request: Request, action_id: str):
    await posted(request)
    a = _own_action(request.state.sandbox_id, _uuid(action_id))
    if a["state"] == "awaiting_approval" and pipeline.reject_action(
            DB, a["id"], by="human (demo visitor)", reason="rejected by reviewer on screen"):
        log.info(logs.kv("action_rejected", case=a["case_id"], action=a["id"]))
    return RedirectResponse(f"/cases/{a['case_id']}", status_code=303)


@app.post("/actions/{action_id}/check-again")
async def check_again(request: Request, action_id: str):
    """Resolve panel: ask the provider once more about an action that waits for a person."""
    await posted(request, "resolve_sandbox")
    a = _own_action(request.state.sandbox_id, _uuid(action_id))
    result = await run_in_threadpool(pipeline.check_again, DB, a["id"], PROVIDERS, by=PERSON,
                                     timeout=PROVIDER_TIMEOUT)
    log.info(logs.kv("action_checked_again", case=a["case_id"], action=a["id"], result=result))
    return RedirectResponse(f"/cases/{a['case_id']}", status_code=303)


@app.post("/actions/{action_id}/close")
async def close_failed(request: Request, action_id: str):
    """Resolve panel: close an action that waits for a person as failed, without calling the provider."""
    await posted(request, "resolve_sandbox")
    a = _own_action(request.state.sandbox_id, _uuid(action_id))
    if pipeline.close_as_failed(DB, a["id"], by=PERSON):
        log.info(logs.kv("action_closed_as_failed", case=a["case_id"], action=a["id"]))
    return RedirectResponse(f"/cases/{a['case_id']}", status_code=303)


@app.post("/reset")
async def reset(request: Request):
    await posted(request)
    visitor.count_new_sandbox(DB, request)    # before the purge: a refused reset keeps the old sandbox
    old = request.state.sandbox_id
    sandbox.purge_sandbox(DB, old)
    request.state.sandbox_id = sandbox.create_sandbox(DB, kind="visitor")
    log.info(logs.kv("sandbox_reset", old=old, new=request.state.sandbox_id))
    return RedirectResponse("/", status_code=303)


# --------------------------------------------------------------------------------- break it

def _workers() -> list[dict]:
    with connect(DB) as conn:
        return conn.execute("""select worker_id, pid, host, started_at, exit_reason,
                                      extract(epoch from now() - last_beat_at)::int age_s
                               from worker_heartbeats order by started_at desc limit 8""").fetchall()


@app.get("/break", response_class=HTMLResponse)
def break_it(request: Request):
    sid = request.state.sandbox_id
    with connect(DB) as conn:
        fired = conn.execute("""select detail, created_at, case_id from events
                                where sandbox_id = %s and kind = 'fault' order by id desc limit 15""",
                             (sid,)).fetchall()
    return page(request, "break.html", switches=switches.SWITCHES, faults=switches.get(DB, sid),
                fired=fired, workers=_workers(), host=HOST)


@app.post("/break")
async def break_set(request: Request):
    form = await posted(request)
    key = form.get("switch", "")
    if key not in switches.BY_KEY:
        raise StarletteHTTPException(status_code=400, detail="Unknown switch.")
    shots = form.get("shots", "")
    shots = int(shots) if re.fullmatch("[0-9]{1,3}", shots) else None
    switches.arm(DB, request.state.sandbox_id, key, 0 if form.get("off") else shots)
    return RedirectResponse("/break", status_code=303)


HEALTHY_SECONDS = 30   # a worker is healthy if it sent a heartbeat this recently (as in /healthz)


def _healthy_local_workers(conn) -> list[dict]:
    """Worker processes on this host with a recent heartbeat, not marked as exited, still running.
    Newest first. Only this host counts: they are the only processes this server could kill."""
    rows = conn.execute("""select worker_id, pid from worker_heartbeats
                           where host = %s and exit_reason is null and pid is not null
                             and last_beat_at > now() - make_interval(secs => %s)
                           order by started_at desc""", (HOST, HEALTHY_SECONDS)).fetchall()
    return [r for r in rows if pid_alive(r["pid"])]


@app.post("/break/kill-now")
async def kill_now(request: Request):
    """Kill a real worker process, but never the last healthy one, so work never stops. The
    worker processes are shared by every visitor, so there are limits per address and in total."""
    await posted(request, "kill_sandbox")
    visitor.hit(DB, "kill_ip", visitor.client_ip_bucket(request))
    visitor.hit(DB, "kill_global", visitor.ALL)
    with connect(DB) as conn, conn.transaction():
        # One decision at a time, so two presses at once cannot together kill the last healthy worker.
        conn.execute("select pg_advisory_xact_lock(hashtextextended('twiceshy-kill-now', 0))")
        healthy = _healthy_local_workers(conn)
        w = healthy[0] if len(healthy) >= 2 else None
        if w:
            conn.execute("update worker_heartbeats set exit_reason = 'killed from the Break-it screen'"
                         " where worker_id = %s", (w["worker_id"],))
            events.log(conn, sandbox_id=request.state.sandbox_id, kind="fault", actor="visitor",
                       detail={"switch": "kill_now", "effect": f"worker process {w['pid']} killed"})
    if w is None:
        raise StarletteHTTPException(status_code=409, detail=(
            "Not killed: killing a worker now would leave no healthy worker process to do the work. "
            "Wait a few seconds for the supervisor to start a replacement, then try again."))
    kill_pid(w["pid"])
    log.warning(logs.kv("worker_killed_from_screen", pid=w["pid"]))
    return RedirectResponse("/break", status_code=303)


# --------------------------------------------------------------------------------- scoreboard

@app.get("/scoreboard", response_class=HTMLResponse)
def scoreboard_page(request: Request):
    return page(request, "scoreboard.html", sb=scoreboard.latest(DB), faults=scoreboard.FAULTS)


@app.post("/scoreboard/run")
async def scoreboard_run(request: Request):
    await posted(request)
    visitor.hit(DB, "scoreboard_global", "all")
    scoreboard.start_background(DB)
    return RedirectResponse("/scoreboard", status_code=303)


# --------------------------------------------------------------------------------- desktop: Connections
# Choose the model provider, payment provider and database on this computer. Saving writes the settings for
# the launcher (twiceshy/desktop/launcher.py), which restarts the service with them, or goes back to the
# previous settings if the new ones do not start.

LOOPBACK = {"127.0.0.1", "::1"}
LOCAL_NAMES = {"127.0.0.1", "localhost", "[::1]"}
PROVIDER_CHOICES = [
    ("replay", "Recorded replay", "Plays back a recorded run of a real model. No key; nothing is sent anywhere."),
    ("ollama", "Local Ollama", "A free model that runs on this computer through Ollama. No key."),
    ("openrouter", "OpenRouter", "Hosted models, many of them free, through one OpenRouter key."),
    ("claude", "Claude", "Anthropic's Claude models, with your Anthropic API key."),
]
DB_LABELS = {"bundled": "Postgres inside TwiceShy, on this computer", "docker": "Postgres in Docker Desktop",
             "url": "Postgres at a URL you gave"}


def _host_name(header: str) -> str:
    """'127.0.0.1:8000' -> '127.0.0.1', '[::1]:8000' -> '[::1]', 'localhost' -> 'localhost'."""
    header = header.strip().lower()
    if header.startswith("["):
        return header.split("]", 1)[0] + "]"
    return header.rsplit(":", 1)[0]


def _local_desktop(request: Request) -> bool:
    """Desktop mode with a launch token to check against, a loopback connection, and a Host header that names
    this computer. The Host check stops a web page that re-points a DNS name at 127.0.0.1."""
    return (DESKTOP and bool(DESKTOP_TOKEN) and (request.client.host if request.client else "") in LOOPBACK
            and _host_name(request.headers.get("host", "")) in LOCAL_NAMES)


def _desktop_ok(request: Request) -> bool:
    """The app window that the launcher opened: all of `_local_desktop`, and the launch-token cookie. A proxy on
    this computer passes `_local_desktop` with its default settings, but it does not have the token."""
    return _local_desktop(request) and access.matches(DESKTOP_TOKEN, request.cookies.get(access.COOKIE))


def _desktop_only(request: Request) -> None:
    if not _desktop_ok(request):
        raise StarletteHTTPException(status_code=404)


def _no_store(response: Response) -> Response:
    response.headers["Cache-Control"] = "no-store"
    return response


def _connections_page(request: Request, results: dict | None = None, error: str | None = None,
                      status: int = 200, form: dict | None = None) -> Response:
    from ..desktop import store
    try:
        d = store.load()
    except store.StoreError as e:
        d, error = store.Desktop(), error or str(e)
    if form:   # after a check or a refused save, show the choices the person made (never the keys they typed)
        d = store.shown_choices(d, form)
    response = page(request, "connections.html", d=d, providers=PROVIDER_CHOICES, db_labels=DB_LABELS,
                    defaults=DEFAULT_MODELS, results=results or {}, error=error,
                    running_db=os.environ.get("TWICESHY_DB_MODE", ""),
                    notice=os.environ.get("TWICESHY_DESKTOP_NOTICE", ""),
                    done=request.query_params.get("done") == "1")
    response.status_code = status
    return _no_store(response)


def _run_checks(form: dict) -> dict:
    from ..desktop import checks, store
    d = store.load()
    section = form.get("section") if form.get("section") in ("model", "payments", "database") else "model"
    try:
        if section == "payments":
            if form.get("payments", d.payments) == "sim":
                return {"payments": checks.Result(True, "Simulated payments need no connection. No real money moves.")}
            typed = form.get("key_stripe", "").strip()
            key = store.check_key("stripe", typed) if typed else d.secret("stripe")
            if not key:
                return {"payments": checks.Result(False, "No Stripe key saved yet. Paste a test-mode key, then check.")}
            return {"payments": checks.stripe(key)}
        if section == "database":
            mode = form.get("db_mode", d.db_mode)
            typed = form.get("db_url", "").strip()
            if mode == "url":
                url = store.check_url(typed, "postgres") if typed else d.secret("database_url")
                if not url:
                    return {"database": checks.Result(False, "Enter the Postgres URL, then check.")}
                return {"database": checks.database(url)}
            if mode == os.environ.get("TWICESHY_DB_MODE"):
                return {"database": checks.database(DB)}
            return {"database": checks.Result(True, f"TwiceShy starts {DB_LABELS[mode].lower()} when you save.")}
        provider = form.get("provider", d.model_provider)
        if provider not in store.MODEL_PROVIDERS:
            raise store.StoreError("Choose one of the listed model providers.")
        model = store.check_model(form.get(f"model_{provider}", "")) or d.model_for(provider)
        if provider == "replay":
            return {"model": checks.Result(True, "Recorded replay needs no connection: it plays back a stored run.")}
        if provider == "ollama":
            url = store.check_url(form.get("ollama_url", "").strip() or d.ollama_url, "ollama")
            return {"model": checks.ollama(url, model)}
        typed = form.get(f"key_{provider}", "").strip()
        key = store.check_key(provider, typed) if typed else d.secret(provider)
        if not key:
            return {"model": checks.Result(False, "No key saved yet. Paste one above, then check.")}
        return {"model": (checks.claude if provider == "claude" else checks.openrouter)(key, model)}
    except store.StoreError as e:
        return {section: checks.Result(False, str(e))}


_OPENED: set[str] = set()                        # one-time codes already used by this server process
OPEN_TARGETS = {"connections": "/connections", "done": "/connections?done=1"}


@app.get("/desktop/open")
async def desktop_open(request: Request, code: str = "", to: str = ""):
    """The app window's way in: a one-time code from the launcher becomes the launch-token cookie. The token
    itself never appears in an address, so the browser history keeps only a used, expired code."""
    if not _local_desktop(request):
        raise StarletteHTTPException(status_code=404)
    where = OPEN_TARGETS.get(to, "/")
    nonce = access.check_code(DESKTOP_TOKEN, code)
    if nonce is None or nonce in _OPENED:
        if _desktop_ok(request):                 # Back to this address, in a window that is already in
            return _no_store(RedirectResponse(where, status_code=303))
        raise StarletteHTTPException(status_code=404)
    _OPENED.add(nonce)
    response = RedirectResponse(where, status_code=303)
    response.set_cookie(access.COOKIE, DESKTOP_TOKEN, httponly=True, samesite="strict", path="/")
    log.info(logs.kv("desktop_window_opened"))
    return _no_store(response)


@app.get("/connections", response_class=HTMLResponse)
def connections(request: Request):
    _desktop_only(request)
    return _connections_page(request)


@app.post("/connections/test")
async def connections_test(request: Request):
    _desktop_only(request)
    form = await posted(request)
    results = await run_in_threadpool(_run_checks, form)
    if "json" in request.headers.get("accept", ""):
        return _no_store(JSONResponse({k: v.as_dict() for k, v in results.items()}))
    return _connections_page(request, results=results, form=form)


@app.post("/connections/save")
async def connections_save(request: Request):
    _desktop_only(request)
    form = await posted(request)
    from ..desktop import store
    try:
        d = store.apply_form(store.load(), form)
        store.save(d, store.home() / "settings.pending.json")
        (store.home() / "restart.request").write_text(BOOT, encoding="utf-8")
    except store.StoreError as e:
        return _connections_page(request, error=str(e), status=400, form=form)
    log.info(logs.kv("desktop_settings_saved", model=d.model_provider, payments=d.payments, db=d.db_mode))
    return _no_store(page(request, "restarting.html", boot=BOOT, quitting=False))


@app.post("/connections/quit")
async def connections_quit(request: Request):
    _desktop_only(request)
    await posted(request)
    from ..desktop import store
    store.home().mkdir(parents=True, exist_ok=True)
    (store.home() / "quit.request").write_text(BOOT, encoding="utf-8")
    return _no_store(page(request, "restarting.html", boot=BOOT, quitting=True))


@app.get("/connections/boot")
def connections_boot(request: Request):
    _desktop_only(request)
    return _no_store(JSONResponse({"boot": BOOT}))
