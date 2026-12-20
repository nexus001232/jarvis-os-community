"""PostgreSQL transactions for tasks and durable jobs."""

from contextlib import contextmanager
from datetime import datetime, timedelta
from uuid import UUID, uuid4

from .jobs import (
    LEASE, LIST_LIMIT, MAX_ATTEMPTS, BriefingSchedule, Failure, Job, JobError, JobKind,
    JobState, briefing_at, job_key, next_briefing,
)
from .presentation import DISPLAY_ZONE
from .tasks import StorageError, Task, TaskCompleted, TaskNotFound

COLUMNS = "id, title, created_at, due_at, completed_at"


class _PostgresStore:
    def __init__(self, dsn: str | None):
        self.dsn = dsn

    @contextmanager
    def _cursor(self):
        if not self.dsn:
            raise StorageError("Set JARVIS_DATABASE_URL to the runtime connection string.")
        try:
            import psycopg
        except ImportError:
            raise StorageError("Install Psycopg in the project virtual environment.") from None

        try:
            with psycopg.connect(
                self.dsn, connect_timeout=5, options="-c timezone=UTC -c statement_timeout=5000"
            ) as connection, connection.cursor() as cursor:
                yield cursor
        except psycopg.Error:
            raise StorageError(
                "Database operation failed. Check the connection and migrations."
            ) from None


class PostgresTaskStore(_PostgresStore):
    def add(self, task_id: UUID, title: str, due_at: datetime | None) -> Task:
        with self._cursor() as cursor:
            cursor.execute(
                f"INSERT INTO jarvis.tasks (id, title, due_at) VALUES (%s, %s, %s) "
                f"RETURNING {COLUMNS}",
                (task_id, title, due_at),
            )
            return Task(*cursor.fetchone())

    def list(self) -> list[Task]:
        with self._cursor() as cursor:
            cursor.execute(
                f"SELECT {COLUMNS} FROM jarvis.tasks "
                "ORDER BY completed_at IS NOT NULL, due_at NULLS LAST, created_at, id"
            )
            return [Task(*row) for row in cursor.fetchall()]

    def complete(self, task_id: UUID) -> Task:
        with self._cursor() as cursor:
            cursor.execute(
                "UPDATE jarvis.tasks SET completed_at = COALESCE(completed_at, statement_timestamp()) "
                f"WHERE id = %s RETURNING {COLUMNS}",
                (task_id,),
            )
            row = cursor.fetchone()
            if row is None:
                raise TaskNotFound("Task not found.")
            return Task(*row)

    def reschedule(self, task_id: UUID, due_at: datetime) -> Task:
        with self._cursor() as cursor:
            cursor.execute(
                f"UPDATE jarvis.tasks SET due_at = %s "
                f"WHERE id = %s AND completed_at IS NULL RETURNING {COLUMNS}",
                (due_at, task_id),
            )
            row = cursor.fetchone()
            if row is not None:
                return Task(*row)
            cursor.execute("SELECT 1 FROM jarvis.tasks WHERE id = %s", (task_id,))
            if cursor.fetchone() is None:
                raise TaskNotFound("Task not found.")
            raise TaskCompleted("A completed task cannot be rescheduled.")


JOB_COLUMNS = (
    "id, user_id, kind, state, scheduled_at, attempts, last_error, reminder_text, lease_token"
)
RETRYABLE_FAILURES = frozenset({Failure.HANDLER_ERROR, Failure.EXECUTION_TIMEOUT, Failure.RATE_LIMITED})
INSERT_JOB = (
    "INSERT INTO jarvis.jobs (id, user_id, kind, reminder_text, scheduled_at, available_at) "
    "VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (id) DO NOTHING"
)
LIVE_LEASE = (
    "id = %s AND user_id = %s AND state = 'running' AND lease_token = %s "
    "AND lease_until > statement_timestamp()"
)


