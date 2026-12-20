from datetime import datetime, timezone
from http.client import HTTPResponse
from io import BytesIO
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from uuid import UUID

from jarvis_os.api import COOKIE, DASHBOARD_ORIGIN, DashboardAPI, DashboardHandler, Session
from jarvis_os.jobs import BriefingSchedule, Failure, Job, JobKind, JobService, JobState
from jarvis_os.tasks import StorageError, Task, TaskCompleted, TaskNotFound, TaskService

KEY = "a" * 64  # Synthetic fixture, with no external credentials.
NOW = datetime(2026, 12, 5, 1, tzinfo=timezone.utc)
ITEM = UUID(int=1)


class DashboardHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tasks = Mock()
        cls.jobs = Mock()
        cls.api = DashboardAPI(TaskService(cls.tasks), JobService(cls.jobs, 42, clock=lambda: NOW), Session(KEY))
        cls.server = SimpleNamespace(api=cls.api, server_port=8765)

    def setUp(self):
        self.api.session = Session(KEY)
        self.tasks.reset_mock(side_effect=True, return_value=True)
        self.jobs.reset_mock(side_effect=True, return_value=True)
        self.tasks.list.return_value = []
        self.tasks.add.side_effect = lambda task_id, title, due: Task(task_id, title, NOW, due, None)
        self.jobs.list_jobs.return_value = []
        self.jobs.briefing_schedule.return_value = BriefingSchedule(None, None)
        self.jobs.set_briefing.side_effect = lambda _user, schedule: schedule
        self.jobs.last_successful_completion.return_value = NOW
        self.jobs.enqueue_reminder.side_effect = lambda job, **_options: job
        self.jobs.cancel_reminder.return_value = True

    def request(self, path, *, method="GET", body=None, cookie=None, headers=None):
        payload = json.dumps(body).encode() if body is not None else b""
        options = {"Host": "127.0.0.1:8765", "X-Jarvis-Request": "1", "Content-Length": str(len(payload))}
        if method == "POST":
            options.update({"Origin": DASHBOARD_ORIGIN, "Content-Type": "application/json"})
        if cookie:
            options["Cookie"] = cookie
        options.update(headers or {})
        head = "\r\n".join([f"{method} {path} HTTP/1.1", *(f"{k}: {v}" for k, v in options.items()), "", ""])
        output = BytesIO()
        transport = SimpleNamespace(makefile=lambda *_: BytesIO(head.encode() + payload), sendall=output.write)
        DashboardHandler(transport, ("127.0.0.1", 0), self.server)
        response = HTTPResponse(SimpleNamespace(makefile=lambda *_: BytesIO(output.getvalue())))
        response.begin()
        return response.status, json.loads(response.read()), dict(response.getheaders())

    def login(self):
        status, body, headers = self.request("/session/login", method="POST", body={"key": KEY})
        self.assertEqual((status, body), (200, {"authenticated": True}))
        cookie = headers["Set-Cookie"]
        for attribute in ("HttpOnly", "SameSite=Strict", "Path=/api", "Max-Age=28800"):
            self.assertIn(attribute, cookie)
        self.assertNotIn(KEY, cookie)
        return cookie.split(";", 1)[0]

    def test_all_resources_require_authentication(self):
        for path in ("/session", "/tasks", "/jobs", "/reminders", "/briefing", "/health", "/missing"):
            with self.subTest(path=path):
                self.assertEqual(self.request(path)[0], 401)
        for path in ("/tasks", "/tasks/complete", "/tasks/reschedule", "/reminders",
                     "/reminders/cancel", "/briefing", "/session/logout"):
            with self.subTest(path=path):
                self.assertEqual(self.request(path, method="POST", body={})[0], 401)
        self.assertEqual(self.tasks.mock_calls + self.jobs.mock_calls, [])

    def test_login_rejects_bad_key_and_rotates_session(self):
        for key in ("界" * 64, "b" * 64):
            self.assertEqual(self.request("/session/login", method="POST", body={"key": key})[0], 401)
        first = self.login()
        second = self.login()
        self.assertNotEqual(first, second)
        self.assertEqual(self.request("/session", cookie=first)[0], 401)
        status, _, headers = self.request("/session", cookie=second)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")

    def test_logout_revokes_session_and_expiration_is_enforced(self):
        with patch("jarvis_os.api.monotonic", return_value=0):
            expired = self.login()
        with patch("jarvis_os.api.monotonic", return_value=8 * 3600):
            self.assertEqual(self.request("/session", cookie=expired)[0], 401)
        cookie = self.login()
        status, _, headers = self.request("/session/logout", method="POST", body={}, cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn(f"{COOKIE}=;", headers["Set-Cookie"])
        self.assertEqual(self.request("/session", cookie=cookie)[0], 401)

    def test_host_origin_and_context_guards_run_before_writes(self):
        cookie = self.login()
        for headers in ({"Origin": "http://127.0.0.1:3001"}, {"Origin": "null"},
                        {"Host": "other.site"}, {"X-Jarvis-Request": ""}):
            with self.subTest(headers=headers):
                self.assertEqual(self.request("/tasks", method="POST", body={"title": "Private"},
                                              cookie=cookie, headers=headers)[0], 403)
        self.assertEqual(self.request("/session/login", method="POST", body={"key": KEY},
                                      headers={"Origin": "https://other.site"})[0], 403)
        self.tasks.add.assert_not_called()

    def test_task_validation_and_state_conflicts(self):
        cookie = self.login()
        for data in ({"title": True}, {"title": "   "}, {"title": "A", "user_id": 45},
                     {"title": "A", "due_at": "2026-12-05T12:00"}):
            self.assertEqual(self.request("/tasks", method="POST", body=data, cookie=cookie)[0], 400)
        self.tasks.add.assert_not_called()
        status, body, _ = self.request("/tasks", method="POST", cookie=cookie,
                                       body={"title": "  Review  ", "due_at": "2026-12-05T12:00+08:00"})
        self.assertEqual((status, body["title"], body["due_at"]), (201, "Review", "2026-12-05T04:00:00+00:00"))
        self.tasks.complete.side_effect = TaskNotFound("Task not found.")
        self.tasks.reschedule.side_effect = TaskCompleted("A completed task cannot be rescheduled.")
        self.assertEqual(self.request("/tasks/complete", method="POST", body={"id": str(ITEM)}, cookie=cookie)[0], 404)
        self.assertEqual(self.request("/tasks/reschedule", method="POST", cookie=cookie,
                                      body={"id": str(ITEM), "due_at": "2026-12-06T10:00+08:00"})[0], 409)

    def test_jobs_are_scoped_and_omit_private_worker_fields(self):
        cookie = self.login()
        failed = Job(ITEM, 42, JobKind.REMINDER, JobState.FAILED, NOW, 1, Failure.DELIVERY_UNCERTAIN,
                     reminder_text="Private message", lease_token=ITEM)
        self.jobs.list_jobs.return_value = [failed]
        status, jobs, _ = self.request("/jobs", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertEqual(jobs[0]["last_error"], "delivery_uncertain")
        self.assertEqual(set(jobs[0]), {"id", "kind", "state", "scheduled_at", "attempts", "last_error"})
        self.jobs.list_jobs.assert_called_once_with(42, reminders_only=False)
        self.assertEqual(self.request("/jobs", method="POST", body={}, cookie=cookie)[0], 404)
        self.assertEqual(self.request("/health", cookie=cookie)[1]["last_successful_job_at"], NOW.isoformat())
        self.jobs.last_successful_completion.assert_called_once_with(42)

    def test_health_distinguishes_an_unavailable_database_from_an_unavailable_api(self):
        cookie = self.login()
        self.jobs.last_successful_completion.side_effect = StorageError("sensitive-diagnostic-fixture")
        status, health, _ = self.request("/health", cookie=cookie)
        self.assertEqual((status, health), (200, {"database": "unavailable", "last_successful_job_at": None}))

    def test_valid_unicode_lengths_use_domain_character_limits(self):
        cookie = self.login()
        for path, key, limit, extra in (
            ("/tasks", "title", 200, {}),
            ("/reminders", "text", 500, {"scheduled_at": "2026-12-05T12:00+08:00"}),
        ):
            for length, expected in ((limit, 201), (limit + 1, 400)):
                body = {**extra, key: "😀" * length}
                self.assertEqual(self.request(path, method="POST", body=body, cookie=cookie)[0], expected)

    def test_reminder_and_briefing_reuse_taipei_rules(self):
        cookie = self.login()
        due = {"scheduled_at": "2026-12-05T12:00+08:00", "text": "  Reminder  "}
        status, reminder, _ = self.request("/reminders", method="POST", body=due, cookie=cookie)
        self.assertEqual((status, reminder["text"], reminder["scheduled_at"]), (201, "Reminder", "2026-12-05T04:00:00+00:00"))
        self.assertEqual(self.jobs.enqueue_reminder.call_args.args[0].user_id, 42)
        self.assertEqual(self.request("/reminders", method="POST", body={**due, "scheduled_at": "2026-12-05T08:00+08:00"}, cookie=cookie)[0], 400)
        self.assertEqual(self.request("/reminders/cancel", method="POST", body={"id": str(ITEM)}, cookie=cookie)[0], 200)
        self.jobs.cancel_reminder.assert_called_once_with(42, ITEM)
        for value, expected in (("08:30", "2026-12-06T00:30:00+00:00"), ("off", None)):
            status, schedule, _ = self.request("/briefing", method="POST", body={"value": value}, cookie=cookie)
            self.assertEqual((status, schedule["next_at"]), (200, expected))
        self.assertEqual(self.request("/briefing", method="POST", body={"value": "24:00"}, cookie=cookie)[0], 400)

    def test_transport_limits_and_sanitizes_storage_errors(self):
        cookie = self.login()
        self.assertEqual(self.request("/tasks", method="POST", body={"title": "a"}, cookie=cookie,
                                      headers={"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.request("/tasks", method="POST", body={"title": "x" * 8192}, cookie=cookie)[0], 413)
        self.tasks.list.side_effect = StorageError("sensitive-diagnostic-fixture")
        status, body, _ = self.request("/tasks", cookie=cookie)
        self.assertEqual(status, 503)
        self.assertNotIn("sensitive-diagnostic-fixture", body["error"])


    def test_truncated_body_and_ambiguous_cookie_cannot_write(self):
        cookie = self.login()
        self.assertEqual(self.request("/tasks", method="POST", body={"title": "Fixture"}, cookie=cookie,
                                      headers={"Content-Length": "500"})[0], 400)
        for separator in ("; ", " ", ", "):
            self.assertEqual(self.request("/tasks", method="POST", body={"title": "Fixture"},
                                          cookie=COOKIE + "=" + "b" * 64 + separator + cookie)[0], 401)
        self.tasks.add.assert_not_called()
