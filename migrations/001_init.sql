-- TwiceShy initial schema.
-- All money is stored in minor units (bigint). All rows that a visitor can change carry sandbox_id.
-- Orders, payments and shipments are FICTIONAL seed data.

create extension if not exists pgcrypto;

-- ---------------------------------------------------------------------------
-- Sandboxes: one per visitor cookie, per scoreboard run, per test.
-- ---------------------------------------------------------------------------
create table sandboxes (
    id            uuid primary key default gen_random_uuid(),
    kind          text not null check (kind in ('visitor', 'scoreboard', 'test')),
    faults        jsonb not null default '{}'::jsonb,   -- break-it switches for this sandbox only
    created_at    timestamptz not null default now(),
    last_seen_at  timestamptz not null default now()
);

-- ---------------------------------------------------------------------------
-- Fictional shop data (copied per sandbox from the seed).
-- ---------------------------------------------------------------------------
create table orders (
    sandbox_id      uuid not null references sandboxes(id) on delete cascade,
    id              text not null,
    shop_id         text not null,
    customer_name   text not null,
    customer_email  text not null,
    currency        char(3) not null,
    total_minor     bigint not null check (total_minor >= 0),
    status          text not null,
    placed_at       timestamptz not null,
    fictional       boolean not null default true check (fictional),
    primary key (sandbox_id, id)
);

create table payments (
    sandbox_id           uuid not null references sandboxes(id) on delete cascade,
    id                   text not null,
    order_id             text not null,
    amount_minor         bigint not null check (amount_minor >= 0),
    currency             char(3) not null,
    provider             text not null default 'stripe',
    provider_payment_id  text,                 -- Stripe test-mode PaymentIntent id, created lazily
    captured_at          timestamptz not null,
    primary key (sandbox_id, id),
    foreign key (sandbox_id, order_id) references orders(sandbox_id, id) on delete cascade
);

create table shipments (
    sandbox_id  uuid not null references sandboxes(id) on delete cascade,
    id          text not null,
    order_id    text not null,
    carrier     text not null,
    status      text not null,
    events      jsonb not null default '[]'::jsonb,
    primary key (sandbox_id, id),
    foreign key (sandbox_id, order_id) references orders(sandbox_id, id) on delete cascade
);

-- ---------------------------------------------------------------------------
-- Cases and actions.
-- ---------------------------------------------------------------------------
create table cases (
    id                uuid primary key default gen_random_uuid(),
    sandbox_id        uuid not null references sandboxes(id) on delete cascade,
    shop_id           text not null,
    order_id          text,                      -- filled by Intake, verified by code
    customer_message  text not null,             -- DATA, never instructions
    status            text not null default 'new' check (status in
                        ('new', 'investigating', 'reviewing', 'awaiting_approval',
                         'executing', 'resolved', 'rejected', 'needs_human', 'failed')),
    intake            jsonb,                     -- validated Intake output
    evidence          jsonb,                     -- validated Investigator output
    review            jsonb,                     -- validated Reviewer output
    policy            jsonb,                     -- deterministic policy result
    step_count        int not null default 0,
    cost_usd_micros   bigint not null default 0,
    created_at        timestamptz not null default now(),
    updated_at        timestamptz not null default now()
);
create index cases_sandbox_idx on cases (sandbox_id, created_at desc);

create table actions (
    id                 uuid primary key default gen_random_uuid(),
    sandbox_id         uuid not null references sandboxes(id) on delete cascade,
    case_id            uuid not null references cases(id) on delete cascade,
    type               text not null check (type in ('refund', 'message')),
    amount_minor       bigint check (amount_minor is null or amount_minor > 0),
    currency           char(3),
    payload            jsonb not null default '{}'::jsonb,  -- e.g. message body, payment ref
    intent_key         text not null,
    state              text not null default 'proposed' check (state in
                         ('proposed', 'awaiting_approval', 'ready', 'executing',
                          'succeeded', 'failed', 'unknown', 'awaiting_human', 'rejected')),
    requires_approval  boolean not null default false,
    approved_by        text,
    attempts           int not null default 0,          -- provider calls made
    lease_owner        text,
    lease_expires_at   timestamptz,
    provider_ref       text,                            -- Stripe refund id / outbox message id
    last_error         text,
    created_at         timestamptz not null default now(),
    updated_at         timestamptz not null default now(),
    constraint actions_intent_key_unique unique (intent_key),
    constraint refund_has_amount check (type <> 'refund' or (amount_minor is not null and currency is not null))
);
create index actions_case_idx on actions (case_id);
create index actions_state_idx on actions (state, lease_expires_at);

