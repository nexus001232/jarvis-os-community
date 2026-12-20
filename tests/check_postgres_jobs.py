"""Opt-in SQL integration checks for a migrated, approved development database."""

from contextlib import contextmanager
from datetime import datetime, time, timedelta, timezone
import os
from pathlib import Path
import sys
import unittest
from uuid import uuid4

import psycopg

from jarvis_os.jobs import BriefingSchedule, Failure, JobError, JobKind, JobService, JobState
from jarvis_os.postgres import PostgresJobStore


class TransactionJobStore(PostgresJobStore):
    """Use the production statements inside a fixture that always rolls back."""

    def __init__(self, connection):
        self.connection = connection

    @contextmanager
    def _cursor(self):
        with self.connection.cursor() as cursor:
            yield cursor


class PostgresJobsChecks(unittest.TestCase):
    def setUp(self):
        try:
            connection = psycopg.connect(
                os.environ["JARVIS_DATABASE_URL"], connect_timeout=5,
                options="-c timezone=UTC -c statement_timeout=5000",
            )
        except psycopg.Error:
            self.fail("Could not connect using the approved development runtime DSN.")
        self.connection = self.enterContext(connection)
        self.enterContext(self.connection.transaction(force_rollback=True))
        self.store = TransactionJobStore(self.connection)
        self.user_id = 1 + uuid4().int % (2**52 - 2)
        role, self.now = self.connection.execute(
            "SELECT current_user, statement_timestamp()"
        ).fetchone()
        self.assertEqual(role, "jarvis_runtime")
        self.today = datetime(2026, 1, 5, 2, tzinfo=timezone.utc)
        self.service = JobService(self.store, self.user_id, clock=lambda: self.today)
        self.assertEqual(self.store.list_jobs(self.user_id, reminders_only=False), [])
        self.assertEqual(self.store.briefing_schedule(self.user_id), BriefingSchedule(None, None))

    def claim(self):
        return self.store.claim_due(self.user_id, self.today)

    def add_due(self):
        return self.service.remind((self.today + timedelta(minutes=1)).isoformat(), "Job test")

    def expire(self, job):
        self.connection.execute(
            "UPDATE jarvis.jobs SET lease_until = statement_timestamp() - interval '1 second' "
            "WHERE id = %s AND user_id = %s", (job.id, self.user_id)
        )

    def test_permissions(self):
        for table in ("jarvis.jobs", "jarvis.briefing_schedules"):
            role, rls, can_delete, can_truncate, owner = self.connection.execute(
                """
                SELECT current_user, row_security_active(%s),
                       has_table_privilege(%s, 'DELETE'), has_table_privilege(%s, 'TRUNCATE'),
                       pg_has_role('jarvis_migrator', 'MEMBER')
                """,
                (table, table, table),
            ).fetchone()
            self.assertEqual((role, rls, can_delete, can_truncate, owner),
                             ("jarvis_runtime", True, False, False, False))
            rows = self.connection.execute(
                """
                SELECT rolname, has_schema_privilege(oid, 'jarvis', 'USAGE,CREATE'),
                       has_table_privilege(oid, %s, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER'),
                       has_any_column_privilege(oid, %s, 'SELECT,INSERT,UPDATE,REFERENCES')
                FROM pg_roles WHERE rolname IN ('anon', 'authenticated', 'service_role')
                """,
                (table, table),
            ).fetchall()
            self.assertEqual(len(rows), 3)
            for _, schema_access, table_access, column_access in rows:
                self.assertFalse(any((schema_access, table_access, column_access)))

        editable, insertable, can_advance = self.connection.execute(
            """
            SELECT has_column_privilege('jarvis.jobs', 'reminder_text', 'UPDATE'),
                   has_column_privilege('jarvis.jobs', 'state', 'INSERT'),
                   has_column_privilege('jarvis.briefing_schedules', 'next_at', 'UPDATE')
            """
        ).fetchone()
        self.assertEqual((editable, insertable, can_advance), (False, False, True))

    def test_scheduling_deduplication_and_cancellation(self):
        request = uuid4()
        timestamp = (self.now + timedelta(days=1)).isoformat()
        job = self.service.remind(timestamp, "Job test", request_id=request)
        self.assertEqual(job, self.service.remind(timestamp, "Job test", request_id=request))
        with self.assertRaises(JobError):
            self.service.remind(timestamp, "Different text", request_id=request)
        self.assertEqual((None, 0), self.claim())
        self.assertFalse(self.store.cancel_reminder(self.user_id + 1, job.id))
        self.assertTrue(self.service.cancel_reminder(str(job.id)))
        self.assertTrue(self.service.cancel_reminder(str(job.id)))
        self.assertEqual([], self.service.list(reminders_only=True))
        self.assertEqual([JobState.CANCELED], [job.state for job in self.service.list()])

    def test_expired_leases_restart_and_duplicate_delivery_fence(self):
        self.add_due()
        first, expired = self.claim()
        self.assertEqual((first.attempts, expired), (1, 0))
        self.assertFalse(self.service.cancel_reminder(str(first.id)))
        self.assertEqual((None, 0), self.claim())
        self.expire(first)

        # Instantiate a fresh adapter to exercise restart from stored state alone.
        self.store = TransactionJobStore(self.connection)
        second, expired = self.claim()
        self.assertEqual((second.id, second.attempts, expired), (first.id, 2, 1))
        self.assertEqual(second.last_error, Failure.LEASE_EXPIRED)
        self.assertNotEqual(first.lease_token, second.lease_token)
        self.assertIsNone(self.store.finish(first, Failure.HANDLER_ERROR))
        self.assertFalse(self.store.begin_delivery(first))
        self.assertTrue(self.store.begin_delivery(second))
        self.assertFalse(self.store.begin_delivery(second))
        self.expire(second)

        self.assertEqual((None, 1), self.claim())
        failed, = self.service.list()
        self.assertEqual((failed.state, failed.last_error, failed.attempts),
                         (JobState.FAILED, Failure.DELIVERY_UNCERTAIN, 2))

    def test_retry_delay_and_limit(self):
        self.add_due()
        for attempt in (1, 2, 3):
            job, expired = self.claim()
            self.assertEqual((job.attempts, expired), (attempt, 0))
            state = self.store.finish(job, Failure.HANDLER_ERROR, retry_in=timedelta(minutes=5))
            self.assertEqual(state, JobState.QUEUED if attempt < 3 else JobState.FAILED)
            self.assertEqual((None, 0), self.claim())
            if attempt < 3:
                self.connection.execute(
                    "UPDATE jarvis.jobs SET available_at = statement_timestamp() "
                    "WHERE id = %s AND user_id = %s", (job.id, self.user_id)
                )
        failed, = self.service.list()
        self.assertEqual((failed.state, failed.last_error), (JobState.FAILED, Failure.HANDLER_ERROR))

    def test_legacy_queued_uncertain_job_is_ineligible(self):
        job = self.add_due()
        self.connection.execute("UPDATE jarvis.jobs SET last_error = 'delivery_uncertain' WHERE id = %s", (job.id,))
        self.assertEqual(self.claim(), (None, 0))
        self.assertEqual(self.service.list()[0].attempts, 0)

    def test_stored_uncertain_outcome_survives_finalization_and_lease_recovery(self):
        self.add_due()
        job, _ = self.claim()
        self.connection.execute("UPDATE jarvis.jobs SET last_error = 'delivery_uncertain' WHERE id = %s", (job.id,))
        self.assertFalse(self.store.begin_delivery(job))
        self.assertIsNone(self.store.finish(job))
        self.assertIsNone(self.store.finish(job, Failure.RATE_LIMITED, retry_in=timedelta(seconds=1)))
        self.expire(job)
        self.assertEqual(self.claim(), (None, 1))
        saved, = self.service.list()
        self.assertEqual((saved.state, saved.last_error), (JobState.FAILED, Failure.DELIVERY_UNCERTAIN))

    def test_reminders_from_different_offsets_store_the_same_utc_instant(self):
        first = self.service.remind("2026-01-06T08:00:00+08:00", "East offset")
        second = self.service.remind("2026-01-05T19:00:00-05:00", "West offset")
        self.assertEqual(first.scheduled_at, datetime(2026, 1, 6, tzinfo=timezone.utc))
        self.assertEqual(second.scheduled_at, first.scheduled_at)

    def test_expiration_on_final_attempt_is_terminal(self):
        self.add_due()
        for attempt in (1, 2, 3):
            job, _ = self.claim()
            self.assertEqual(job.attempts, attempt)
            self.expire(job)
        self.assertEqual((None, 1), self.claim())
        failed, = self.service.list()
        self.assertEqual((failed.state, failed.last_error), (JobState.FAILED, Failure.LEASE_EXPIRED))

    def test_briefing_skips_previous_days_and_materializes_once(self):
        old = self.today - timedelta(days=3)
        self.store.set_briefing(self.user_id, BriefingSchedule(time(8), old))
        result = self.store.set_briefing(self.user_id, BriefingSchedule(time(8), self.now))
        self.assertEqual(result.next_at, old)
        job, expired = self.claim()
        self.assertEqual((job.kind, expired), (JobKind.MORNING_BRIEFING, 0))
        self.assertEqual(job.scheduled_at, datetime(2026, 1, 5, tzinfo=timezone.utc))
        self.assertTrue(self.store.begin_delivery(job))
        self.assertEqual(JobState.COMPLETED, self.store.finish(job))
        self.assertIsNone(self.store.finish(job))
        self.assertEqual((None, 0), self.claim())
        self.assertEqual(len(self.service.list()), 1)
        self.assertEqual(self.store.briefing_schedule(self.user_id).next_at,
                         datetime(2026, 1, 6, tzinfo=timezone.utc))
        self.service.briefing("off")
        self.assertEqual(self.store.briefing_schedule(self.user_id), BriefingSchedule(None, None))


