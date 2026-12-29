# TwiceShy threat model

Written on 27 December 2026 for the public demo. It describes what the code does today. Where
something is not protected, this document says so. Each protection names the code that does it
and the test that checks it. Section 6, added on 28 December, covers the Windows desktop app, which
the public demo does not run.

## What is at stake

TwiceShy is a demo with fictional shop data. Payments are simulated by default, and Stripe can only
be used in test mode. No real money and no real customer data are involved. What still matters:

1. **The product's promise.** A refund is never made twice, never exceeds what was paid, and
   model-written text reaches a customer only after code checks. See README, "What is guaranteed".
2. **Visitor isolation.** One visitor must not be able to see or change another visitor's sandbox.
3. **The shared demo.** Every visitor shares the same database (the Supabase free plan), the same
   two worker processes and, with a live model, the same daily model budget.
4. **Secrets.** These are `DATABASE_URL`, `SECRET_KEY`, `OUTBOX_TOKEN` and, if used, a model key
   and a Stripe test key. In the desktop app, also the keys saved on its Connections page (section 6).

## Trust boundaries

```mermaid
flowchart LR
    B[Browser<br/>anonymous visitor] -->|HTTPS| P[Render proxy<br/>ends TLS, appends to<br/>X-Forwarded-For]
    P -->|HTTP| W[Web app]
    W --> DB[(Postgres)]
    S[Supervisor] --> K[Worker processes]
    K --> DB
    K -->|customer text,<br/>tool results| M{{Model}}
    M -->|JSON proposal| K
    K -->|idempotency key| PAY[Payments<br/>simulated or Stripe test]
    K -->|bearer token| O[Outbox service<br/>at /outbox]
```

| Boundary | What crosses it | Treated as |
|---|---|---|
| Browser to web app | Every request: cookies, form fields, headers | Untrusted. There is no login. |
| Render proxy to web app | `X-Forwarded-For`, `X-Forwarded-Proto` | Trusted only at the position the proxy writes (see below) |
| Customer message to agents | Text written by the visitor | Data, never instructions |
| Model to pipeline | The model's JSON output | Untrusted, checked by code |
| Workers to providers | Refunds and messages | Possible timeouts, lost replies and duplicates |
| App to Postgres | SQL as the database owner | Trusted. The Supabase REST API is closed. |
| This computer to the desktop app's Connections page | Settings, API keys, database URLs | Trusted only from the app window: a loopback client that names this computer in `Host` and holds the launch token (section 6) |

## 1. Visitors and the web app

**Pretending to be another visitor.** Each browser gets its own sandbox. The `ts_sb` cookie holds
the sandbox id and an HMAC-SHA256 signature made with `SECRET_KEY`, cut to 128 bits. The signature
is checked in constant time. A missing or forged cookie gets a new sandbox, never someone else's.
In the web app, every query on cases, actions, fault events, switches and model calls is filtered by
the visitor's own sandbox id, and an action is looked up together with its sandbox
(`twiceshy/web/visitor.py`, `_own_action`, `_case_view` and `_dashboard` in `twiceshy/web/app.py`).
The resolve panel's two POSTs ("Check provider again", "Close as failed") find the action through
`_own_action` too. Only the worker list and the scoreboard are shared by all visitors. Tests:
`test_visitors_cannot_see_or_approve_each_others_cases`,
`test_visitors_cannot_resolve_each_others_actions`, `test_dashboard_never_shows_another_visitors_data`.
- *Not protected:* the cookie is a bearer token. Anyone who copies it gets that sandbox, which
  holds fictional data only. Approvals and resolutions in the demo come from an anonymous visitor ("human (demo
  visitor)", "person (demo visitor)"). A real deployment would need staff who log in.

**Cross-site requests (CSRF).** Every POST needs a form field `csrf` equal to the `ts_csrf` cookie
(compared in constant time). Both cookies are `HttpOnly` and `SameSite=Lax`, and they are `Secure`
over HTTPS. This "double-submit" check only works if other sites cannot set cookies for our host.
`onrender.com` is on the Public Suffix List (checked on 27 Dec 2026, list version 2026-12-23), so
another Render app counts as a different site and cannot set our cookies. Test:
`test_new_case_needs_csrf`.