-- ---------------------------------------------------------------------------
-- Append-only event log: every state change and every agent step.
-- ---------------------------------------------------------------------------
create table events (
    id          bigint generated always as identity primary key,
    sandbox_id  uuid not null references sandboxes(id) on delete cascade,
    case_id     uuid references cases(id) on delete cascade,
    action_id   uuid references actions(id) on delete cascade,
    kind        text not null,          -- 'state', 'agent', 'policy', 'tool', 'fault', 'reconcile', ...
    from_state  text,
    to_state    text,
    actor       text not null,          -- 'executor:<worker>', 'agent:intake', 'human', 'reconciler', ...
    detail      jsonb not null default '{}'::jsonb,
    created_at  timestamptz not null default clock_timestamp()
);
create index events_case_idx on events (case_id, id);
create index events_action_idx on events (action_id, id);

create function events_append_only() returns trigger language plpgsql as $$
begin
    -- Only a sandbox purge (reset / cleanup) may remove events, and it must opt in explicitly.
    if tg_op = 'DELETE' and coalesce(current_setting('twiceshy.allow_purge', true), '') = 'on' then
        return old;
    end if;
    raise exception 'events is append-only (% blocked)', tg_op;
end $$;

create trigger events_no_update before update on events
    for each row execute function events_append_only();
create trigger events_no_delete before delete on events
    for each row execute function events_append_only();

-- ---------------------------------------------------------------------------
-- Job queue (Postgres as the queue). Duplicates are allowed on purpose:
-- "deliver the job twice" must be survivable because actions are protected, not jobs.
-- ---------------------------------------------------------------------------
create table jobs (
    id                bigint generated always as identity primary key,
    sandbox_id        uuid not null references sandboxes(id) on delete cascade,
    case_id           uuid references cases(id) on delete cascade,
    action_id         uuid references actions(id) on delete cascade,
    kind              text not null check (kind in ('run_case', 'execute_action', 'reconcile')),
    status            text not null default 'queued' check (status in ('queued', 'running', 'done', 'dead')),
    run_at            timestamptz not null default now(),
    attempts          int not null default 0,
    max_attempts      int not null default 5,
    lease_owner       text,
    lease_expires_at  timestamptz,
    last_error        text,
    created_at        timestamptz not null default now()
);
create index jobs_claim_idx on jobs (status, run_at);

-- ---------------------------------------------------------------------------
-- Outbox message service: deliberately NO idempotency. Only send + search.
-- ---------------------------------------------------------------------------
create schema outbox;
create table outbox.messages (
    id          uuid primary key default gen_random_uuid(),
    sandbox_id  uuid not null references sandboxes(id) on delete cascade,
    to_address  text not null,
    subject     text not null,
    body        text not null,
    metadata    jsonb not null default '{}'::jsonb,
    created_at  timestamptz not null default now()
);
create index outbox_messages_intent_idx on outbox.messages (sandbox_id, (metadata->>'intent_key'));

-- ---------------------------------------------------------------------------
-- Scoreboard: real runs only. Numbers are computed from these rows.
-- ---------------------------------------------------------------------------
create table scoreboard_runs (
    id           uuid primary key default gen_random_uuid(),
    seed         bigint not null,
    case_count   int not null,
    status       text not null default 'running' check (status in ('running', 'done', 'failed')),
    started_at   timestamptz not null default now(),
    finished_at  timestamptz
);

create table scoreboard_results (
    run_id              uuid not null references scoreboard_runs(id) on delete cascade,
    agent               text not null check (agent in ('naive', 'twiceshy')),
    case_no             int not null,
    scenario            text not null,
    sandbox_id          uuid,
    refunds_expected    int not null,
    refunds_made        int not null,
    messages_expected   int not null,
    messages_made       int not null,
    lost                boolean not null,
    sent_to_human       boolean not null,
    primary key (run_id, agent, case_no)
);

-- ---------------------------------------------------------------------------
-- Worker liveness (shown on the status page; used by restart demo).
-- ---------------------------------------------------------------------------
create table worker_heartbeats (
    worker_id     text primary key,
    started_at    timestamptz not null default now(),
    last_beat_at  timestamptz not null default now()
);

-- ---------------------------------------------------------------------------
-- Demo safety.
-- ---------------------------------------------------------------------------
create table daily_spend (
    day               date primary key,
    cost_usd_micros   bigint not null default 0
);

create table rate_limits (
    bucket        text not null,         -- 'sandbox:<id>' or 'ip:<hash>'
    window_start  timestamptz not null,
    count         int not null default 0,
    primary key (bucket, window_start)
);
