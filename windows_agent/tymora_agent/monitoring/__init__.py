"""Windows process monitoring foundation and shared active-app state (Slice M)."""

from tymora_agent.monitoring.models import (
    ActiveAppSnapshot,
    MonitorState,
    ProcessClassification,
    ProcessEvent,
    ProcessEventType,
    ProcessInstanceKey,
    ProcessObservation,
    RawProcessInfo,
)
from tymora_agent.monitoring.monitor import (
    DEFAULT_RECONCILE_INTERVAL_SECONDS,
    DEFAULT_TRANSITION_GRACE_SECONDS,
    ProcessInspector,
    ProcessMonitor,
)
from tymora_agent.monitoring.win32_process import (
    Win32ProcessInspector,
    current_interactive_session_id,
    enumerate_processes_win32,
    query_process_info_win32,
)

__all__ = [
    "ActiveAppSnapshot",
    "DEFAULT_RECONCILE_INTERVAL_SECONDS",
    "DEFAULT_TRANSITION_GRACE_SECONDS",
    "MonitorState",
    "ProcessClassification",
    "ProcessEvent",
    "ProcessEventType",
    "ProcessInspector",
    "ProcessInstanceKey",
    "ProcessMonitor",
    "ProcessObservation",
    "RawProcessInfo",
    "Win32ProcessInspector",
    "current_interactive_session_id",
    "enumerate_processes_win32",
    "query_process_info_win32",
]
