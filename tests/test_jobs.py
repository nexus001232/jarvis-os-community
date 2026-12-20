import asyncio
from dataclasses import replace
from datetime import datetime, time, timedelta, timezone
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import AsyncMock, Mock
from uuid import UUID

from jarvis_os.jobs import (
    MAX_ATTEMPTS, BriefingSchedule, Failure, Job, JobError, JobKind, JobService, JobState,
    JobStore, job_key, next_briefing,
)
from jarvis_os.tasks import StorageError, Task, TaskService
from jarvis_os.worker import DeliveryRateLimited, DeliveryRejected, JobWorker

USER_ID = 12345
NOW = datetime(2026, 12, 1, 23, tzinfo=timezone.utc)
JOB_ID = UUID(int=11)
LEASE_TOKEN = UUID(int=12)
REMINDER = Job(
    JOB_ID, USER_ID, JobKind.REMINDER, JobState.RUNNING, NOW,
    attempts=1, reminder_text="Pick up the parcel", lease_token=LEASE_TOKEN,
)
BRIEFING = replace(REMINDER, kind=JobKind.MORNING_BRIEFING, reminder_text=None)


class JobServiceTests(TestCase):
    def setUp(self):
        self.store = Mock(spec=JobStore)
        self.service = JobService(self.store, USER_ID, clock=lambda: NOW)

    def test_reminder_normalizes_time_and_preserves_request_identity(self):
        request = job_key(USER_ID, JobKind.REMINDER, "42")
        self.service.remind("2026-12-02T08:15:00+08:00", " Pick up the parcel ", request_id=request)
        job, = self.store.enqueue_reminder.call_args.args
        self.assertEqual(job, Job(
            request, USER_ID, JobKind.REMINDER, JobState.QUEUED,
            datetime(2026, 12, 2, 0, 15, tzinfo=timezone.utc),
            reminder_text="Pick up the parcel",
        ))
        self.assertEqual(request, job_key(USER_ID, JobKind.REMINDER, "42"))
        self.assertNotEqual(request, job_key(USER_ID + 1, JobKind.REMINDER, "42"))

    def test_reminder_rejects_missing_timezone_past_invalid_date_and_bad_payload(self):
        for timestamp, text in [
            ("2026-12-02T07:01", "title"),
            ("2026-12-01T23:00Z", "title"),
            ("2027-02-29T07:01Z", "title"),
            ("9999-12-31T23:59Z", "title"),
            ("2026-12-02T07:01Z", ""),
            ("2026-12-02T07:01Z", "two\nlines"),
            ("2026-12-02T07:01Z", "a" * 501),
        ]:
            with self.subTest(timestamp=timestamp), self.assertRaises(JobError):
                self.service.remind(timestamp, text)
        self.store.enqueue_reminder.assert_not_called()

    def test_late_replay_only_looks_up_the_existing_reminder(self):
        self.service.remind("2026-12-01T22:00Z", "Pick up the parcel", request_id=JOB_ID)
        self.assertEqual(self.store.enqueue_reminder.call_args.args[0].id, JOB_ID)
        self.assertEqual(self.store.enqueue_reminder.call_args.kwargs, {"allow_create": False})

    def test_briefing_is_opt_in_and_configured_in_taipei(self):
        self.store.briefing_schedule.return_value = BriefingSchedule(None, None)
        self.assertEqual(self.service.briefing(), BriefingSchedule(None, None))
        self.service.briefing("08:00")
        self.store.set_briefing.assert_called_once_with(
            USER_ID, BriefingSchedule(time(8), datetime(2026, 12, 2, tzinfo=timezone.utc))
        )
        self.service.briefing("off")
        self.store.set_briefing.assert_called_with(USER_ID, BriefingSchedule(None, None))
        self.assertEqual(next_briefing(NOW, time(7)), NOW + timedelta(days=1))

    def test_invalid_briefing_time_and_reminder_uuid_do_not_reach_store(self):
        for value in ("", "24:00", "07:60", "7:00", "09:45:00"):
            with self.subTest(value=value), self.assertRaises(JobError):
                self.service.briefing(value)
        with self.assertRaises(JobError):
            self.service.cancel_reminder("wrong")
        self.assertEqual(self.store.mock_calls, [])

    def test_listing_and_cancellation_are_scoped_to_configured_user(self):
        self.service.list(reminders_only=True)
        self.service.cancel_reminder(str(JOB_ID))
        self.store.list_jobs.assert_called_once_with(USER_ID, reminders_only=True)
        self.store.cancel_reminder.assert_called_once_with(USER_ID, JOB_ID)


