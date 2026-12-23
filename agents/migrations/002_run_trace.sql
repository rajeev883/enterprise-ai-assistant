-- The W3C traceparent of the request that started the run. A run can wait hours for a
-- person and move between workers, and this keeps all of it in one trace.
ALTER TABLE runs ADD COLUMN trace_parent text;
