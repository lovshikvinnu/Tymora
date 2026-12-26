"""Typed, privacy-minimal process monitoring models (Slice M).

Never stores window titles, URLs, command lines, clipboard data, or document content.
PID alone is never treated as a stable process identity.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

ProcessClassification = Literal[
    "matched_target",
    "unclassified",
    "inaccessible",
    "wrong_session",
]
MonitorState = Literal["stopped", "running", "degraded", "restarting"]
ProcessEventType = Literal["start", "exit"]


@dataclass(frozen=True, slots=True)
class ProcessInstanceKey:
    """Stable per-instance key preventing PID-reuse confusion."""

    pid: int
    creation_filetime_100ns: int
    session_id: int


@dataclass(frozen=True, slots=True)
class RawProcessInfo:
    """Minimal raw process record yielded by an OS process inspector."""

    pid: int
    parent_pid: int | None
    creation_filetime_100ns: int | None
    executable_path: str | None
    session_id: int | None
    accessible: bool = True


@dataclass(frozen=True, slots=True)
class ProcessObservation:
    """Classified, privacy-minimal process observation."""

    pid: int
    parent_pid: int | None
    creation_filetime_100ns: int | None
    session_id: int | None
    canonical_path: str | None
    observed_at_monotonic: float
    observed_at_utc: datetime
    accessible: bool
    classification: ProcessClassification
    matched_app_id: str | None
    match_reason_code: str

    @property
    def instance_key(self) -> ProcessInstanceKey | None:
        if self.creation_filetime_100ns is None or self.session_id is None:
            return None
        return ProcessInstanceKey(
            pid=self.pid,
            creation_filetime_100ns=self.creation_filetime_100ns,
            session_id=self.session_id,
        )


@dataclass(frozen=True, slots=True)
class ProcessEvent:
    """Normalized process start/exit notification."""

    event_type: ProcessEventType
    pid: int
    creation_filetime_100ns: int | None
    session_id: int | None
    observed_at_monotonic: float
    observed_at_utc: datetime
    raw_info: RawProcessInfo | None = None


@dataclass(frozen=True, slots=True)
class ActiveAppSnapshot:
    """Read-only snapshot of currently active configured entertainment applications.

    Multiple verified processes for one app count once. ``in_transition_grace_app_ids``
    is a 60-second restart-detection aid ONLY and never grants allowance or charges time.
    """

    observed_at_utc: datetime
    observed_at_monotonic: float
    active_app_ids: frozenset[str]
    active_process_counts: tuple[tuple[str, int], ...]
    in_transition_grace_app_ids: frozenset[str]
    monitor_state: MonitorState
    last_error_code: str | None
    reconciliation_count: int
    ignored_stale_or_duplicate_events: int
