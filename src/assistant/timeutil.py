from datetime import UTC, date, datetime, tzinfo


def utcnow() -> datetime:
    return datetime.now(UTC)


def to_iso(dt: datetime) -> str:
    """Format an aware datetime as the UTC ISO-8601 string stored in the database."""
    return dt.astimezone(UTC).isoformat(timespec="seconds")


def from_iso(value: str) -> datetime:
    return datetime.fromisoformat(value)


def to_local_iso(value: str | None, tz: tzinfo) -> str | None:
    """Convert a stored UTC timestamp to local ISO-8601 for tool results."""
    if value is None:
        return None
    return from_iso(value).astimezone(tz).isoformat(timespec="minutes")


def parse_local_datetime(value: str, tz: tzinfo) -> datetime:
    """Parse an ISO-8601 datetime; a value without an offset is local time in tz."""
    try:
        dt = datetime.fromisoformat(value.strip())
    except ValueError:
        raise ValueError(
            f"Invalid datetime {value!r}; expected ISO-8601 local time like 2026-09-27T18:00"
        ) from None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(UTC)


def parse_date(value: str) -> date:
    try:
        return date.fromisoformat(value.strip())
    except ValueError:
        raise ValueError(f"Invalid date {value!r}; expected YYYY-MM-DD") from None


def format_local(dt: datetime, tz: tzinfo) -> str:
    return dt.astimezone(tz).strftime("%a %d %b %Y, %H:%M")
