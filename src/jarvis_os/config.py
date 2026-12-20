"""Read and validate the local runtime configuration without logging values."""

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import stat

CONTAINER_CA = Path("/run/jarvis/supabase-ca.crt")
RUNTIME_KEYS = frozenset({
    "JARVIS_DATABASE_URL", "JARVIS_DASHBOARD_KEY", "TELEGRAM_BOT_TOKEN",
    "TELEGRAM_ALLOWED_USER_ID", "TELEGRAM_USER_ID",
})
MAX_CONFIG_BYTES = 16_384


def default_runtime_file() -> Path:
    return Path.home() / ".config/jarvis/runtime.env"


def read_runtime_file(path: Path) -> dict[str, str]:
    """Read the shared Compose raw format, without shell or dotenv expansion."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
                raise ValueError("The runtime file must be an owner-only regular file (chmod 600).")
            data = stream.read(MAX_CONFIG_BYTES + 1)
    except OSError:
        raise ValueError("The private runtime file is missing, unreadable, or a symlink.") from None

    if len(data) > MAX_CONFIG_BYTES:
        raise ValueError("The private runtime file exceeds 16 KiB.")
    try:
        lines = data.decode("utf-8").split("\n")
    except UnicodeError:
        raise ValueError("The private runtime file must use UTF-8.") from None

    values: dict[str, str] = {}
    for number, raw in enumerate(lines, 1):
        line = raw.removesuffix("\r")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        name, sep, value = line.partition("=")
        if (not sep or name not in RUNTIME_KEYS or name in values or value != value.strip()
                or value.startswith(('"', "'")) or any(not char.isprintable() for char in value)):
            raise ValueError(f"Invalid runtime setting on line {number}. Use unique unquoted KEY=value entries.")
        values[name] = value
    return values


def secure_dsn(value: str | None, *, ca_override: Path | None = None) -> str:
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    if not value:
        raise ValueError("Set JARVIS_DATABASE_URL to the runtime connection string.")
    try:
        options = conninfo_to_dict(value)
    except Exception:
        raise ValueError("JARVIS_DATABASE_URL is invalid.") from None
    role = options.get("user")
    host_list = options.get("host")
    if (options.get("service") or os.environ.get("PGSERVICE")
            or not isinstance(role, str)
            or not re.fullmatch(r"jarvis_runtime(?:\.[a-zA-Z0-9_-]+)?", role)
            or not isinstance(host_list, str)
            or any(not host or host.startswith(("/", "@")) for host in host_list.split(","))):
        raise ValueError("Set an explicit database host and jarvis_runtime login without a libpq service.")
    ca_path = options.get("sslrootcert")
    configured_ca = Path(ca_path) if isinstance(ca_path, str) else None
    if (options.get("sslmode") != "verify-full"
            or configured_ca is None or not configured_ca.is_absolute()):
        raise ValueError("Set sslmode=verify-full and an absolute sslrootcert in JARVIS_DATABASE_URL.")
    ca = ca_override or configured_ca
    try:
        if not ca.is_absolute() or not ca.is_file() or ca.stat().st_mode & 0o022:
            raise OSError
        with ca.open("rb") as certificate:
            if not certificate.read(1):
                raise OSError
    except OSError:
        raise ValueError("Provide a readable, nonempty Supabase CA certificate at the configured absolute path, writable only by its owner.") from None
    return make_conninfo(value, sslrootcert=str(ca), gssencmode="disable")


@dataclass(frozen=True)
class Settings:
    database_url: str | None = field(repr=False)
    telegram_bot_token: str | None = field(repr=False)
    telegram_allowed_user_id: str | None = field(repr=False)
    dashboard_key: str | None = field(default=None, repr=False)
    ca_override: Path | None = None

    def telegram_user_id(self) -> int | None:
        raw = self.telegram_allowed_user_id or ""
        if not raw.isascii() or not raw.isdecimal() or len(raw) > 16:
            return None
        user_id = int(raw)
        return user_id if 0 < user_id < 2**52 else None

    def require_recipient(self) -> int:
        user_id = self.telegram_user_id()
        if user_id is None:
            raise ValueError("Set TELEGRAM_ALLOWED_USER_ID to the existing positive numeric Telegram user ID.")
        return user_id

    def require_bot_token(self) -> str:
        token = self.telegram_bot_token
        if not token or any(char.isspace() for char in token):
            raise ValueError("Set TELEGRAM_BOT_TOKEN without whitespace.")
        return token

    def require_dashboard_key(self) -> str:
        key = self.dashboard_key
        if not key or not re.fullmatch(r"[0-9a-f]{64}", key):
            raise ValueError("Set JARVIS_DASHBOARD_KEY to 64 lowercase hexadecimal characters.")
        return key

    def database_dsn(self) -> str:
        return secure_dsn(self.database_url, ca_override=self.ca_override)

    @classmethod
    def _from_values(cls, values, ca: Path | None = None) -> "Settings":
        canonical = values.get("TELEGRAM_ALLOWED_USER_ID") or None
        alias = values.get("TELEGRAM_USER_ID") or None
        if canonical and alias and canonical != alias:
            raise ValueError("TELEGRAM_ALLOWED_USER_ID and TELEGRAM_USER_ID disagree. Keep one setting.")
        return cls(values.get("JARVIS_DATABASE_URL"), values.get("TELEGRAM_BOT_TOKEN"),
                   canonical or alias, values.get("JARVIS_DASHBOARD_KEY"), ca)

    @classmethod
    def from_file(cls, path: Path) -> "Settings":
        host_ca = Path(os.environ.get("JARVIS_CA_FILE") or path.parent / "supabase-ca.crt")
        return cls._from_values(read_runtime_file(path), host_ca)

    @classmethod
    def from_environment(cls, *, container: bool = False) -> "Settings":
        if container:
            return cls._from_values(os.environ, CONTAINER_CA)
        if path := os.environ.get("JARVIS_RUNTIME_FILE"):
            return cls.from_file(Path(path))
        return cls._from_values(os.environ)