@unittest.skipUnless(sys.argv[1:] == ["--local-concurrency"], "requires a disposable Unix-socket PostgreSQL cluster")
class ConcurrentClaimsCheck(unittest.TestCase):
    def test_second_connection_skips_the_held_claim(self):
        socket_path = Path(os.environ.get("JARVIS_TEST_PG_SOCKET", "."))
        if not socket_path.is_absolute() or not socket_path.resolve().is_relative_to("/tmp"):
            self.fail("Set JARVIS_TEST_PG_SOCKET to the disposable PostgreSQL socket directory under /tmp.")
        options = {
            "host": str(socket_path), "hostaddr": "", "dbname": "jarvis_test", "port": 5432,
            "user": "jarvis_runtime", "connect_timeout": 3,
            "options": "-c statement_timeout=2000 -c timezone=UTC",
        }
        user_id = 1 + uuid4().int % (2**52 - 2)
        with psycopg.connect(**options) as seed:
            seed.execute(
                """
                INSERT INTO jarvis.jobs (id, user_id, kind, reminder_text, scheduled_at, available_at)
                VALUES (%s, %s, 'reminder', 'isolated concurrent claim fixture', now(), now())
                """,
                (uuid4(), user_id),
            )
        with (psycopg.connect(**options) as first, psycopg.connect(**options) as second,
              first.transaction(force_rollback=True), second.transaction(force_rollback=True)):
            claim, _ = TransactionJobStore(first).claim_due(user_id, datetime.now(timezone.utc))
            self.assertIsNotNone(claim)
            # The first transaction still holds the row lock while the second executes.
            self.assertEqual(TransactionJobStore(second).claim_due(user_id, datetime.now(timezone.utc)), (None, 0))
            self.assertEqual(claim.attempts, 1)


if __name__ == "__main__":
    if sys.argv[1:] == ["--local-concurrency"]:
        if os.environ.get("PGSERVICE"):
            raise SystemExit("Unset PGSERVICE before the disposable local check.")
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(ConcurrentClaimsCheck)
        raise SystemExit(not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful())
    if sys.argv[1:] != ["--approved-development"] or not os.environ.get("JARVIS_DATABASE_URL"):
        raise SystemExit("Use --approved-development and an approved development runtime DSN.")
    unittest.main(argv=[sys.argv[0]], defaultTest="PostgresJobsChecks", verbosity=2)
