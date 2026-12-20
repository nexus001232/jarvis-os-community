"""The durable worker and its allowlisted job handlers."""

import asyncio
from datetime import timedelta
import json
import logging
from typing import Protocol

from .container_runtime import record_progress
from .jobs import EXECUTION_TIMEOUT, Failure, Job, JobKind, JobStore, utc_now, valid_reminder_text
from .presentation import DISPLAY_ZONE, format_time
from .tasks import StorageError, TaskService

LOGGER = logging.getLogger(__name__)
POLL_SECONDS = 5
MAX_RATE_LIMIT_DELAY = timedelta(days=1)


class Delivery(Protocol):
    async def send(self, user_id: int, text: str) -> None: ...


class DeliveryRejected(Exception):
    """The provider explicitly rejected the message."""


class DeliveryRateLimited(Exception):
    """The provider explicitly rejected the message and gave a retry interval."""

    def __init__(self, delay: timedelta):
        self.delay = delay


class InvalidPayload(Exception):
    pass


class BriefingExpired(Exception):
    pass


def log_event(event: str, job: Job | None = None, **fields) -> None:
    if job is not None:
        fields.update(job_id=str(job.id), kind=job.kind, attempt=job.attempts)
    LOGGER.info("%s", json.dumps({"event": event, "at": utc_now().isoformat(), **fields}))


class JobWorker:
    def __init__(self, store: JobStore, tasks: TaskService, delivery: Delivery, user_id: int,
                 *, clock=utc_now, timeout=EXECUTION_TIMEOUT):
        self.store = store
        self.tasks = tasks
        self.delivery = delivery
        self.user_id = user_id
        self.clock = clock
        self.timeout = timeout
        self.handlers = {
            JobKind.REMINDER: self._reminder,
            JobKind.MORNING_BRIEFING: self._briefing,
        }

    def _reminder(self, job: Job) -> str:
        if not valid_reminder_text(job.reminder_text):
            raise InvalidPayload
        return f"Reminder\n{job.reminder_text}"

    def _briefing(self, job: Job) -> str:
        if job.reminder_text is not None:
            raise InvalidPayload
        now = self.clock()
        today = now.astimezone(DISPLAY_ZONE).date()
        if job.scheduled_at.astimezone(DISPLAY_ZONE).date() != today:
            raise BriefingExpired
        tasks = self.tasks.list()
        open_tasks = [task for task in tasks if task.completed_at is None]
        due = sum(task.due_at is not None and task.due_at <= now for task in open_tasks)
        lines = [f"Morning briefing · {today}", f"Open tasks: {len(open_tasks)} · Due now: {due}"]
        for task in open_tasks[:5]:
            suffix = f" (due {format_time(task.due_at)})" if task.due_at else ""
            lines.append(f"• {task.title}{suffix}")
        if len(open_tasks) > 5:
            lines.append("Use /tasks to see all open tasks.")
        return "\n".join(lines)

    async def run_once(self) -> bool:
        job, expired_count = self.store.claim_due(self.user_id, self.clock())
        if expired_count:
            log_event("expired_leases_processed", count=expired_count)
        if job is None:
            return False
        log_event("job_claimed", job)
        await self._execute(job)
        return True

    async def _execute(self, job: Job) -> None:
        retry_delay = timedelta(seconds=30 * job.attempts)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + self.timeout
        try:
            handler = self.handlers.get(job.kind)
            if handler is None or job.user_id != self.user_id:
                raise InvalidPayload
            message = handler(job)
        except InvalidPayload:
            self._finish(job, Failure.INVALID_PAYLOAD)
            return
        except BriefingExpired:
            self._finish(job, Failure.BRIEFING_EXPIRED)
            return
        except TimeoutError:
            self._finish(job, Failure.EXECUTION_TIMEOUT, retry_in=retry_delay)
            return
        except Exception:
            self._finish(job, Failure.HANDLER_ERROR, retry_in=retry_delay)
            return

        if loop.time() >= deadline:
            self._finish(job, Failure.EXECUTION_TIMEOUT, retry_in=retry_delay)
            return
        if not self.store.begin_delivery(job):
            log_event("job_lease_lost", job)
            return
        if loop.time() >= deadline:
            # This attempt has a committed marker. In this branch delivery never ran.
            self._finish(job, Failure.EXECUTION_TIMEOUT, retry_in=retry_delay)
            return

        try:
            async with asyncio.timeout_at(deadline):
                await self.delivery.send(self.user_id, message)
        except DeliveryRateLimited as error:
            delay = max(retry_delay, error.delay)
            self._finish(
                job, Failure.RATE_LIMITED, retry_in=delay if delay <= MAX_RATE_LIMIT_DELAY else None
            )
        except DeliveryRejected:
            self._finish(job, Failure.DELIVERY_REJECTED)
        except Exception:
            # A timeout or transport error may occur after the provider accepts the send.
            self._finish(job, Failure.DELIVERY_UNCERTAIN)
        else:
            self._finish(job)

    def _finish(self, job: Job, failure: Failure | None = None, *,
                retry_in: timedelta | None = None) -> None:
        state = self.store.finish(job, failure, retry_in=retry_in)
        log_event("job_outcome" if state else "job_lease_lost", job, state=state, failure=failure)

    async def run(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                worked = await self.run_once()
                record_progress()
                if worked:
                    await asyncio.sleep(0)
                    continue
            except StorageError:
                log_event("worker_database_error")
            try:
                await asyncio.wait_for(stop.wait(), timeout=POLL_SECONDS)
            except TimeoutError:
                pass