class PostgresJobStore(_PostgresStore):
    def enqueue_reminder(self, job: Job, *, allow_create: bool = True) -> Job:
        with self._cursor() as cursor:
            if allow_create:
                cursor.execute(
                    INSERT_JOB,
                    (job.id, job.user_id, JobKind.REMINDER, job.reminder_text,
                     job.scheduled_at, job.scheduled_at),
                )
            # A new READ COMMITTED statement sees the winner of a concurrent insert.
            cursor.execute(
                f"SELECT {JOB_COLUMNS} FROM jarvis.jobs "
                "WHERE id = %s AND user_id = %s AND kind = 'reminder'",
                (job.id, job.user_id),
            )
            row = cursor.fetchone()
            if row is None:
                if not allow_create:
                    raise JobError("Choose a reminder time in the future.")
                raise JobError("This reminder request ID is already in use.")
            saved = Job.from_row(*row)
            if saved.scheduled_at != job.scheduled_at or saved.reminder_text != job.reminder_text:
                raise JobError("This reminder request ID is already in use.")
            return saved

    def list_jobs(self, user_id: int, *, reminders_only: bool) -> list[Job]:
        if reminders_only:
            query = (
                "WHERE user_id = %s AND kind = 'reminder' AND state IN ('queued', 'running') "
                "ORDER BY scheduled_at, id"
            )
        else:
            query = "WHERE user_id = %s ORDER BY created_at DESC, id DESC"
        with self._cursor() as cursor:
            cursor.execute(f"SELECT {JOB_COLUMNS} FROM jarvis.jobs {query} LIMIT %s",
                           (user_id, LIST_LIMIT))
            return [Job.from_row(*row) for row in cursor.fetchall()]

    def last_successful_completion(self, user_id: int) -> datetime | None:
        with self._cursor() as cursor:
            cursor.execute(
                "SELECT max(finished_at) FROM jarvis.jobs WHERE user_id = %s AND state = 'completed'",
                (user_id,),
            )
            return cursor.fetchone()[0]

    def diagnostics(self, user_id: int) -> dict:
        with self._cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            cursor.execute(
                """
                SELECT current_user = 'jarvis_runtime' AND session_user = 'jarvis_runtime'
                       AND NOT (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb)
                       AND NOT pg_has_role('jarvis_migrator', 'MEMBER'),
                       row_security_active('jarvis.jobs')
                FROM pg_roles WHERE rolname = current_user
                """
            )
            restricted, rls = cursor.fetchone()
            result = {
                "runtime_role": restricted, "jobs_rls_active": rls,
                "client_tls": bool(cursor.connection.pgconn.ssl_in_use),
            }
            if all(result.values()):
                cursor.execute(
                    """
                    SELECT count(*) FILTER (WHERE state = 'queued'),
                           count(*) FILTER (WHERE state = 'running'),
                           count(*) FILTER (WHERE state = 'completed'),
                           count(*) FILTER (WHERE state = 'canceled'),
                           count(*) FILTER (WHERE state = 'failed'),
                           count(*) FILTER (WHERE last_error = 'delivery_uncertain'),
                           count(*) FILTER (WHERE state = 'queued' AND available_at <= now()
                                            AND last_error IS DISTINCT FROM 'delivery_uncertain'),
                           count(*) FILTER (WHERE state = 'running' AND lease_until <= now()),
                           max(finished_at) FILTER (WHERE state = 'completed'),
                           EXISTS (SELECT 1 FROM jarvis.briefing_schedules
                                   WHERE user_id = %s AND next_at <= now())
                    FROM jarvis.jobs WHERE user_id = %s
                    """,
                    (user_id, user_id),
                )
                (*counts, completed, briefing_due) = cursor.fetchone()
                result["queue"] = dict(zip(
                    ("queued", "running", "completed", "canceled", "failed", "delivery_uncertain",
                     "due_now", "expired_leases"), counts, strict=True,
                ))
                result["last_job_completion"] = completed.isoformat() if completed else None
                result["briefing_due"] = briefing_due
            return result

    def cancel_reminder(self, user_id: int, job_id: UUID) -> bool:
        with self._cursor() as cursor:
            cursor.execute(
                """
                UPDATE jarvis.jobs SET state = 'canceled', finished_at = statement_timestamp()
                WHERE id = %s AND user_id = %s AND kind = 'reminder' AND state = 'queued'
                """,
                (job_id, user_id),
            )
            if cursor.rowcount:
                return True
            cursor.execute(
                "SELECT 1 FROM jarvis.jobs WHERE id = %s AND user_id = %s "
                "AND kind = 'reminder' AND state = 'canceled'",
                (job_id, user_id),
            )
            return cursor.fetchone() is not None

    def briefing_schedule(self, user_id: int) -> BriefingSchedule:
        with self._cursor() as cursor:
            return self._briefing_schedule(cursor, user_id)

    @staticmethod
    def _briefing_schedule(cursor, user_id: int) -> BriefingSchedule:
        cursor.execute(
            "SELECT local_time, next_at FROM jarvis.briefing_schedules WHERE user_id = %s",
            (user_id,),
        )
        return BriefingSchedule(*(cursor.fetchone() or (None, None)))

    def set_briefing(self, user_id: int, schedule: BriefingSchedule) -> BriefingSchedule:
        with self._cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO jarvis.briefing_schedules AS schedule (user_id, local_time, next_at)
                VALUES (%s, %s, %s)
                ON CONFLICT (user_id) DO UPDATE
                    SET local_time = EXCLUDED.local_time, next_at = EXCLUDED.next_at
                    WHERE schedule.local_time IS DISTINCT FROM EXCLUDED.local_time
                """,
                (user_id, schedule.local_time, schedule.next_at),
            )
            if cursor.rowcount:
                cursor.execute(
                    """
                    UPDATE jarvis.jobs SET state = 'canceled', finished_at = statement_timestamp()
                    WHERE user_id = %s AND kind = 'morning_briefing' AND state = 'queued'
                    """,
                    (user_id,),
                )
            return self._briefing_schedule(cursor, user_id)

    def claim_due(self, user_id: int, now: datetime) -> tuple[Job | None, int]:
        with self._cursor() as cursor:
            self._materialize_briefing(cursor, user_id, now)
            expired_count = self._recover_expired(cursor, user_id)
            return self._claim(cursor, user_id), expired_count

    @staticmethod
    def _materialize_briefing(cursor, user_id: int, now: datetime) -> None:
        cursor.execute(
            """
            SELECT local_time FROM jarvis.briefing_schedules
            WHERE user_id = %s AND next_at <= %s FOR UPDATE SKIP LOCKED
            """,
            (user_id, now),
        )
        row = cursor.fetchone()
        if row is None:
            return
        local_time, = row
        today = now.astimezone(DISPLAY_ZONE).date()
        due = briefing_at(today, local_time)
        if due <= now:
            job_id = job_key(user_id, JobKind.MORNING_BRIEFING, today.isoformat())
            cursor.execute(
                INSERT_JOB, (job_id, user_id, JobKind.MORNING_BRIEFING, None, due, due)
            )
        cursor.execute(
            "UPDATE jarvis.briefing_schedules SET next_at = %s WHERE user_id = %s",
            (next_briefing(now, local_time), user_id),
        )

    @staticmethod
    def _recover_expired(cursor, user_id: int) -> int:
        cursor.execute(
            """
            WITH expired AS (
                SELECT id FROM jarvis.jobs
                WHERE user_id = %s AND state = 'running' AND lease_until <= statement_timestamp()
                FOR UPDATE SKIP LOCKED
            )
            UPDATE jarvis.jobs
            SET state = CASE WHEN delivery_started OR last_error = 'delivery_uncertain'
                                  OR attempts >= %s THEN 'failed' ELSE 'queued' END,
                finished_at = CASE WHEN delivery_started OR last_error = 'delivery_uncertain'
                                        OR attempts >= %s THEN statement_timestamp() END,
                last_error = CASE WHEN delivery_started OR last_error = 'delivery_uncertain'
                                  THEN 'delivery_uncertain' ELSE 'lease_expired' END,
                lease_token = NULL, lease_until = NULL, delivery_started = false
            WHERE id IN (SELECT id FROM expired)
            """,
            (user_id, MAX_ATTEMPTS, MAX_ATTEMPTS),
        )
        return cursor.rowcount

    @staticmethod
    def _claim(cursor, user_id: int) -> Job | None:
        cursor.execute(
            f"""
            WITH candidate AS (
                SELECT id FROM jarvis.jobs WHERE user_id = %s AND state = 'queued'
                    AND last_error IS DISTINCT FROM 'delivery_uncertain'
                    AND available_at <= statement_timestamp()
                ORDER BY available_at, id LIMIT 1 FOR UPDATE SKIP LOCKED
            )
            UPDATE jarvis.jobs
            SET state = 'running', attempts = attempts + 1,
                lease_token = %s, lease_until = statement_timestamp() + %s::interval
            WHERE id = (SELECT id FROM candidate)
            RETURNING {JOB_COLUMNS}
            """,
            (user_id, uuid4(), LEASE),
        )
        row = cursor.fetchone()
        return Job.from_row(*row) if row else None

    def begin_delivery(self, job: Job) -> bool:
        with self._cursor() as cursor:
            cursor.execute(
                f"UPDATE jarvis.jobs SET delivery_started = true "
                f"WHERE {LIVE_LEASE} AND NOT delivery_started "
                "AND last_error IS DISTINCT FROM 'delivery_uncertain'",
                (job.id, job.user_id, job.lease_token),
            )
            return bool(cursor.rowcount)

    def finish(self, job: Job, failure: Failure | None = None, *,
               retry_in: timedelta | None = None) -> JobState | None:
        state = JobState.COMPLETED
        if failure is not None:
            state = (JobState.QUEUED if failure in RETRYABLE_FAILURES and retry_in is not None
                     and job.attempts < MAX_ATTEMPTS
                     else JobState.FAILED)
        with self._cursor() as cursor:
            cursor.execute(
                f"""
                UPDATE jarvis.jobs SET state = %s, last_error = %s,
                    available_at = CASE WHEN %s = 'queued'
                        THEN statement_timestamp() + %s::interval ELSE available_at END,
                    finished_at = CASE WHEN %s <> 'queued' THEN statement_timestamp() END,
                    lease_token = NULL, lease_until = NULL, delivery_started = false
                WHERE {LIVE_LEASE} AND last_error IS DISTINCT FROM 'delivery_uncertain'
                RETURNING state
                """,
                (state, failure, state, retry_in, state, job.id, job.user_id, job.lease_token),
            )
            row = cursor.fetchone()
            return JobState(row[0]) if row else None
