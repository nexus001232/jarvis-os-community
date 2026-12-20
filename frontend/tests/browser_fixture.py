"""Serve the real Control Center HTTP API with synthetic memory-only stores."""

from dataclasses import replace
from datetime import datetime, timezone
import os
from pathlib import Path
from uuid import UUID

from jarvis_os.api import DashboardAPI, DashboardServer, Session
from jarvis_os.executions import FilesystemExecutionStore, SimulatedExecutionStore
from jarvis_os.jobs import BriefingSchedule, Failure, Job, JobKind, JobService, JobState
from jarvis_os.tasks import Task, TaskCompleted, TaskNotFound, TaskService

NOW = datetime(2026, 12, 5, 1, tzinfo=timezone.utc)
USER = 42
KEY = "a" * 64  # Public test fixture value.


class MemoryStore:
    def __init__(self):
        self.tasks = {}
        self.add(UUID(int=1), "QA baseline task", NOW)
        self.complete(self.add(UUID(int=2), "QA completed task", None).id)
        self.jobs = {}
        for index, (state, error) in enumerate((
            (JobState.QUEUED, None), (JobState.RUNNING, None),
            (JobState.COMPLETED, None), (JobState.CANCELED, None),
            (JobState.FAILED, Failure.HANDLER_ERROR),
            (JobState.FAILED, Failure.DELIVERY_UNCERTAIN),
        ), start=3):
            job_id = UUID(int=index << 96)
            self.jobs[job_id] = Job(
                job_id, USER, JobKind.REMINDER, state, NOW, int(state != JobState.QUEUED), error,
                reminder_text=f"QA {state} reminder",
            )
        self.schedule = BriefingSchedule(None, None)

    def list(self):
        return list(self.tasks.values())

    def add(self, task_id, title, due_at):
        task = Task(task_id, title, NOW, due_at, None)
        self.tasks[task_id] = task
        return task

    def task(self, task_id):
        try:
            return self.tasks[task_id]
        except KeyError:
            raise TaskNotFound("Task not found.") from None

    def complete(self, task_id):
        task = self.task(task_id)
        self.tasks[task_id] = replace(task, completed_at=task.completed_at or NOW)
        return self.tasks[task_id]

    def reschedule(self, task_id, due_at):
        task = self.task(task_id)
        if task.completed_at:
            raise TaskCompleted("A completed task cannot be rescheduled.")
        self.tasks[task_id] = replace(task, due_at=due_at)
        return self.tasks[task_id]

    def list_jobs(self, user_id, *, reminders_only):
        return [job for job in self.jobs.copy().values() if job.user_id == user_id and (
            not reminders_only or job.state in (JobState.QUEUED, JobState.RUNNING)
        )][:20]

    def enqueue_reminder(self, job, *, allow_create):
        if not allow_create:
            return None
        self.jobs[job.id] = job
        return job

    def cancel_reminder(self, user_id, job_id):
        job = self.jobs.get(job_id)
        if not job or job.user_id != user_id or job.state != JobState.QUEUED:
            return False
        self.jobs[job_id] = replace(job, state=JobState.CANCELED)
        return True

    def briefing_schedule(self, user_id):
        assert user_id == USER
        return self.schedule

    def set_briefing(self, user_id, schedule):
        assert user_id == USER
        self.schedule = schedule
        return schedule

    def last_successful_completion(self, user_id):
        assert user_id == USER
        return NOW


class DemoAPI(DashboardAPI):
    def read(self, path: str):
        result = super().read(path)
        if path == "/session":
            result["synthetic"] = True
        return result


if __name__ == "__main__":
    store = MemoryStore()
    execution_dir = os.environ.get("JARVIS_EXECUTION_DIR", "").strip()
    executions = FilesystemExecutionStore(Path(execution_dir)) if execution_dir else SimulatedExecutionStore()
    api = DemoAPI(TaskService(store), JobService(store, USER, clock=lambda: NOW), Session(KEY), executions=executions)
    with DashboardServer(api) as server:
        print("JARVIS synthetic fixture ready", flush=True)
        server.serve_forever()