**Script injection and clickjacking.** The following protections apply:
- Templates are Jinja2 with autoescaping for `.html` files, and no template uses `|safe`.
- The Content Security Policy is `default-src 'self'; style-src 'self' 'unsafe-inline';
  script-src 'self'; frame-ancestors 'none'`. Inline styles are allowed; inline scripts are not.
- Every response also sends `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff` and
  `Referrer-Policy: same-origin`. These headers are also on the error pages that the guard
  middleware returns itself (413, 429, 503). Test: `test_early_error_pages_carry_the_security_headers`.
- Request values reach SQL only as psycopg parameters. A search of the code for SQL built from
  strings, on 27 Dec, found one place: `twiceshy/jobs.py`, which inserts a constant table alias.

**HTTPS.** Render ends TLS, and the app sees plain HTTP. Every HTTPS response carries
`Strict-Transport-Security: max-age=31536000; includeSubDomains`. "HTTPS" here means the scheme that
Render's proxies report in `X-Forwarded-Proto`: the entry at the trusted position, or the last one if they
pass a single value along (test: `test_proxies_that_keep_one_scheme_for_the_whole_chain`). A client that
forges it changes only its own answers. The header is
never sent over plain HTTP, where browsers ignore it. It does not ask for HSTS preloading. Tests:
`test_hsts_is_sent_over_https_only`, `test_https_ended_at_the_proxy_gets_hsts_and_secure_cookies`.

**Leaking information.** Errors show a friendly page, never a stack trace. The log records only the
type of the exception. The OpenAPI and docs pages are turned off. Test:
`test_friendly_error_pages_and_no_stack_traces`.
- *Accepted for a demo:* two pages are public:
  - `/healthz` shows the database status, the migration names, the number of live workers, the
    model provider, the payments provider and how much visitor work waits (counts for all
    visitors together). It shows no secrets.
  - `/break` shows every visitor the worker process ids and their heartbeat times.

**Oversized and odd input.** These limits apply (tests: `test_input_size_limits`,
`test_a_body_without_a_length_is_cut_off_at_the_limit`, `test_odd_form_input_is_never_a_server_error`):
- a POST with a `Content-Length` over 16 KB gets a 413;
- a form body is read up to 16 KB, with at most 20 fields. Reading stops there, also when the client gives no
  length;
- a NUL byte, which Postgres text cannot hold, is replaced; other odd input gets a 4xx, not a server error;
- a customer message is at most 2000 characters.

## 2. Abuse and running out of shared resources

**Which address a request comes from.** Rate limits count per client address. Before Phase 4 the
address was the first `X-Forwarded-For` entry. The client writes that entry, so anyone could pick a
fresh address for every request. Now:
- `TRUSTED_PROXY_HOPS` says how many proxies sit in front of the app. It is 3 in `render.yaml` and
  0 by default. Only an integer from 0 to 5 is accepted; anything else stops the app at start.
- Each proxy appends the address that connected to it. The entry that many places from the right
  is the address our outermost proxy saw. Entries further left are ignored, whatever they say.
- With 0 hops the header is ignored and the TCP peer is the client. If there are fewer entries than
  hops, the TCP peer is kept as well.
- uvicorn's own proxy support is off. With `forwarded_allow_ips="*"` it took the first, forgeable
  entry.
- An address is stored only as a keyed hash: HMAC-SHA256 with `SECRET_KEY`, cut to 64 bits.

Code: `apply_proxy_hops` in `twiceshy/web/visitor.py`, called first in the guard middleware.
Tests:
- `test_client_address_trusts_only_the_configured_proxy_hops`
- `test_a_forged_forwarded_for_still_counts_against_the_real_client`
- `test_serve_leaves_forwarded_headers_to_the_app`
- `test_trusted_proxy_hops_must_be_a_small_whole_number`
- `test_render_blueprint_trusts_three_proxy_hops`

**Rate limits.** Counts are kept in Postgres in fixed windows, so the limits hold across processes.
Limits per sandbox and per address stop one visitor from crowding out the others. The global limits
bound the total, whatever addresses the requests come from.

