-- Phase 2: database-level guards on actions, and a simulated payment provider.

-- Order an action belongs to (part of the intent key; used for the execution-time refund ceiling).
alter table actions add column order_id text;
create index actions_order_idx on actions (sandbox_id, order_id) where type = 'refund';

-- ---------------------------------------------------------------------------
-- Guard trigger: even a buggy code path cannot skip a state, or change what an action does
-- after it was proposed. The Python state machine enforces the same table; this is the backstop.
-- ---------------------------------------------------------------------------
create function public.actions_guard() returns trigger language plpgsql set search_path = '' as $$
begin
    if tg_op = 'INSERT' then
        if new.state <> 'proposed' then
            raise exception 'actions must be inserted as proposed, got %', new.state;
        end if;
        return new;
    end if;

    if new.intent_key is distinct from old.intent_key
       or new.type is distinct from old.type
       or new.amount_minor is distinct from old.amount_minor
       or new.currency is distinct from old.currency
       or new.case_id is distinct from old.case_id
       or new.sandbox_id is distinct from old.sandbox_id
       or new.order_id is distinct from old.order_id
       or new.payload is distinct from old.payload then
        raise exception 'action % is immutable except for its state and execution fields', old.id;
    end if;

    if new.state is distinct from old.state and not (old.state || '>' || new.state = any (array[
        'proposed>awaiting_approval', 'proposed>ready', 'proposed>rejected',
        'awaiting_approval>ready', 'awaiting_approval>rejected',
        'ready>executing', 'ready>rejected', 'ready>awaiting_human',
        'executing>succeeded', 'executing>failed', 'executing>unknown', 'executing>ready',
        'unknown>succeeded', 'unknown>ready', 'unknown>awaiting_human',
        'awaiting_human>ready', 'awaiting_human>succeeded', 'awaiting_human>failed'
    ])) then
        raise exception 'illegal action transition % -> %', old.state, new.state;
    end if;

    new.updated_at := clock_timestamp();
    return new;
end $$;

create trigger actions_guard before insert or update on actions
    for each row execute function public.actions_guard();

-- ---------------------------------------------------------------------------
-- Simulated payment provider ("sim"). Behaves like Stripe where it matters:
--   * an idempotency key returns the first result again, and rejects different parameters;
--   * refunds can be listed per charge and matched on metadata.intent_key;
--   * total refunds can never exceed the charge.
-- Used by tests, the scoreboard, and the demo when no Stripe test key is set.
-- It lives in the same database for convenience but is only touched through its provider class.
-- ---------------------------------------------------------------------------
create schema sim;

create table sim.charges (
    sandbox_id    uuid not null references public.sandboxes(id) on delete cascade,
    id            text not null,
    amount_minor  bigint not null check (amount_minor > 0),
    currency      char(3) not null,
    created_at    timestamptz not null default now(),
    primary key (sandbox_id, id)
);

create table sim.refunds (
    id               text primary key,
    sandbox_id       uuid not null references public.sandboxes(id) on delete cascade,
    charge_id        text not null,
    amount_minor     bigint not null check (amount_minor > 0),
    currency         char(3) not null,
    idempotency_key  text not null,
    metadata         jsonb not null default '{}'::jsonb,
    created_at       timestamptz not null default clock_timestamp(),
    unique (sandbox_id, idempotency_key),
    foreign key (sandbox_id, charge_id) references sim.charges(sandbox_id, id) on delete cascade
);
create index sim_refunds_charge_idx on sim.refunds (sandbox_id, charge_id);

alter table sim.charges enable row level security;
alter table sim.refunds enable row level security;
