"""Shared Pydantic field types and serializers across API schemas."""

from datetime import datetime
from typing import Annotated

from pydantic import AfterValidator, PlainSerializer

from app.core.time import coerce_utc, to_utc_iso


def _serialize_utc_iso(dt: datetime) -> str:
    return to_utc_iso(coerce_utc(dt))


UtcDateTime = Annotated[
    datetime,
    AfterValidator(coerce_utc),
    PlainSerializer(_serialize_utc_iso, return_type=str, when_used="json"),
]
