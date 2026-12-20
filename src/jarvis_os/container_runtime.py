"""Container startup validation and progress-based health checks."""

import os
from pathlib import Path
import sys
import time

from .config import Settings

HEARTBEAT = Path("/tmp/jarvis-heartbeat")
MAX_AGE_SECONDS = 75


def record_progress() -> None:
    if os.environ.get("JARVIS_CONTAINER_HEARTBEAT") == "1":
        HEARTBEAT.touch()


def main() -> int:
    args = sys.argv[1:]
    if args == ["health"]:
        try:
            age = time.time() - HEARTBEAT.stat().st_mtime
        except OSError:
            return 1
        return 0 if 0 <= age < MAX_AGE_SECONDS else 1

    if not args:
        print("Specify a JARVIS OS command.", file=sys.stderr)
        return 2

    try:
        settings = Settings.from_environment(container=True)
        os.environ["JARVIS_DATABASE_URL"] = settings.database_dsn()
        os.environ["TELEGRAM_ALLOWED_USER_ID"] = str(settings.require_recipient())
        os.environ.pop("TELEGRAM_USER_ID", None)
        settings.require_bot_token()
        HEARTBEAT.unlink(missing_ok=True)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    except OSError:
        print("The container heartbeat path is unavailable.", file=sys.stderr)
        return 1
    os.environ["JARVIS_CONTAINER_HEARTBEAT"] = "1"
    os.execvp(args[0], args)


if __name__ == "__main__":
    sys.exit(main())
