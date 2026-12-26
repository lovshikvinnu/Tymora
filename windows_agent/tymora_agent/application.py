"""Minimal standalone application runtime coordinating lifecycle, mutex, logging, and hooks."""

from __future__ import annotations

import logging
import threading
from typing import Callable

from tymora_agent.config import AgentConfig
from tymora_agent.lifecycle import AgentState, LifecycleMachine
from tymora_agent.logging_setup import close_logging, configure_logging
from tymora_agent.platform.windows_instance import WindowsNamedMutexGuard


class TymoraAgentApp:
    """Dashboard-independent Windows enforcement agent bootstrap (no enforcement logic yet)."""

    def __init__(
        self,
        config: AgentConfig,
        *,
        instance_guard: WindowsNamedMutexGuard | None = None,
        on_start: Callable[[AgentConfig, logging.Logger], None] | None = None,
        on_stop: Callable[[logging.Logger], None] | None = None,
    ) -> None:
        self._config = config
        self._lifecycle = LifecycleMachine()
        self._guard = (
            instance_guard
            if instance_guard is not None
            else WindowsNamedMutexGuard(config.mutex_name)
        )
        self._on_start = on_start
        self._on_stop = on_stop
        self._logger: logging.Logger | None = None
        self._mutex_acquired = False

    @property
    def config(self) -> AgentConfig:
        return self._config

    @property
    def state(self) -> AgentState:
        return self._lifecycle.state

    @property
    def history(self) -> tuple[AgentState, ...]:
        return self._lifecycle.history

    def start(self) -> None:
        """Start logging, acquire single-instance mutex, execute startup hook, and enter RUNNING."""
        self._lifecycle.transition_to(AgentState.STARTING)
        try:
            logger, _handler = configure_logging(self._config)
            self._logger = logger
            logger.info("event=agent_starting state=STARTING")

            self._guard.acquire()
            self._mutex_acquired = True
            logger.info("event=single_instance_acquired")

            if self._on_start is not None:
                self._on_start(self._config, logger)

            self._lifecycle.transition_to(AgentState.RUNNING)
            logger.info("event=agent_running state=RUNNING")
        except Exception as exc:
            self._handle_startup_failure(exc)
            raise

    def _handle_startup_failure(self, exc: Exception) -> None:
        cleanup_error_type: str | None = None
        try:
            if self._mutex_acquired:
                try:
                    self._guard.release()
                except Exception as cleanup_exc:
                    cleanup_error_type = type(cleanup_exc).__name__
                finally:
                    self._mutex_acquired = False
        finally:
            if self._lifecycle.state in (
                AgentState.NEW,
                AgentState.STARTING,
                AgentState.RUNNING,
                AgentState.STOPPING,
            ):
                self._lifecycle.transition_to(AgentState.FAILED)
            if self._logger is not None:
                if cleanup_error_type is not None:
                    self._logger.error(
                        "event=agent_mutex_cleanup_failed state=FAILED error_type=%s",
                        cleanup_error_type,
                    )
                self._logger.error(
                    "event=agent_failed state=FAILED error_type=%s",
                    type(exc).__name__,
                )
                close_logging(self._logger)
                self._logger = None

    def stop(self) -> None:
        """Gracefully shut down hooks, release mutex, close logging, and enter STOPPED."""
        current = self._lifecycle.state
        if current == AgentState.STOPPED:
            return
        self._lifecycle.transition_to(AgentState.STOPPING)
        logger = self._logger
        if logger is not None:
            logger.info("event=agent_stopping state=STOPPING")
        try:
            if self._on_stop is not None:
                if logger is not None:
                    self._on_stop(logger)
                else:
                    self._on_stop(logging.getLogger("tymora_agent"))
        except Exception as exc:
            cleanup_error_type: str | None = None
            if self._mutex_acquired:
                try:
                    self._guard.release()
                except Exception as cleanup_exc:
                    cleanup_error_type = type(cleanup_exc).__name__
                finally:
                    self._mutex_acquired = False
            self._lifecycle.transition_to(AgentState.FAILED)
            if logger is not None:
                if cleanup_error_type is not None:
                    logger.error(
                        "event=agent_mutex_cleanup_failed state=FAILED error_type=%s",
                        cleanup_error_type,
                    )
                logger.error(
                    "event=agent_stop_error state=FAILED error_type=%s",
                    type(exc).__name__,
                )
                close_logging(logger)
                self._logger = None
            raise

        # Normal stop hook succeeded — mutex cleanup failure MUST transition to FAILED, not STOPPED.
        if self._mutex_acquired:
            try:
                self._guard.release()
            except Exception as cleanup_exc:
                self._mutex_acquired = False
                self._lifecycle.transition_to(AgentState.FAILED)
                if logger is not None:
                    logger.error(
                        "event=agent_mutex_cleanup_failed state=FAILED error_type=%s",
                        type(cleanup_exc).__name__,
                    )
                    close_logging(logger)
                    self._logger = None
                raise
            self._mutex_acquired = False

        self._lifecycle.transition_to(AgentState.STOPPED)
        if logger is not None:
            logger.info("event=agent_stopped state=STOPPED")
            close_logging(logger)
            self._logger = None

    def run(self, stop_event: threading.Event | None = None) -> int:
        """Start, wait cleanly on ``stop_event`` (no busy polling), and shut down cleanly."""
        effective_stop = stop_event if stop_event is not None else threading.Event()
        self.start()
        try:
            while not effective_stop.wait(timeout=self._config.shutdown_poll_seconds):
                pass
        finally:
            if self._lifecycle.state in (AgentState.STARTING, AgentState.RUNNING):
                self.stop()
        return 0
