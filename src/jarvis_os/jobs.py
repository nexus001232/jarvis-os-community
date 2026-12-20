"""Durable job records, scheduling rules, and the storage contract."""

from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from enum import StrEnum
import re
from typing import Protocol
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from .presentation import DISPLAY_ZONE
from .tasks import TaskError, parse_due_at

MAX_ATTEMPTS = 3
LEASE = timedelta(seconds=90)
EXECUTION_TIMEOUT = 30
LIST_LIMIT = 20


class JobError(ValueError):
    """Invalid job input or state."""


class JobKind(StrEnum):
    REMINDER = "reminder"
    MORNING_BRIEFING = "morning_briefing"


class JobState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"


class Failure(StrEnum):
    LEASE_EXPIRED = "lease_expired"
    HANDLER_ERROR = "handler_error"
    EXECUTION_TIMEOUT = "execution_timeout"
    INVALID_PAYLOAD = "invalid_payload"
    BRIEFING_EXPIRED = "briefing_expired"
    DELIVERY_REJECTED = "delivery_rejected"
    DELIVERY_UNCERTAIN = "delivery_uncertain"
    RATE_LIMITED = "rate_limited"


@dataclass(frozen=True)
class Job:
    id: UUID
    user_id: int
    kind: JobKind
    state: JobState
    scheduled_at: datetime
    attempts: int = 0
    last_error: Failure | None = None
    reminder_text: str | None = field(default=None, repr=False)
    lease_token: UUID | None = field(default=None, repr=False)

    @classmethod
    def from_row(cls, job_id, user_id, kind, state, scheduled_at, attempts,
                 last_error, reminder_text, lease_token):
        return cls(job_id, user_id, JobKind(kind), JobState(state), scheduled_at,
                   attempts, Failure(last_error) if last_error else None,
                   reminder_text, lease_token)


@dataclass(frozen=True)
class BriefingSchedule:
    local_time: time | None
    next_at: datetime | None


class JobStore(Protocol):
    def enqueue_reminder(self, job: Job, *, allow_create: bool = True) -> Job: ...
    def list_jobs(self, user_id: int, *, reminders_only: bool) -> list[Job]: ...
    def last_successful_completion(self, user_id: int) -> datetime | None: ...
    def cancel_reminder(self, user_id: int, job_id: UUID) -> bool: ...
    def briefing_schedule(self, user_id: int) -> BriefingSchedule: ...
    def set_briefing(self, user_id: int, schedule: BriefingSchedule) -> BriefingSchedule: ...
    def claim_due(self, user_id: int, now: datetime) -> tuple[Job | None, int]: ...
    def begin_delivery(self, job: Job) -> bool: ...
    def finish(self, job: Job, failure: Failure | None = None, *,
               retry_in: timedelta | None = None) -> JobState | None: ...


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def job_key(user_id: int, kind: JobKind, occurrence: str) -> UUID:
    return uuid5(NAMESPACE_URL, f"jarvis-os/jobs/{user_id}/{kind}/{occurrence}")


def briefing_at(day: date, local_time: time) -> datetime:
    return datetime.combine(day, local_time, DISPLAY_ZONE).astimezone(timezone.utc)


def next_briefing(now: datetime, local_time: time) -> datetime:
    day = now.astimezone(DISPLAY_ZONE).date()
    due = briefing_at(day, local_time)
    return due if due > now else briefing_at(day + timedelta(days=1), local_time)


def valid_reminder_text(value: str | None) -> bool:
    return isinstance(value, str) and 1 <= len(value) <= 500 and value.isprintable()


class JobService:
    """Job operations scoped to the single configured account."""

    def __init__(self, store: JobStore, user_id: int, *, clock=utc_now):
        if type(user_id) is not int or not 0 < user_id < 2**52:
            raise JobError("Set TELEGRAM_ALLOWED_USER_ID to your positive numeric Telegram user ID.")
        self.store = store
        self.user_id = user_id
        self.clock = clock

    def remind(self, timestamp: str, text: str, *, request_id: UUID | None = None) -> Job:
        try:
            scheduled_at = parse_due_at(timestamp)
        except TaskError as error:
            raise JobError(str(error)) from None
        allow_create = scheduled_at > self.clock()
        if not allow_create and request_id is None:
            raise JobError("Choose a reminder time in the future.")
        # Ensure the date can also be rendered in the local display timezone.
        try:
            scheduled_at.astimezone(DISPLAY_ZONE)
        except (ValueError, OverflowError):
            raise JobError("Choose a reminder time within the supported date range.") from None
        text = text.strip()
        if not valid_reminder_text(text):
            raise JobError("Enter a reminder of 1–500 printable characters.")
        return self.store.enqueue_reminder(
            Job(request_id or uuid4(), self.user_id, JobKind.REMINDER, JobState.QUEUED,
                scheduled_at, reminder_text=text),
            allow_create=allow_create,
        )

    def list(self, *, reminders_only: bool = False) -> list[Job]:
        return self.store.list_jobs(self.user_id, reminders_only=reminders_only)

    def last_successful_completion(self) -> datetime | None:
        return self.store.last_successful_completion(self.user_id)

    def cancel_reminder(self, value: str) -> bool:
        try:
            job_id = UUID(value)
        except ValueError:
            raise JobError("Enter a valid reminder UUID.") from None
        return self.store.cancel_reminder(self.user_id, job_id)

    def briefing(self, value: str | None = None) -> BriefingSchedule:
        if value is None:
            return self.store.briefing_schedule(self.user_id)
        if value == "off":
            return self.store.set_briefing(self.user_id, BriefingSchedule(None, None))
        if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
            raise JobError("Use a briefing time in 24-hour HH:MM format, or off.")
        local_time = time.fromisoformat(value)
        return self.store.set_briefing(
            self.user_id, BriefingSchedule(local_time, next_briefing(self.clock(), local_time))
        )
