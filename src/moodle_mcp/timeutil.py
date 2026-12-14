"""Local time: what "today" and "this week" mean, and how times are written for Claude.

Moodle sends unix timestamps. Writing them as UTC makes Claude mis-state deadlines, and
day or week boundaries in UTC are off by hours, so everything uses MOODLE_MCP_TIMEZONE
(an IANA name, default Asia/Taipei).
"""

from datetime import datetime, timedelta, timezone
import time
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .logger import logger
from .utils import getenv

TIMEZONE_ENV = "MOODLE_MCP_TIMEZONE"
DEFAULT_TIMEZONE = "Asia/Taipei"
DAY = 86400


def local_tz():
    name = getenv(TIMEZONE_ENV) or DEFAULT_TIMEZONE
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        logger.warning(f"Unknown time zone {name!r} in {TIMEZONE_ENV}; using UTC")
        return timezone.utc


def now_ts() -> int:
    return int(time.time())


def local_now() -> datetime:
    return datetime.now(local_tz())


def iso(timestamp: int | float | None) -> str | None:
    """A unix timestamp as ISO 8601 with the local offset, e.g. 2026-12-15T23:59:00+08:00."""
    if not timestamp:
        return None
    return datetime.fromtimestamp(timestamp, local_tz()).isoformat()


def day_bounds(offset_days: int = 0) -> tuple[datetime, datetime]:
    """Local midnight to midnight, today or offset_days from today."""
    start = local_now().replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=offset_days)
    return start, start + timedelta(days=1)


def week_bounds() -> tuple[datetime, datetime]:
    """Local Monday 00:00 of this week to the next Monday 00:00."""
    today, _ = day_bounds()
    monday = today - timedelta(days=today.weekday())
    return monday, monday + timedelta(days=7)


def week_start(timestamp: int) -> datetime:
    """Local Monday 00:00 of the week a timestamp falls in."""
    moment = datetime.fromtimestamp(timestamp, local_tz())
    day = moment.replace(hour=0, minute=0, second=0, microsecond=0)
    return day - timedelta(days=day.weekday())
