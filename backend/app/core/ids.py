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


def parse_uuidv4(value: str | UUID, *, field_name: str = "id") -> UUID:
    """Parse and validate a canonical UUIDv4 value."""
    if isinstance(value, UUID):
        parsed = value
    elif isinstance(value, str):
        if (
            not value
            or value != value.strip()
            or value.startswith("{")
            or value.lower().startswith("urn:")
        ):
            raise ValueError(
                f"{field_name} must be a canonical UUIDv4 string without padding, braces, or URN prefix."
            )
        parsed = parse_uuid(value)
    else:
        raise ValueError(f"{field_name} must be a UUIDv4, got {type(value).__name__}.")

    if parsed.version != 4:
        raise ValueError(f"{field_name} must be UUID version 4, got version {parsed.version}.")
    return parsed
