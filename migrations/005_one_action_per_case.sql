-- A model may change its mind between runs (a different amount means a different intent key).
-- The database still allows at most one refund and one customer message per case.
create unique index actions_one_refund_per_case on actions (case_id) where type = 'refund';
create unique index actions_one_message_per_case on actions (case_id) where type = 'message';