| Action | Per sandbox | Per client address | All visitors together |
|---|---|---|---|
| New sandbox (first visit, or Reset) | | 20 per hour | 300 per hour |
| New case | 8 per 10 min | 40 per 10 min | 120 per 10 min |
| Any POST | 60 per minute | | |
| Kill a worker now | 3 per minute | 5 per 10 min | 10 per 10 min |
| Check provider again, Close as failed | 10 per minute | | |
| Scoreboard run | | | 1 per 10 min |

Reset counts as a new sandbox. Without that, each reset would bring a fresh per-sandbox budget,
with no limit at all on resets. Tests: `test_new_sandboxes_have_a_global_cap`,
`test_new_cases_have_a_global_cap`, `test_reset_counts_as_a_new_sandbox`,
`test_rate_limit_on_new_cases`, `test_kill_now_has_caps_beyond_the_sandbox`,
`test_resolve_buttons_are_rate_limited`.

**Killing workers.** "Kill a worker process now" on the Break-it screen kills a real process that
every visitor shares. It never kills the last healthy worker on its host. Healthy means three things:
a heartbeat in the last 30 s, not marked as exited, and the process is still running. A Postgres
advisory lock makes the decisions one at a time, so two presses at the same moment cannot together
kill the last healthy worker.
When a kill would leave no healthy worker, the visitor gets a 409 page that says why. With
`WORKER_PROCESSES=1` it is always refused. Tests:
- `test_kill_now_never_kills_the_last_healthy_worker`
- `test_kill_now_kills_one_of_two_healthy_workers_then_refuses`
- `test_two_kill_requests_at_once_still_leave_a_healthy_worker`

**Model spend.** Each case has a limit of 12 model calls, $0.50 and 300 s. All visitors together
have $5.00 a day (`DAILY_MAX_COST_USD`). The public demo replays recorded outputs and makes no model
calls at all.

**Old data.** Visitor sandboxes idle for 24 h are deleted, and so are rate-limit rows older than a
day.

**Not protected:**
- **Page views are not rate limited.** Each page view opens database connections (there is no
  connection pool) and writes the sandbox's last-seen time. A flood of page requests is left to
  the hosting platform.
- **The global limits protect the database and the workers, not availability.** Someone with
  enough addresses can use them up, and new visitors then see "Too many requests" until the window
  ends. That takes 3 addresses for new cases (10 minutes) and 15 for new sandboxes (up to an hour).
  Kill now is a demo feature: 2 addresses can use up its limit for 10 minutes.
- **Addresses are counted one by one.** An IPv6 client usually controls a whole /64 network, so
  the limits per address do not hold it back. The global limits still apply.
- **Fixed windows allow bursts.** Up to twice a limit can pass around a window boundary.
- **The number of proxies comes from one observation.** No official Render page on this was found.
  After the deploy, an ordinary browser visit was logged with `forwarded_for_entries=3`, so the
  setting is 3. Render could change its proxies without notice. Community reports from 2021 say
  its proxy appends to `X-Forwarded-For` and does not replace it, which is why the first entry
  cannot be trusted. Getting the setting wrong has two effects:
  - Too low: all visitors behind the same outer proxy share one address bucket. This is stricter,
    but not forgeable.
  - Too high: a client could choose its own bucket.

  Check after deploy: the `visitor_new` log line records `forwarded_for_entries`, the number of
  entries without any address. For an ordinary browser it should equal `TRUSTED_PROXY_HOPS`.
  `forwarded_proto_entries` must be at least 1. With 0, the app takes the visit for plain HTTP and
  sends neither HSTS nor `Secure` cookies. That has not been checked on Render yet.
  Test: `test_new_visitor_log_counts_forwarded_entries_without_addresses`.
- **The "Kill the worker mid-action" switch is not covered by the kill limits.** That switch kills
  the worker running the visitor's own refund, and only the case limits bound it. It may fire while
  the other worker is restarting. Leases recover the work, but it takes longer.
- **Kill now trusts the process id in the heartbeat row.** If another process on the same host
  reused that id within 30 s, it would be killed. In a container that has run for a short time
  this is very unlikely, but nothing rules it out.

## 3. Customer text and model output

