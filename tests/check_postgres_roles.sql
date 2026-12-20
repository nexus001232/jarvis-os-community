-- Run as a local superuser on a disposable database after applying 0001.
-- This test rolls back its fixture, role and grant.
\set ON_ERROR_STOP on
BEGIN;

DO $$
BEGIN
    IF (SELECT pg_get_userbyid(relowner)
        FROM pg_class WHERE oid = 'jarvis.tasks'::regclass)
        <> 'jarvis_migrator'
       OR (SELECT pg_get_userbyid(nspowner) FROM pg_namespace WHERE nspname = 'jarvis')
        <> 'jarvis_migrator'
       OR NOT has_schema_privilege('jarvis_migrator', 'jarvis', 'CREATE')
       OR has_database_privilege('jarvis_migrator', current_database(), 'CREATE')
       OR has_database_privilege('jarvis_runtime', current_database(), 'CREATE')
       OR EXISTS (
           SELECT 1 FROM pg_roles
           WHERE rolname IN ('jarvis_runtime', 'jarvis_migrator')
             AND (rolsuper OR rolbypassrls OR rolcreatedb OR rolcreaterole OR rolreplication
                  OR rolinherit OR NOT rolcanlogin)
       )
       OR pg_has_role('jarvis_runtime', 'jarvis_migrator', 'MEMBER')
       OR EXISTS (
           SELECT 1 FROM pg_roles
           WHERE rolname IN ('anon', 'authenticated', 'service_role')
             AND (has_schema_privilege(oid, 'jarvis', 'USAGE')
                  OR has_table_privilege(oid, 'jarvis.tasks', 'SELECT,INSERT,UPDATE,DELETE')
                  OR has_any_column_privilege(oid, 'jarvis.tasks', 'INSERT,UPDATE'))
       ) THEN
        RAISE EXCEPTION 'Unexpected ownership, role privileges, or API grants';
    END IF;
END
$$;

SET LOCAL ROLE jarvis_runtime;
INSERT INTO jarvis.tasks (id, title)
VALUES ('43bd41a4-6eb0-4dd8-a104-c5ab125fcb51', 'Permission test');

DO $$
BEGIN
    UPDATE jarvis.tasks SET due_at = CURRENT_TIMESTAMP, completed_at = CURRENT_TIMESTAMP
    WHERE id = '43bd41a4-6eb0-4dd8-a104-c5ab125fcb51';
    IF NOT FOUND OR NOT EXISTS (
        SELECT 1 FROM jarvis.tasks
        WHERE id = '43bd41a4-6eb0-4dd8-a104-c5ab125fcb51'
          AND due_at IS NOT NULL AND completed_at IS NOT NULL
    ) THEN
        RAISE EXCEPTION 'Runtime task write or read failed';
    END IF;

    BEGIN
        DELETE FROM jarvis.tasks WHERE false;
        RAISE EXCEPTION 'Runtime can delete tasks';
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;
    BEGIN
        UPDATE jarvis.tasks SET title = 'Forbidden' WHERE false;
        RAISE EXCEPTION 'Runtime can change titles';
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;
    BEGIN
        ALTER TABLE jarvis.tasks ADD COLUMN unwanted text;
        RAISE EXCEPTION 'Runtime can alter the table';
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;
END
$$;

RESET ROLE;
CREATE ROLE jarvis_rls_probe NOLOGIN NOSUPERUSER NOBYPASSRLS;
GRANT USAGE ON SCHEMA jarvis TO jarvis_rls_probe;
GRANT SELECT, INSERT ON jarvis.tasks TO jarvis_rls_probe;
SET LOCAL ROLE jarvis_rls_probe;

DO $$
BEGIN
    IF NOT row_security_active('jarvis.tasks')
       OR NOT has_table_privilege('jarvis.tasks', 'SELECT')
       OR EXISTS (SELECT 1 FROM jarvis.tasks) THEN
        RAISE EXCEPTION 'RLS did not hide rows from a role with a SELECT grant';
    END IF;
    BEGIN
        INSERT INTO jarvis.tasks (id, title)
        VALUES ('2f00d948-59cc-46ff-80e3-8cbcdc5fad4a', 'Forbidden');
        RAISE EXCEPTION 'RLS allowed an insert without a policy';
    EXCEPTION WHEN insufficient_privilege THEN NULL;
    END;
END
$$;

ROLLBACK;
