BEGIN;
SET LOCAL ROLE jarvis_migrator;

CREATE TABLE jarvis.jobs (
    id uuid PRIMARY KEY,
    user_id bigint NOT NULL CHECK (user_id > 0 AND user_id < 4503599627370496),
    kind text NOT NULL CHECK (kind IN ('reminder', 'morning_briefing')),
    state text NOT NULL DEFAULT 'queued'
        CHECK (state IN ('queued', 'running', 'completed', 'failed', 'canceled')),
    reminder_text text,
    scheduled_at timestamptz NOT NULL CHECK (isfinite(scheduled_at)),
    available_at timestamptz NOT NULL CHECK (isfinite(available_at)),
    created_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    finished_at timestamptz,
    attempts smallint NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 3),
    last_error text CHECK (last_error IN (
        'lease_expired', 'handler_error', 'execution_timeout', 'invalid_payload',
        'briefing_expired', 'delivery_rejected', 'delivery_uncertain', 'rate_limited'
    )),
    lease_token uuid,
    lease_until timestamptz,
    delivery_started boolean NOT NULL DEFAULT false,
    CHECK ((kind = 'reminder' AND reminder_text IS NOT NULL
               AND char_length(reminder_text) BETWEEN 1 AND 500
               AND reminder_text = btrim(reminder_text)
               AND reminder_text !~ '[[:cntrl:]]')
           OR (kind = 'morning_briefing' AND reminder_text IS NULL)),
    CHECK (available_at >= scheduled_at),
    CHECK ((state = 'running' AND lease_token IS NOT NULL AND lease_until IS NOT NULL)
           OR (state <> 'running' AND lease_token IS NULL AND lease_until IS NULL
               AND NOT delivery_started)),
    CHECK ((state IN ('completed', 'failed', 'canceled')) = (finished_at IS NOT NULL)),
    CHECK (state <> 'failed' OR last_error IS NOT NULL),
    CHECK (state <> 'running' OR attempts > 0),
    CHECK (state <> 'queued' OR attempts < 3)
);

CREATE INDEX jobs_queued ON jarvis.jobs (user_id, available_at, id) WHERE state = 'queued';
CREATE INDEX jobs_leased ON jarvis.jobs (user_id, lease_until) WHERE state = 'running';
CREATE INDEX jobs_recent ON jarvis.jobs (user_id, created_at DESC, id DESC);

CREATE TABLE jarvis.briefing_schedules (
    user_id bigint PRIMARY KEY CHECK (user_id > 0 AND user_id < 4503599627370496),
    local_time time,
    next_at timestamptz,
    CHECK (local_time IS NULL OR (local_time < time '24:00' AND extract(second FROM local_time) = 0)),
    CHECK ((local_time IS NULL AND next_at IS NULL)
           OR (local_time IS NOT NULL AND next_at IS NOT NULL AND isfinite(next_at)))
);

REVOKE ALL ON jarvis.jobs, jarvis.briefing_schedules FROM PUBLIC, anon, authenticated, service_role;
GRANT SELECT ON jarvis.jobs, jarvis.briefing_schedules TO jarvis_runtime;
GRANT INSERT (id, user_id, kind, reminder_text, scheduled_at, available_at)
    ON jarvis.jobs TO jarvis_runtime;
GRANT UPDATE (state, available_at, finished_at, attempts, last_error,
              lease_token, lease_until, delivery_started) ON jarvis.jobs TO jarvis_runtime;
GRANT INSERT (user_id, local_time, next_at), UPDATE (local_time, next_at)
    ON jarvis.briefing_schedules TO jarvis_runtime;

ALTER TABLE jarvis.jobs ENABLE ROW LEVEL SECURITY;
ALTER TABLE jarvis.briefing_schedules ENABLE ROW LEVEL SECURITY;

CREATE POLICY jobs_read ON jarvis.jobs FOR SELECT TO jarvis_runtime USING (true);
CREATE POLICY jobs_add ON jarvis.jobs FOR INSERT TO jarvis_runtime WITH CHECK (true);
CREATE POLICY jobs_update ON jarvis.jobs FOR UPDATE TO jarvis_runtime USING (true) WITH CHECK (true);
CREATE POLICY briefing_read ON jarvis.briefing_schedules FOR SELECT TO jarvis_runtime USING (true);
CREATE POLICY briefing_add ON jarvis.briefing_schedules FOR INSERT TO jarvis_runtime WITH CHECK (true);
CREATE POLICY briefing_update ON jarvis.briefing_schedules FOR UPDATE TO jarvis_runtime
    USING (true) WITH CHECK (true);

COMMIT;
