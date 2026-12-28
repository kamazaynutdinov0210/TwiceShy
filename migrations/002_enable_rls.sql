-- Supabase exposes the public schema through its REST API to anyone holding the publishable key.
-- TwiceShy never uses that API: the app connects as the database owner, which bypasses RLS.
-- Enabling RLS with no policies denies every REST/anon request to these tables.
alter table schema_migrations  enable row level security;
alter table sandboxes          enable row level security;
alter table orders             enable row level security;
alter table payments           enable row level security;
alter table shipments          enable row level security;
alter table cases              enable row level security;
alter table actions            enable row level security;
alter table events             enable row level security;
alter table jobs               enable row level security;
alter table scoreboard_runs    enable row level security;
alter table scoreboard_results enable row level security;
alter table worker_heartbeats  enable row level security;
alter table daily_spend        enable row level security;
alter table rate_limits        enable row level security;
alter table outbox.messages    enable row level security;
