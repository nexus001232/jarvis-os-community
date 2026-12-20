#!/usr/bin/env python3
"""Launch the synthetic-only loopback JARVIS Control Center demo."""

from __future__ import annotations

import argparse
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
FRONTEND = ROOT / "frontend"
FIXTURE = FRONTEND / "tests" / "browser_fixture.py"
API_HOST = "127.0.0.1"
API_PORT = 8765
UI_PORT = 3000
DEMO_KEY = "a" * 64  # Public synthetic fixture key.
FRONTEND_ENV_ALLOWLIST = ("PATH", "HOME", "LANG", "LC_ALL", "TERM", "TMPDIR")


def check_dotenv(frontend_dir: Path) -> None:
    found = sorted(
        entry.name
        for entry in frontend_dir.iterdir()
        if entry.name.startswith(".env")
    )
    if found:
        raise ValueError(
            "Remove dotenv files from frontend/ before starting the demo "
            f"(found: {', '.join(found)}). The dashboard requires no runtime secrets."
        )


def sanitized_frontend_env(source_env: dict[str, str] | None = None) -> dict[str, str]:
    env_src = os.environ if source_env is None else source_env
    clean = {key: env_src[key] for key in FRONTEND_ENV_ALLOWLIST if key in env_src}
    clean["NEXT_TELEMETRY_DISABLED"] = "1"
    return clean


def port_available(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except OSError:
            return False
    return True


def preflight(*, api_only: bool, prod: bool, root: Path = ROOT) -> dict[str, object]:
    frontend = root / "frontend"
    api_module = root / "src" / "jarvis_os" / "api.py"
    fixture = frontend / "tests" / "browser_fixture.py"
    checks: dict[str, object] = {
        "python_version": f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "python_supported": sys.version_info >= (3, 14),
        "api_module": api_module.is_file(),
        "fixture": fixture.is_file(),
        "port_8765_free": port_available(API_HOST, API_PORT),
    }
    errors: list[str] = []
    if not checks["python_supported"]:
        errors.append("Python 3.14 or newer is required.")
    if not checks["api_module"]:
        errors.append("Missing src/jarvis_os/api.py.")
    if not checks["fixture"]:
        errors.append("Missing frontend/tests/browser_fixture.py.")
    if not checks["port_8765_free"]:
        errors.append(f"Port {API_PORT} on {API_HOST} is already in use.")

    if not api_only:
        npm = shutil.which("npm")
        checks["npm_available"] = npm is not None
        checks["node_modules"] = (frontend / "node_modules").is_dir()
        checks["port_3000_free"] = port_available(API_HOST, UI_PORT)
        try:
            check_dotenv(frontend)
            checks["frontend_dotenv_clean"] = True
        except (OSError, ValueError) as exc:
            checks["frontend_dotenv_clean"] = False
            errors.append(str(exc))
        if not checks["npm_available"]:
            errors.append("npm is required on PATH to start the Next.js dashboard.")
        if not checks["node_modules"]:
            errors.append("frontend/node_modules is missing. Run 'npm ci' inside frontend/.")
        if not checks["port_3000_free"]:
            errors.append(f"Port {UI_PORT} on {API_HOST} is already in use.")
        if prod:
            built = (frontend / ".next" / "BUILD_ID").is_file()
            checks["production_build"] = built
            if not built:
                errors.append("frontend/.next/BUILD_ID is missing. Run 'npm run build' inside frontend/.")

    checks["ready"] = not errors
    checks["errors"] = errors
    return checks


def wait_http_status(host: str, port: int, path: str, expected_status: int, *,
                     proc: subprocess.Popen[bytes] | None = None,
                     timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if proc is not None and proc.poll() is not None:
            raise RuntimeError(f"Process exited early with status {proc.returncode} while waiting for {path}.")
        conn = HTTPConnection(host, port, timeout=1.5)
        try:
            conn.request("GET", path, headers={"Host": f"{host}:{port}", "X-Jarvis-Request": "1"})
            response = conn.getresponse()
            response.read()
            if response.status == expected_status:
                return
        except (OSError, HTTPException):
            pass
        finally:
            conn.close()
        time.sleep(0.2)
    raise TimeoutError(
        f"Timed out waiting for http://{host}:{port}{path} to return HTTP {expected_status}."
    )


def stop_process(proc: subprocess.Popen[bytes]) -> None:
    if proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        proc.wait(timeout=5)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        return
    proc.wait(timeout=5)


def run_demo(*, api_only: bool, prod: bool) -> int:
    status = preflight(api_only=api_only, prod=prod)
    if not status["ready"]:
        for error in status["errors"]:  # type: ignore[union-attr]
            print(f"error: {error}", file=sys.stderr)
        return 1

    procs: list[subprocess.Popen[bytes]] = []
    stopping = False

    def handle_signal(_signum: int, _frame: object) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    try:
        api_env = {
            key: os.environ[key]
            for key in ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR")
            if key in os.environ
        }
        api_env["PYTHONPATH"] = str(ROOT / "src")
        api_env["PYTHONDONTWRITEBYTECODE"] = "1"
        api_proc = subprocess.Popen(
            [sys.executable, "-B", str(FIXTURE)],
            cwd=str(ROOT),
            env=api_env,
            start_new_session=True,
        )
        procs.append(api_proc)
        # All API reads require authentication; HTTP 401 confirms the server is ready and enforcing auth.
        wait_http_status(API_HOST, API_PORT, "/health", 401, proc=api_proc, timeout=15.0)

        if not api_only:
            check_dotenv(FRONTEND)
            npm = shutil.which("npm")
            assert npm is not None
            script = "start" if prod else "dev"
            ui_proc = subprocess.Popen(
                [npm, "run", script],
                cwd=str(FRONTEND),
                env=sanitized_frontend_env(),
                start_new_session=True,
            )
            procs.append(ui_proc)
            wait_http_status(API_HOST, UI_PORT, "/", 200, proc=ui_proc, timeout=45.0)

        print("Synthetic in-memory demo only — fictional data, loopback only, no external services or messages sent.", flush=True)
        print(f"API: http://{API_HOST}:{API_PORT}", flush=True)
        if not api_only:
            print(f"URL: http://{API_HOST}:{UI_PORT}", flush=True)
        print(f"Synthetic access key: {DEMO_KEY}", flush=True)
        print("Press Ctrl+C to stop.", flush=True)

        while not stopping:
            for proc in procs:
                code = proc.poll()
                if code is not None:
                    print(f"Child process exited unexpectedly with code {code}.", file=sys.stderr)
                    return code or 1
            time.sleep(0.25)
        return 0
    except (RuntimeError, TimeoutError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    finally:
        for proc in reversed(procs):
            stop_process(proc)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Run read-only preflight checks and exit.")
    parser.add_argument("--api-only", action="store_true", help="Start only the loopback synthetic Python API.")
    parser.add_argument("--prod", action="store_true", help="Use 'npm run start' instead of 'npm run dev' (requires prior build).")
    args = parser.parse_args(argv)

    if args.check:
        result = preflight(api_only=args.api_only, prod=args.prod)
        print(json.dumps(result, indent=2))
        return 0 if result["ready"] else 1
    return run_demo(api_only=args.api_only, prod=args.prod)


if __name__ == "__main__":
    raise SystemExit(main())