The customer's message is data in the prompt, never instructions. The following hold whatever the
model says:
- **Suspicious requests.** Intake flags instructions in the message, and a flagged case never gets
  an automatic reply.
- **Read-only tools.** The investigator's tools are on an allowlist and run in read-only
  transactions (`set transaction read only`). They answer only for the case's own order in the
  visitor's sandbox (`twiceshy/agents/tools.py`).
- **Strict output.** Model output must be JSON that matches a schema. Invalid output twice sends
  the case to a person.
- **Policy as code.** The policy, not the model, decides. Refunds at or above RM 50, and automatic
  refunds past RM 200 per shop in 24 hours, wait for a person.
- **Refund ceiling.** The ceiling is checked by the policy and again by the executor, under a lock
  on the order.
- **Agent checks.** The repeat guard stops a third identical lookup. The evidence check holds back
  a proposal that relies on sources the investigator did not read.
- **Message checks.** A reply cannot contain links, email addresses, phone numbers, requests for
  passwords, codes or card details, other currencies, or any amount except the refund made.

Tests: `test_agents_pipeline.py`, `test_message_guard.py`, `test_consistency.py`. Also
`test_replay_and_hostile.py`, where 60 random and hostile model runs give no over-refund and
nothing at or above the limit without a person.
- *Not protected:* the message checks are patterns. A link written out in words ("example dot
  com") would pass. In the demo it could only reach the outbox, with a fictional address. The
  evidence check confirms which sources were read, not that each fact's text is true.

## 4. Providers

- **Payments.** Payments are simulated by default. The Stripe adapter refuses any key that is not
  a test key, at start (test: `test_stripe_refuses_live_and_missing_keys`). The intent key is sent
  as the idempotency key, and reconciliation looks it up before any retry. A
  refund it finds counts only with the right amount and currency, and not if Stripe marked it failed or
  canceled (test: `test_stripe_lookup_refuses_a_refund_that_does_not_match_the_action`). The adapter
  has only been run against a fake Stripe, until the owner runs `python -m twiceshy.stripe_check`. That
  command takes the key from the environment only, passes it to its worker processes the same way,
  and never prints it (test: `test_the_whole_check_with_a_worker_that_really_dies`).
- **Outbox.** The outbox is mounted at the public path `/outbox`, and every call needs a bearer
  token, compared in constant time. The token is `OUTBOX_TOKEN`, random at each start unless set.
  Visitors cannot send messages directly (test: `test_outbox_needs_the_token_and_has_no_idempotency`).
  It has no idempotency, on purpose: the duplicate audit covers that (README, "What is guaranteed").
- **Model APIs.** The Anthropic and OpenRouter base URLs are fixed in code (test:
  `test_base_url_is_pinned_even_if_env_points_elsewhere`). A key with the wrong prefix stops the
  app at start (test: `test_rejects_a_key_for_another_service`).

## 5. Database, secrets and supply chain

- **Database access.** The app connects as the database owner, which bypasses row level security.
  Every table has RLS on and no policies, so the Supabase REST API (the publishable key) sees
  nothing (`migrations/002_enable_rls.sql`). Triggers enforce two rules: the event log is
  append-only, and actions only move along the state machine. A sandbox purge has to set a session
  flag first.
  - *Not protected:* anyone with `DATABASE_URL` has full access and can turn the triggers off.
- **Secrets.** Secrets come only from the environment, and `.env` is git-ignored. `make verify`
  scans the tracked and untracked files for key patterns. Log lines carry ids, not customer text,
  and a filter redacts key patterns and database passwords (test: `test_logs_redact_secrets`).
  Render generates `SECRET_KEY`
  (`render.yaml`). Without it, a random key is made at start, so visitors lose their sandboxes and
  the per-address counts start again after a restart.
- **Supply chain.** Dependencies are pinned in `uv.lock`, installed with `--frozen` and audited with
  pip-audit in `make verify`.
  - *Not protected:* the Docker images are pinned by tag, not by digest (`python:3.12-slim`,
    `ghcr.io/astral-sh/uv:latest`).

## 6. The Windows desktop app

The desktop app (`twiceshy/desktop/`, [DESKTOP.md](DESKTOP.md)) runs the same service for one person on
their own Windows computer. Its launcher sets `TWICESHY_DESKTOP=1`, which adds the Connections page, where
the person types API keys and database URLs. The public demo never sets it.

**Who can reach the Connections page.** Its routes answer 404 unless all of these hold (`_desktop_ok`
in `twiceshy/web/app.py`):
- `TWICESHY_DESKTOP` is `1`, and the launcher passed a launch token in `TWICESHY_DESKTOP_TOKEN`;
- the TCP peer is `127.0.0.1` or `::1`;
- the `Host` header names this computer: `127.0.0.1`, `localhost` or `[::1]`, with any port;
- the `ts_desk` cookie holds the launch token, compared in constant time.

The Host check stops DNS rebinding: a web page that points its own name at 127.0.0.1 still sends that
name as the Host. The token stops everything else that can look local. A reverse proxy on the same
machine, for example, connects from 127.0.0.1 and by default sends the upstream address as the Host
(nginx: `proxy_set_header Host $proxy_host`; Apache: `ProxyPreserveHost Off`), but it has no token.

The launcher makes a new token at each launch (`twiceshy/desktop/access.py`) and gives it only to the
service processes it starts. The app window comes in through `/desktop/open` with a one-time code made
from the token with HMAC-SHA256. The code works once and for two minutes, so the browser history keeps
only a used code. That route sets the cookie as HttpOnly and SameSite=Strict, with no expiry date. Without
the cookie, the menu has no Connections entry. The token is never logged, saved or put in an address. The
page's POSTs also need the same CSRF token as every other POST. Tests:
- `test_connections_does_not_exist_on_the_public_site`
- `test_connections_needs_a_local_client_and_a_local_host_name`
- `test_a_proxy_on_this_computer_without_the_launch_token_gets_404`
- `test_a_wrong_launch_token_gets_404`
- `test_desktop_mode_without_a_launch_token_stays_closed`
- `test_the_window_gets_the_token_once_through_a_one_time_code`
- `test_an_expired_or_foreign_code_gets_404`
- `test_every_server_start_of_one_launch_gets_the_same_token`
- `test_the_launch_token_never_reaches_the_logs_or_the_pages`
- `test_the_window_opens_with_a_one_time_code_and_nothing_is_logged`
- `test_save_and_check_need_the_form_token`

**Other computers.** The launcher starts the service with `--host 127.0.0.1`. The bundled Postgres
listens on 127.0.0.1 only and needs a password (scram-sha-256) made at the first start. Docker mode
publishes its port on 127.0.0.1 only and gives `docker` the password by variable name, never on a command
line (`twiceshy/desktop/launcher.py`, `twiceshy/desktop/database.py`). Checked by hand on 28 December; no
automated test.

**Saved keys.** Keys, a typed database URL and the app's own passwords are encrypted with Windows DPAPI
for the current Windows user, with an entropy value of TwiceShy's own (`twiceshy/desktop/store.py`). The
page never sends a saved key back; it shows at most the key's last four characters. Its responses carry
`Cache-Control: no-store`. A refused save shows the person's choices again, never the key they typed. The
log line for a save, `desktop_settings_saved`, names the choices only. Tests:
- `test_save_encrypts_keys_and_asks_the_launcher_to_restart`
- `test_a_saved_key_shows_only_its_last_four_characters`
- `test_the_page_is_not_cached_and_shows_no_key`
- `test_a_refused_save_keeps_the_choices_but_not_the_typed_key`
- `test_dpapi_round_trip`

**Where keys go.** The service gets only the chosen providers' keys, as environment variables
(`server_env` in `twiceshy/desktop/store.py`). The launcher first drops the provider and database
settings it inherited (`CLEARED_ENV`), and in desktop mode the service does not read `.env`
(`twiceshy/config.py`). So a key on this computer meant for another tool is never used. Test:
`test_server_env_passes_only_what_the_chosen_providers_need`.

**Check connection.** Each check makes at most one read-only request (`twiceshy/desktop/checks.py`):
- Claude `GET /v1/models`, OpenRouter `GET /api/v1/key` and Stripe `GET /v1/balance` go to the base URLs
  fixed in code, with an 8 s timeout and without following redirects.
- A typed key with the wrong prefix is refused before it is sent anywhere. Stripe takes only test-mode
  keys, and a balance that reports `livemode` is refused as well.
- Ollama gets `GET /api/tags` at the address typed. The database check connects to the URL typed, and
  its error message never shows the password.
- Replay and simulated payments make no request.

Tests: `test_check_refuses_a_wrong_key_before_sending_it_anywhere`,
`test_check_uses_the_key_typed_in_the_form_and_never_echoes_it`, `test_stripe_check_refuses_a_live_account`,
`test_an_unreachable_provider_is_reported_without_the_key`, `test_a_database_error_never_shows_the_password`,
`test_replay_and_simulated_payments_need_no_connection`.

**Processes and bad settings.** The launcher puts itself in a Windows job object that ends every process
in it when the launcher ends (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`). The service, its workers and the
bundled Postgres start inside it, so they stop with the launcher, even when it is killed. Settings that do
not start fall back to the settings before them, then to replay with simulated payments, then to the
bundled database. Checked by hand on 28 December: a killed launcher took Postgres with it, and a bad
Postgres URL and a missing Ollama model both fell back.

**The build.** `scripts/build_desktop.py` stops unless every `.exe` and `.dll` of the bundled Postgres
carries a valid Authenticode signature from EnterpriseDB.

**Not protected:**
- **Programs running as the same Windows user.** DPAPI ties the keys to the Windows user, not to
  TwiceShy. Any program running as that user can decrypt them, since the entropy value is in the code, or
  read them, and the launch token, from the service's environment. The one-time code is on the app
  window's command line, and with `TWICESHY_NO_WINDOW=1` (tests only) the launcher prints it on standard
  output. A service restart forgets which codes were used, so a used code that is under two minutes old
  works once more after one. DPAPI keeps the keys from other, non-administrator accounts, and from anyone who copies the
  settings file.
- **Other accounts on this computer.** Every account on the computer can reach 127.0.0.1. Without the
  launch token, someone signed in to another Windows account gets 404 on Connections. While the app runs,
  they can still use the other pages, and create cases that spend the saved model key within the case
  limits and `DAILY_MAX_COST_USD`.
- **Other web servers on 127.0.0.1.** Cookies are not separated by port. If the app window opened a page
  from another web server on this computer, the browser would send that server the cookie. TwiceShy's
  pages link to no such page.
- **The other pages do not check the Host header.** Only the Connections routes do. A web page that
  points its own name at 127.0.0.1 and finds the port (the launcher picks a free port at each start) can
  use the other pages in a sandbox of its own. It could create cases there, which with a live model spend
  the saved key within the same limits. It cannot see the owner's sandbox, because its cookies belong to
  its own name.
- **A launch token set by hand on a server.** With `TWICESHY_DESKTOP=1` alone, a server keeps
  Connections closed. If someone also set `TWICESHY_DESKTOP_TOKEN` there by hand, behind a proxy on the
  same machine that value would be the only thing between visitors and Connections. "Check connection"
  lets a visitor make the server send an HTTP GET, or open a Postgres connection, to any address they
  type. Only the launcher sets either variable: `render.yaml`, the Dockerfile and `start.sh` do not, and
  [OPERATIONS.md](OPERATIONS.md#environment-variables) says never to set them on a server.
- **The app and its build tools.** `TwiceShy.exe` is not signed, so Windows SmartScreen can warn about a
  downloaded copy, and nobody can check a copy against the source. The data files under `pgsql/share`
  are not checked. PyInstaller 6.22.3 runs through `uv run --with`, so it is not in `uv.lock` and
  pip-audit does not check it.
- **A Docker database outlives a killed launcher.** Docker runs it, outside the job object. It keeps
  running, on 127.0.0.1 and with its password, until Docker stops it (`docker stop twiceshy-desktop-db`).

## Out of scope

- **Login and roles.** There are no accounts and no admin screen. Anyone may use the demo, and
  that is the point of it.
- **Our own WAF or DDoS protection.** There is none beyond the rate limits above.
- **Real money and real customer data.** Handling them would need staff accounts, permissions per
  shop, approvals tied to a person's identity, and a review of the event log and the provider
  accounts.
