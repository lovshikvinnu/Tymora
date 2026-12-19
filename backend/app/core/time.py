"""UTC timestamp utilities."""

from datetime import datetime, timezone


def utc_now() -> datetime:
    """Return the current timezone-aware UTC datetime."""
    return datetime.now(timezone.utc)


def ensure_utc(dt: datetime) -> datetime:
    """Convert an aware datetime to UTC; reject naive datetimes."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Naive datetime is not allowed; timezone-aware UTC required.")
    return dt.astimezone(timezone.utc)


def coerce_utc(dt: datetime) -> datetime:
    """Interpret SQLite-returned naive datetimes as UTC or convert aware datetimes to UTC."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def to_utc_iso(dt: datetime) -> str:
    """Serialize a timezone-aware datetime as an ISO-8601 UTC string ending in 'Z'."""
    utc_dt = ensure_utc(dt)
    return utc_dt.isoformat().replace("+00:00", "Z")
