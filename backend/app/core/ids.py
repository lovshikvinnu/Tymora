"""UUID generation and validation helpers."""

from uuid import UUID, uuid4


def new_uuid() -> UUID:
    """Generate a new random UUIDv4."""
    return uuid4()


def new_uuid_str() -> str:
    """Generate a new UUIDv4 as a canonical hyphenated string."""
    return str(uuid4())


def parse_uuid(value: str | UUID) -> UUID:
    """Parse and validate a UUID value."""
    if isinstance(value, UUID):
        return value
    if not isinstance(value, str):
        raise ValueError(f"Expected UUID string, got {type(value).__name__}.")
    return UUID(value.strip())
