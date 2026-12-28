-- Phase 4/5 runtime: worker processes, sample cases, scoreboard detail, visitor ownership.

-- Each worker heartbeat records its OS process, so "kill worker" can kill a real process.
alter table worker_heartbeats add column if not exists pid int;
alter table worker_heartbeats add column if not exists host text;
alter table worker_heartbeats add column if not exists exit_reason text;

-- Which sample request a case came from (null = free text). Replay mode only has recordings for samples.
alter table cases add column if not exists sample_id text;

-- Per-case notes for the scoreboard (final status, what each agent did).
alter table scoreboard_results add column if not exists detail jsonb not null default '{}'::jsonb;
alter table scoreboard_runs add column if not exists agent_outputs text not null default 'scripted';
alter table scoreboard_runs add column if not exists summary jsonb;
alter table scoreboard_runs add column if not exists error text;

create index if not exists sandboxes_kind_seen_idx on sandboxes (kind, last_seen_at);
create index if not exists jobs_due_idx on jobs (status, run_at);
