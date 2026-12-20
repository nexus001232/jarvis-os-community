"""Shared presentation for task timestamps."""

from datetime import datetime
from zoneinfo import ZoneInfo


DISPLAY_ZONE = ZoneInfo("Asia/Taipei")


def format_time(value: datetime | None) -> str:
    if value is None:
        return "-"
    return value.astimezone(DISPLAY_ZONE).isoformat()
