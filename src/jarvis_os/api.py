"""Authenticated loopback HTTP interface for the Control Center."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import signal
import sys
from threading import BoundedSemaphore, Lock
from time import monotonic

from .config import Settings
from .executions import ExecutionStore, FilesystemExecutionStore
from .jobs import Job, JobError, JobService
from .postgres import PostgresJobStore, PostgresTaskStore
from .tasks import StorageError, Task, TaskCompleted, TaskError, TaskNotFound, TaskService

HOST = "127.0.0.1"
PORT = 8765
DASHBOARD_ORIGIN = "http://127.0.0.1:3000"
COOKIE = "jarvis_dashboard_session"
SESSION_SECONDS = 8 * 60 * 60
MAX_BODY_BYTES = 8192


class APIError(Exception):
    def __init__(self, status: int, message: str):
        self.status = status
        self.message = message


class Session:
    """One revocable session, held only in the API process."""

    def __init__(self, access_key: str):
        self._access_key = access_key.encode()
        self._token = ""
        self._expires = 0.0
        self._lock = Lock()

    def login(self, key: str) -> str:
        if not secrets.compare_digest(key.encode(), self._access_key):
            raise APIError(401, "Access key was rejected.")
        with self._lock:
            self._token = secrets.token_hex(32)
            self._expires = monotonic() + SESSION_SECONDS
            return self._token

    def valid(self, token: str) -> bool:
        with self._lock:
            return self._matches(token)

    def logout(self, token: str) -> None:
        with self._lock:
            if self._matches(token):
                self._token, self._expires = "", 0.0

    def _matches(self, token: str) -> bool:
        return (
            bool(re.fullmatch(r"[0-9a-f]{64}", token))
            and monotonic() < self._expires
            and secrets.compare_digest(token, self._token)
        )


def timestamp(value):
    return value.isoformat() if value is not None else None


def task_view(task: Task) -> dict:
    return {
        "id": str(task.id), "title": task.title, "created_at": timestamp(task.created_at),
        "due_at": timestamp(task.due_at), "completed_at": timestamp(task.completed_at),
    }


def job_view(job: Job, *, include_text: bool = False) -> dict:
    view = {
        "id": str(job.id), "kind": job.kind, "state": job.state,
        "scheduled_at": timestamp(job.scheduled_at), "attempts": job.attempts,
        "last_error": job.last_error,
    }
    if include_text:
        view["text"] = job.reminder_text
    return view


class DashboardAPI:
    def __init__(
        self,
        tasks: TaskService,
        jobs: JobService,
        session: Session,
        executions: ExecutionStore | None = None,
    ):
        self.tasks = tasks
        self.jobs = jobs
        self.session = session
        if executions is not None:
            self.executions = executions
        else:
            env_dir = os.environ.get("JARVIS_EXECUTION_DIR", "").strip()
            self.executions = FilesystemExecutionStore(Path(env_dir) if env_dir else None)

    def read(self, path: str):
        match path:
            case "/session":
                return {"authenticated": True}
            case "/tasks":
                return [task_view(task) for task in self.tasks.list()]
            case "/reminders":
                return [job_view(job, include_text=True) for job in self.jobs.list(reminders_only=True)]
            case "/jobs":
                return [job_view(job) for job in self.jobs.list()]
            case "/executions":
                return self.executions.snapshot()
            case "/briefing":
                return self.briefing()
            case "/health":
                try:
                    completed = self.jobs.last_successful_completion()
                except StorageError:
                    return {"database": "unavailable", "last_successful_job_at": None}
                return {"database": "reachable", "last_successful_job_at": timestamp(completed)}
            case _:
                raise APIError(404, "Endpoint not found.")

    def briefing(self, value: str | None = None) -> dict:
        schedule = self.jobs.briefing(value)
        return {
            "local_time": schedule.local_time.isoformat(timespec="minutes") if schedule.local_time else None,
            "next_at": timestamp(schedule.next_at),
        }

    def write(self, path: str, body: dict) -> tuple[int, dict]:
        match path:
            case "/tasks":
                title, due = fields(body, "title", optional="due_at")
                return 201, task_view(self.tasks.add(title, due))
            case "/tasks/complete":
                task_id, = fields(body, "id")
                return 200, task_view(self.tasks.complete(task_id))
            case "/tasks/reschedule":
                task_id, due = fields(body, "id", "due_at")
                return 200, task_view(self.tasks.reschedule(task_id, due))
            case "/reminders":
                when, message = fields(body, "scheduled_at", "text")
                return 201, job_view(self.jobs.remind(when, message), include_text=True)
            case "/reminders/cancel":
                job_id, = fields(body, "id")
                if not self.jobs.cancel_reminder(job_id):
                    raise APIError(409, "Only queued reminders can be canceled.")
                return 200, {"canceled": True}
            case "/briefing":
                value, = fields(body, "value")
                return 200, self.briefing(value)
            case _:
                raise APIError(404, "Endpoint not found.")


def fields(body: dict, *required: str, optional: str | None = None) -> tuple:
    allowed = set(required)
    if optional:
        allowed.add(optional)
    if body.keys() - allowed or any(not isinstance(body.get(key), str) for key in required):
        raise APIError(400, "Request fields are invalid.")
    if optional and body.get(optional) is not None and not isinstance(body[optional], str):
        raise APIError(400, "Request fields are invalid.")
    values = tuple(body[key] for key in required)
    if optional:
        return (*values, body.get(optional))
    return values


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = False

    def __init__(self, api: DashboardAPI, port: int = PORT):
        self.api = api
        self._slots = BoundedSemaphore(16)
        super().__init__((HOST, port), DashboardHandler)

    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(5)
        return connection, address

    def process_request(self, request, address):
        if not self._slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except BaseException:
            self._slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self._slots.release()

    def handle_error(self, request, address):
        print("Dashboard HTTP connection failed.", file=sys.stderr)


class DashboardHandler(BaseHTTPRequestHandler):
    server: DashboardServer

    def log_message(self, *_):
        # Request lines, headers, and bodies can contain private data.
        pass

    def send_error(self, code, message=None, explain=None):
        self.respond(code, {"error": "Invalid HTTP request."})

    def respond(self, status: int, data, *, cookie: str | None = None):
        payload = json.dumps(data, ensure_ascii=True, allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if cookie is not None:
            age = SESSION_SECONDS if cookie else 0
            self.send_header("Set-Cookie", f"{COOKIE}={cookie}; HttpOnly; SameSite=Strict; Path=/api; Max-Age={age}")
        self.end_headers()
        self.wfile.write(payload)

    def body(self) -> dict:
        if (len(self.headers.get_all("Content-Type", [])) != 1
                or self.headers.get_content_type() != "application/json"):
            raise APIError(415, "Send an application/json request.")
        lengths = self.headers.get_all("Content-Length", [])
        if (self.headers.get("Transfer-Encoding") is not None or len(lengths) != 1
                or not re.fullmatch(r"[0-9]{1,9}", lengths[0])):
            raise APIError(400, "Invalid request length.")
        length = int(lengths[0])
        if length > MAX_BODY_BYTES:
            raise APIError(413, "Request is too large.")
        try:
            payload = self.rfile.read(length)
            if len(payload) != length:
                raise ValueError
            body = json.loads(payload.decode("utf-8"))
        except (ValueError, RecursionError, TimeoutError):
            raise APIError(400, "Invalid JSON body.") from None
        if not isinstance(body, dict):
            raise APIError(400, "Send a JSON object.")
        return body

    def session_token(self) -> str:
        cookies = self.headers.get_all("Cookie", [])
        if len(cookies) != 1:
            return ""
        # The gateway forwards exactly one canonical cookie, with no attributes.
        match = re.fullmatch(rf"{COOKIE}=([0-9a-f]{{64}})", cookies[0])
        return match[1] if match else ""

    def do_GET(self):
        self.dispatch(write=False)

    def do_POST(self):
        self.dispatch(write=True)

    def dispatch(self, *, write: bool):
        try:
            result, status, cookie = self.route(write=write)
        except APIError as error:
            result, status, cookie = {"error": error.message}, error.status, None
        except TaskNotFound as error:
            result, status, cookie = {"error": str(error)}, 404, None
        except TaskCompleted as error:
            result, status, cookie = {"error": str(error)}, 409, None
        except (TaskError, JobError) as error:
            result, status, cookie = {"error": str(error)}, 400, None
        except StorageError:
            result, status, cookie = {"error": "Database operation failed. Check the connection and migrations."}, 503, None
        except Exception:
            print("Dashboard API request failed.", file=sys.stderr)
            result, status, cookie = {"error": "The request could not be completed."}, 500, None
        self.respond(status, result, cookie=cookie)

    def route(self, *, write: bool):
        if self.headers.get_all("Host") != [f"{HOST}:{self.server.server_port}"]:
            raise APIError(403, "Invalid request host.")
        if self.headers.get_all("X-Jarvis-Request") != ["1"]:
            raise APIError(403, "Invalid request context.")
        if write and self.headers.get_all("Origin") != [DASHBOARD_ORIGIN]:
            raise APIError(403, "Invalid request origin.")
        api = self.server.api
        if write and self.path == "/session/login":
            key, = fields(self.body(), "key")
            if not re.fullmatch(r"[0-9a-f]{64}", key):
                raise APIError(401, "Access key was rejected.")
            return {"authenticated": True}, 200, api.session.login(key)
        token = self.session_token()
        if not api.session.valid(token):
            raise APIError(401, "Sign in to continue.")
        if not write:
            return api.read(self.path), 200, None
        if self.path == "/session/logout":
            fields(self.body())
            api.session.logout(token)
            return {"authenticated": False}, 200, ""
        status, result = api.write(self.path, self.body())
        return result, status, None


def _stop_server(_signal, _frame):
    raise KeyboardInterrupt


def main() -> int:
    try:
        settings = Settings.from_environment()
        key = settings.require_dashboard_key()
        user_id = settings.require_recipient()
        dsn = settings.database_dsn()
        api = DashboardAPI(
            TaskService(PostgresTaskStore(dsn)), JobService(PostgresJobStore(dsn), user_id), Session(key)
        )
        with DashboardServer(api) as server:
            previous = signal.signal(signal.SIGTERM, _stop_server)
            try:
                print(f"JARVIS API listening on http://{HOST}:{PORT}", flush=True)
                server.serve_forever()
            finally:
                signal.signal(signal.SIGTERM, previous)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        pass
    except OSError:
        print("Could not open the JARVIS API loopback listener. Check whether port 8765 is occupied.",
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
