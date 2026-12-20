BEGIN;
SET LOCAL ROLE jarvis_migrator;


CREATE TABLE jarvis.tasks (
    id uuid PRIMARY KEY,
    title text NOT NULL CHECK (char_length(title) BETWEEN 1 AND 200
                               AND title = btrim(title)
                               AND title !~ '[[:cntrl:]]'),
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    due_at timestamptz,
    completed_at timestamptz
);

REVOKE ALL ON jarvis.tasks FROM PUBLIC;
GRANT USAGE ON SCHEMA jarvis TO jarvis_runtime;
GRANT SELECT ON jarvis.tasks TO jarvis_runtime;
GRANT INSERT (id, title, due_at) ON jarvis.tasks TO jarvis_runtime;
GRANT UPDATE (due_at, completed_at) ON jarvis.tasks TO jarvis_runtime;

ALTER TABLE jarvis.tasks ENABLE ROW LEVEL SECURITY;
CREATE POLICY tasks_read ON jarvis.tasks FOR SELECT TO jarvis_runtime USING (true);
CREATE POLICY tasks_add ON jarvis.tasks FOR INSERT TO jarvis_runtime WITH CHECK (true);
CREATE POLICY tasks_update ON jarvis.tasks FOR UPDATE TO jarvis_runtime
    USING (true) WITH CHECK (true);

COMMIT;
