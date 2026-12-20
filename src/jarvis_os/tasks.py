"""Task rules and the storage operations required by the task service."""

from dataclasses import dataclass
from datetime import datetime, timezone
import re
from typing import Protocol
from uuid import UUID, uuid4


class TaskError(ValueError):
    """Invalid task input or state."""


class TaskNotFound(TaskError):
    """The requested task ID does not exist."""


class TaskCompleted(TaskError):
    """A completed task cannot be rescheduled."""


class StorageError(RuntimeError):
    """The task store could not finish the operation."""


@dataclass(frozen=True)
class Task:
    id: UUID
    title: str
    created_at: datetime
    due_at: datetime | None
    completed_at: datetime | None


class TaskStore(Protocol):
    def add(self, task_id: UUID, title: str, due_at: datetime | None) -> Task: ...
    def list(self) -> list[Task]: ...
    def complete(self, task_id: UUID) -> Task: ...
    def reschedule(self, task_id: UUID, due_at: datetime) -> Task: ...


def parse_due_at(value: str) -> datetime:
    if not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}"
        r"(?::[0-9]{2}(?:\.[0-9]{1,6})?)?(?:Z|[+-][0-9]{2}:[0-5][0-9])",
        value,
    ):
        raise TaskError("Use an ISO date and time with an explicit offset or Z.")
    try:
        return datetime.fromisoformat(value).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise TaskError("Enter a valid ISO date and time.") from None


def parse_task_id(value: str) -> UUID:
    try:
        return UUID(value)
    except ValueError:
        raise TaskError("Enter a valid task UUID.") from None


class TaskService:
    def __init__(self, store: TaskStore):
        self.store = store

    def add(self, title: str, due_at: str | None = None) -> Task:
        title = title.strip()
        if not 1 <= len(title) <= 200 or not title.isprintable():
            raise TaskError("Enter a title of 1–200 printable characters.")
        due = parse_due_at(due_at) if due_at is not None else None
        return self.store.add(uuid4(), title, due)

    def list(self) -> list[Task]:
        return self.store.list()

    def complete(self, task_id: str) -> Task:
        return self.store.complete(parse_task_id(task_id))

    def reschedule(self, task_id: str, due_at: str) -> Task:
        return self.store.reschedule(parse_task_id(task_id), parse_due_at(due_at))