class WorkerTests(IsolatedAsyncioTestCase):
    def setUp(self):
        self.store = Mock(spec=JobStore)
        self.tasks = Mock(spec=TaskService)
        self.delivery = Mock(send=AsyncMock())
        self.store.claim_due.return_value = (REMINDER, 0)
        self.store.begin_delivery.return_value = True
        self.store.finish.return_value = JobState.COMPLETED
        self.worker = self.new_worker()

    def new_worker(self, **kwargs):
        return JobWorker(
            self.store, self.tasks, self.delivery, USER_ID, clock=lambda: NOW, **kwargs
        )

    async def test_reminder_only_sends_after_committed_delivery_marker(self):
        async def send(user_id, text):
            self.assertEqual((user_id, text), (USER_ID, "Reminder\nPick up the parcel"))
            self.store.begin_delivery.assert_called_once_with(REMINDER)
            self.store.finish.assert_not_called()

        self.delivery.send.side_effect = send
        self.assertTrue(await self.worker.run_once())
        self.store.finish.assert_called_once_with(REMINDER, None, retry_in=None)
        self.tasks.list.assert_not_called()

    async def test_restart_recovery_precedes_claim_and_busy_job_cannot_send_twice(self):
        self.store.claim_due.side_effect = ((REMINDER, 1), (REMINDER, 0), (None, 0))
        self.store.begin_delivery.side_effect = (True, False)
        await self.worker.run_once()
        await self.new_worker().run_once()
        self.assertFalse(await self.new_worker().run_once())
        self.assertEqual(self.store.claim_due.call_count, 3)
        self.store.claim_due.assert_called_with(USER_ID, NOW)
        self.delivery.send.assert_awaited_once()
        self.store.finish.assert_called_once()

    async def test_no_send_if_delivery_marker_commit_is_uncertain(self):
        self.store.begin_delivery.side_effect = StorageError("private data")
        with self.assertRaises(StorageError):
            await self.worker.run_once()
        self.delivery.send.assert_not_awaited()
        self.store.finish.assert_not_called()

    async def test_briefing_summarizes_open_tasks_and_formats_taipei_date(self):
        self.store.claim_due.return_value = (BRIEFING, 0)
        overdue = Task(UUID(int=1), "Read the chapter", NOW, NOW - timedelta(hours=1), None)
        open_tasks = [
            Task(UUID(int=n), f"Open task {n}", NOW, None, None) for n in range(2, 8)
        ]
        done = Task(UUID(int=8), "Completed task title", NOW, NOW, NOW)
        self.tasks.list.return_value = [overdue, *open_tasks, done]
        await self.worker.run_once()
        user_id, text = self.delivery.send.await_args.args
        self.assertEqual(user_id, USER_ID)
        self.assertIn("Morning briefing · 2026-12-02", text)
        self.assertIn("Open tasks: 7 · Due now: 1", text)
        self.assertIn("Read the chapter (due 2026-12-02T06:00:00+08:00)", text)
        self.assertIn("Use /tasks", text)
        self.assertNotIn(done.title, text)
        self.assertNotIn("Open task 6", text)

    async def test_stale_briefing_and_invalid_payload_fail_permanently(self):
        for job, failure in [
            (replace(BRIEFING, scheduled_at=NOW - timedelta(days=1)), Failure.BRIEFING_EXPIRED),
            (replace(REMINDER, reminder_text=None), Failure.INVALID_PAYLOAD),
            (replace(REMINDER, kind="unknown"), Failure.INVALID_PAYLOAD),
        ]:
            self.store.claim_due.return_value = (job, 0)
            await self.worker.run_once()
            self.store.finish.assert_called_with(job, failure, retry_in=None)
        self.store.begin_delivery.assert_not_called()
        self.delivery.send.assert_not_awaited()

    async def test_handler_failure_retries_without_exposing_exception(self):
        self.store.claim_due.return_value = (BRIEFING, 0)
        self.tasks.list.side_effect = StorageError("private credentials")
        self.store.finish.return_value = JobState.QUEUED
        with self.assertLogs("jarvis_os.worker", level="INFO") as logs:
            await self.worker.run_once()
        self.store.finish.assert_called_once_with(
            BRIEFING, Failure.HANDLER_ERROR, retry_in=timedelta(seconds=30)
        )
        self.delivery.send.assert_not_awaited()
        self.assertIn('"failure": "handler_error"', logs.output[-1])
        self.assertNotIn("private credentials", "\n".join(logs.output))

    async def test_timeout_before_delivery_retries(self):
        await self.new_worker(timeout=0).run_once()
        self.store.finish.assert_called_once_with(
            REMINDER, Failure.EXECUTION_TIMEOUT, retry_in=timedelta(seconds=30)
        )
        self.store.begin_delivery.assert_not_called()
        self.delivery.send.assert_not_awaited()

    async def test_delivery_timeout_is_uncertain_and_explicit_rejection_is_terminal(self):
        for exception, failure in [
            (TimeoutError("private URL"), Failure.DELIVERY_UNCERTAIN),
            (DeliveryRejected, Failure.DELIVERY_REJECTED),
        ]:
            self.delivery.send.side_effect = exception
            await self.worker.run_once()
            self.store.finish.assert_called_with(REMINDER, failure, retry_in=None)

    async def test_rate_limit_uses_provider_delay_and_attempt_backoff(self):
        last_attempt = replace(REMINDER, attempts=MAX_ATTEMPTS)
        self.store.claim_due.return_value = (last_attempt, 0)
        for seconds, expected in [(120, timedelta(seconds=120)), (1, timedelta(seconds=90)),
                                  (90000, None)]:
            self.delivery.send.side_effect = DeliveryRateLimited(timedelta(seconds=seconds))
            await self.worker.run_once()
            self.store.finish.assert_called_with(last_attempt, Failure.RATE_LIMITED, retry_in=expected)

    async def test_cancelled_worker_leaves_claim_for_recovery(self):
        self.delivery.send.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.worker.run_once()
        self.store.begin_delivery.assert_called_once_with(REMINDER)
        self.store.finish.assert_not_called()

    async def test_interruption_before_marker_never_calls_provider(self):
        self.store.begin_delivery.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.worker.run_once()
        self.delivery.send.assert_not_awaited()
        self.store.finish.assert_not_called()

    async def test_graceful_stop_finishes_inflight_send_without_another_claim(self):
        stop, entered = asyncio.Event(), asyncio.Event()

        async def deliver(*_):
            entered.set()
            await stop.wait()

        self.delivery.send.side_effect = deliver
        async with asyncio.TaskGroup() as group:
            group.create_task(self.worker.run(stop))
            await asyncio.wait_for(entered.wait(), 1)
            stop.set()
        self.store.claim_due.assert_called_once()
        self.store.finish.assert_called_once_with(REMINDER, None, retry_in=None)

    async def test_database_failure_does_not_touch_health_or_send(self):
        from unittest.mock import patch

        stop = asyncio.Event()

        def unavailable(*_):
            stop.set()
            raise StorageError("private database fixture")

        self.store.claim_due.side_effect = unavailable
        with (patch("jarvis_os.worker.record_progress") as heartbeat,
              self.assertLogs("jarvis_os.worker") as events):
            await self.worker.run(stop)
        heartbeat.assert_not_called()
        self.delivery.send.assert_not_awaited()
        self.assertIn("worker_database_error", events.output[0])
        self.assertNotIn("private database fixture", events.output[0])


