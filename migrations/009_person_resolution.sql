-- Phase 6 (R2, the resolve panel): an action that waits for a person (awaiting_human) can only be moved by
-- that person's resolution from the case page. No worker, sweeper, janitor or auditor can move it.
--
--   * The resolution sets the transaction-local flag twiceshy.resolved_by (twiceshy/actions.py, resolve()).
--     Without it, any change of state out of awaiting_human is refused.
--   * awaiting_human -> succeeded also needs the provider's reference: a person can mark an action
--     succeeded only when the provider was asked again and holds the change.
--   * awaiting_human -> ready is no longer allowed: once a person owns an action, it is never sent again.
--     The only ways out are succeeded (found at the provider) and failed (closed by the person).
create or replace function public.actions_guard() returns trigger language plpgsql set search_path = '' as $$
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

    if old.state = 'awaiting_human' and new.state is distinct from old.state then
        if coalesce(current_setting('twiceshy.resolved_by', true), '') = '' then
            raise exception 'action % waits for a person: only a person''s resolution may move it', old.id;
        end if;
        if new.state = 'succeeded' and new.provider_ref is null then
            raise exception 'action % can be marked succeeded only with the provider''s reference', old.id;
        end if;
    end if;

    if new.state is distinct from old.state and not (old.state || '>' || new.state = any (array[
        'proposed>awaiting_approval', 'proposed>ready', 'proposed>rejected',
        'awaiting_approval>ready', 'awaiting_approval>rejected',
        'ready>executing', 'ready>rejected', 'ready>awaiting_human',
        'executing>succeeded', 'executing>failed', 'executing>unknown', 'executing>ready',
        'unknown>succeeded', 'unknown>ready', 'unknown>awaiting_human',
        'awaiting_human>succeeded', 'awaiting_human>failed'
    ])) then
        raise exception 'illegal action transition % -> %', old.state, new.state;
    end if;

    new.updated_at := clock_timestamp();
    return new;
end $$;
