-- Supabase linter 0011: pin search_path so the trigger cannot be hijacked by a caller's search_path.
alter function public.events_append_only() set search_path = '';
