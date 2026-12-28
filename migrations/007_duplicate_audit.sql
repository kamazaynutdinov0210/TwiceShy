-- Duplicate audit: a while after an action succeeds, count what the provider holds for its intent key.
-- One record is right. More than one means the change happened more than once (a message whose first
-- request landed after the settle wait); the case then goes to a person. See twiceshy/audit.py.
alter table actions add column if not exists audited_at timestamptz;
alter table actions add column if not exists provider_records int;

create index if not exists actions_audit_due_idx on actions (updated_at)
    where state = 'succeeded' and audited_at is null;
