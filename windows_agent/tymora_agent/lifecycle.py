"""Deterministic lifecycle state machine for the Windows enforcement agent."""

from __future__ import annotations

from enum import StrEnum
import threading


class AgentState(StrEnum):
    NEW = "NEW"
    STARTING = "STARTING"
    RUNNING = "RUNNING"
    STOPPING = "STOPPING"
    STOPPED = "STOPPED"
    FAILED = "FAILED"


ALLOWED_TRANSITIONS: dict[AgentState, frozenset[AgentState]] = {
    AgentState.NEW: frozenset({AgentState.STARTING, AgentState.FAILED}),
    AgentState.STARTING: frozenset({AgentState.RUNNING, AgentState.STOPPING, AgentState.FAILED}),
    AgentState.RUNNING: frozenset({AgentState.STOPPING, AgentState.FAILED}),
    AgentState.STOPPING: frozenset({AgentState.STOPPED, AgentState.FAILED}),
    AgentState.STOPPED: frozenset(),
    AgentState.FAILED: frozenset(),
}


class InvalidLifecycleTransitionError(RuntimeError):
    """Raised when an invalid agent lifecycle transition is attempted."""


class LifecycleMachine:
    """Thread-safe explicit lifecycle state machine with immutable transition history."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._state = AgentState.NEW
        self._history: list[AgentState] = [AgentState.NEW]

    @property
    def state(self) -> AgentState:
        with self._lock:
            return self._state

    @property
    def history(self) -> tuple[AgentState, ...]:
        with self._lock:
            return tuple(self._history)

    def transition_to(self, target: AgentState) -> AgentState:
        """Transition atomically to ``target`` or raise ``InvalidLifecycleTransitionError``."""
        with self._lock:
            allowed = ALLOWED_TRANSITIONS[self._state]
            if target not in allowed:
                raise InvalidLifecycleTransitionError(
                    f"Invalid lifecycle transition: {self._state.value} -> {target.value}"
                )
            self._state = target
            self._history.append(target)
            return self._state
