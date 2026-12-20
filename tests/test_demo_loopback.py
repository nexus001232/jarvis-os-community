"""Reproducible synthetic Control Center walkthrough and launcher safety checks."""

from http.client import HTTPConnection
import importlib.util
import json
from pathlib import Path
import tempfile
from threading import Thread
import unittest

ROOT = Path(__file__).resolve().parents[1]


def _load_module(name: str, relative_path: str):
    path = ROOT / relative_path
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


fixture = _load_module("community_browser_fixture", "frontend/tests/browser_fixture.py")
launcher = _load_module("community_run_demo", "scripts/run_demo.py")

from jarvis_os.api import COOKIE, DASHBOARD_ORIGIN, HOST, DashboardServer, Session
from jarvis_os.jobs import JobService
from jarvis_os.tasks import TaskService


class ControlCenterLoopbackDemo(unittest.TestCase):
    def setUp(self):
        store = fixture.MemoryStore()
        api = fixture.DemoAPI(
            TaskService(store),
            JobService(store, fixture.USER, clock=lambda: fixture.NOW),
            Session(fixture.KEY),
        )
        self.server = DashboardServer(api, port=0)
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02})
        self.thread.start()
        self.addCleanup(self.stop_server)

    def stop_server(self):
        self.server.shutdown()
        self.thread.join(timeout=5)
        self.server.server_close()
        self.assertFalse(self.thread.is_alive(), "Synthetic API did not shut down")

    def request(self, path, *, expected=200, body=None, cookie=None, origin=DASHBOARD_ORIGIN):
        connection = HTTPConnection(HOST, self.server.server_port, timeout=5)
        headers = {"X-Jarvis-Request": "1"}
        if cookie:
            headers["Cookie"] = cookie
        if body is not None:
            headers.update({"Origin": origin, "Content-Type": "application/json"})
        try:
            connection.request(
                "POST" if body is not None else "GET",
                path,
                body=json.dumps(body) if body is not None else None,
                headers=headers,
            )
            response = connection.getresponse()
            status = response.status
            payload = json.loads(response.read())
            response_headers = dict(response.getheaders())
        finally:
            connection.close()
        self.assertEqual(status, expected, f"{path}: unexpected HTTP status")
        self.assertEqual(response_headers.get("Cache-Control"), "no-store")
        return payload, response_headers

    def login(self):
        body, headers = self.request("/session/login", body={"key": fixture.KEY})
        self.assertEqual(body, {"authenticated": True})
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertIn("SameSite=Strict", headers["Set-Cookie"])
        cookie = headers["Set-Cookie"].split(";", 1)[0]
        self.assertTrue(cookie.startswith(COOKIE + "="))
        return cookie

    def test_01_access_control_and_session_revocation(self):
        self.request("/tasks", expected=401)
        self.request("/session/login", expected=401, body={"key": "b" * 64})
        old_cookie = self.login()
        cookie = self.login()
        self.request("/tasks", expected=401, cookie=old_cookie)
        self.request(
            "/tasks",
            expected=403,
            body={"title": "Rejected request"},
            cookie=cookie,
            origin="http://untrusted.invalid",
        )
        body, _ = self.request("/tasks", cookie=cookie)
        self.assertNotIn("Rejected request", [task["title"] for task in body])
        self.request("/session/logout", body={}, cookie=cookie)
        self.request("/tasks", expected=401, cookie=cookie)

    def test_02_create_reschedule_complete_and_read_task(self):
        cookie = self.login()
        self.request("/tasks", expected=400, body={"title": "  "}, cookie=cookie)
        task, _ = self.request(
            "/tasks",
            expected=201,
            cookie=cookie,
            body={"title": "Synthetic portfolio review", "due_at": "2026-12-06T13:30:00+08:00"},
        )
        self.assertEqual(task["due_at"], "2026-12-06T05:30:00+00:00")
        self.assertIsNone(task["completed_at"])
        task_id = task["id"]
        task, _ = self.request(
            "/tasks/reschedule",
            cookie=cookie,
            body={"id": task_id, "due_at": "2026-12-07T14:15:00+08:00"},
        )
        self.assertEqual(task["due_at"], "2026-12-07T06:15:00+00:00")
        task, _ = self.request("/tasks/complete", cookie=cookie, body={"id": task_id})
        self.assertIsNotNone(task["completed_at"])
        self.request(
            "/tasks/reschedule",
            expected=409,
            cookie=cookie,
            body={"id": task_id, "due_at": "2026-12-08T14:15:00+08:00"},
        )
        tasks, _ = self.request("/tasks", cookie=cookie)
        self.assertEqual([item for item in tasks if item["id"] == task_id], [task])

    def test_03_schedule_cancel_and_inspect_job_outcomes(self):
        cookie = self.login()
        self.request(
            "/reminders",
            expected=400,
            cookie=cookie,
            body={"scheduled_at": "2026-12-04T00:00:00Z", "text": "Past reminder"},
        )
        reminder, _ = self.request(
            "/reminders",
            expected=201,
            cookie=cookie,
            body={"scheduled_at": "2026-12-06T05:30:00Z", "text": "Synthetic follow-up"},
        )
        self.assertEqual(reminder["state"], "queued")
        reminder_id = reminder["id"]
        reminders, _ = self.request("/reminders", cookie=cookie)
        self.assertIn(reminder_id, [item["id"] for item in reminders])
        self.request("/reminders/cancel", cookie=cookie, body={"id": reminder_id})
        jobs, _ = self.request("/jobs", cookie=cookie)
        running_id = next(item["id"] for item in jobs if item["state"] == "running")
        self.request("/reminders/cancel", expected=409, cookie=cookie, body={"id": running_id})
        self.assertEqual(next(item["state"] for item in jobs if item["id"] == reminder_id), "canceled")
        self.assertTrue(any(item["last_error"] == "delivery_uncertain" for item in jobs))
        self.assertTrue(all("text" not in item and "lease_token" not in item for item in jobs))

    def test_04_set_read_and_disable_daily_briefing(self):
        cookie = self.login()
        self.request("/briefing", expected=400, cookie=cookie, body={"value": "25:00"})
        schedule, _ = self.request("/briefing", cookie=cookie, body={"value": "07:00"})
        # Fixture clock is 09:00 Taipei on December 5; next occurrence is the next day.
        self.assertEqual(schedule, {"local_time": "07:00", "next_at": "2026-12-05T23:00:00+00:00"})
        saved, _ = self.request("/briefing", cookie=cookie)
        self.assertEqual(saved, schedule)
        disabled, _ = self.request("/briefing", cookie=cookie, body={"value": "off"})
        self.assertEqual(disabled, {"local_time": None, "next_at": None})
        saved, _ = self.request("/briefing", cookie=cookie)
        self.assertEqual(saved, disabled)

    def test_05_synthetic_flag_and_launcher_sanitizes_environment(self):
        cookie = self.login()
        session, _ = self.request("/session", cookie=cookie)
        self.assertEqual(session, {"authenticated": True, "synthetic": True})

        env = launcher.sanitized_frontend_env(
            {
                "PATH": "/usr/bin",
                "HOME": "/tmp/demo",
                "LANG": "C.UTF-8",
                "JARVIS_DATABASE_URL": "postgresql://example.invalid/db",
                "JARVIS_DASHBOARD_KEY": "secret-key",
                "PGPASSWORD": "secret-password",
                "TELEGRAM_BOT_TOKEN": "secret-token",
                "NODE_OPTIONS": "--inspect",
            }
        )
        self.assertEqual(
            env,
            {
                "PATH": "/usr/bin",
                "HOME": "/tmp/demo",
                "LANG": "C.UTF-8",
                "NEXT_TELEMETRY_DISABLED": "1",
            },
        )

        with tempfile.TemporaryDirectory() as tmp:
            front = Path(tmp) / "frontend"
            front.mkdir()
            launcher.check_dotenv(front)
            (front / ".env.local").write_text("DEMO=1\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "dotenv"):
                launcher.check_dotenv(front)


if __name__ == "__main__":
    unittest.main(verbosity=2)