class PostgresJobStoreTests(TestCase):
    def setUp(self):
        from contextlib import nullcontext
        from unittest.mock import patch

        from jarvis_os.postgres import PostgresJobStore

        self.cursor = Mock()
        self.store = PostgresJobStore(None)
        self.enterContext(patch.object(self.store, "_cursor", return_value=nullcontext(self.cursor)))

    def test_final_attempt_records_failure_instead_of_requeuing(self):
        self.cursor.fetchone.return_value = ("failed",)
        lease = replace(REMINDER, attempts=MAX_ATTEMPTS)
        state = self.store.finish(lease, Failure.RATE_LIMITED, retry_in=timedelta(seconds=60))
        _, params = self.cursor.execute.call_args.args
        self.assertEqual(params[0], JobState.FAILED)
        self.assertEqual(params[1], Failure.RATE_LIMITED)
        self.assertEqual(params[-3:], (JOB_ID, USER_ID, LEASE_TOKEN))
        self.assertEqual(state, JobState.FAILED)

    def test_stale_transition_returns_no_outcome(self):
        self.cursor.fetchone.return_value = None
        self.assertIsNone(self.store.finish(REMINDER))

    def test_uncertain_failure_cannot_be_requeued_even_with_a_delay(self):
        self.cursor.fetchone.return_value = (JobState.FAILED,)
        self.store.finish(REMINDER, Failure.DELIVERY_UNCERTAIN, retry_in=timedelta(seconds=1))
        self.assertEqual(self.cursor.execute.call_args.args[1][:2], (JobState.FAILED, Failure.DELIVERY_UNCERTAIN))

    def test_outcome_write_checks_persisted_uncertainty_and_keeps_normal_states(self):
        for failure, delay, expected in (
            (None, None, JobState.COMPLETED),
            (Failure.RATE_LIMITED, timedelta(seconds=30), JobState.QUEUED),
        ):
            with self.subTest(failure=failure):
                self.cursor.fetchone.return_value = (expected,)
                self.assertEqual(self.store.finish(REMINDER, failure, retry_in=delay), expected)
                query, params = self.cursor.execute.call_args.args
                self.assertIn("AND last_error IS DISTINCT FROM 'delivery_uncertain'", query)
                self.assertEqual(params[:2], (expected, failure))

    def test_repeated_cancellation_is_successful_only_for_a_canceled_reminder(self):
        self.cursor.rowcount = 0
        self.cursor.fetchone.side_effect = [(1,), None]
        self.assertTrue(self.store.cancel_reminder(USER_ID, JOB_ID))
        self.assertFalse(self.store.cancel_reminder(USER_ID, JOB_ID))
