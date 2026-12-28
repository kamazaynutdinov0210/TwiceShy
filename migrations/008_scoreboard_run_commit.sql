-- The code version that made a scoreboard run, so a report built later from the stored run can name it
-- (docs/FAULT_REPORT.md, twiceshy/fault_report.py). Null when the run was started from the web page:
-- the deployed image has no git history.
alter table scoreboard_runs add column if not exists git_commit text;
