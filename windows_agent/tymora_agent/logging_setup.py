"""Bounded, rotating, privacy-filtered file logging for the Windows enforcement agent."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import re

from tymora_agent.config import AgentConfig

LOGGER_NAME = "tymora_agent"
LOG_FILENAME = "agent.log"

_SENSITIVE_KEY_PATTERN = re.compile(
    r"(?i)(hmac_secret|enrollment_token|credential_ciphertext|private_key|"
    r"authorization|x-tymora-signature|password|window_title|clipboard|"
    r"document_content|url\s*[=:])"
)
_BEARER_PATTERN = re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]+")
_ASSIGNED_SECRET_PATTERN = re.compile(
    r"(?i)\b(hmac_secret|enrollment_token|signature|password|credential)\s*([=:])\s*([^\s,;]+)"
)


def scrub_sensitive_text(message: str) -> str:
    """Redact accidental secret/private fields before any log line reaches disk."""
    scrubbed = _BEARER_PATTERN.sub("Bearer [REDACTED]", message)
    scrubbed = _ASSIGNED_SECRET_PATTERN.sub(r"\1\2[REDACTED]", scrubbed)
    if _SENSITIVE_KEY_PATTERN.search(scrubbed) and "[REDACTED]" not in scrubbed:
        return "[REDACTED_SENSITIVE_LOG_ENTRY]"
    return scrubbed


class PrivacyFilter(logging.Filter):
    """Defense-in-depth filter ensuring credentials and private content never hit log files."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
        except Exception:
            rendered = str(record.msg)
        scrubbed = scrub_sensitive_text(rendered)
        if scrubbed != rendered:
            record.msg = scrubbed
            record.args = ()
        return True


def configure_logging(config: AgentConfig) -> tuple[logging.Logger, RotatingFileHandler]:
    """Configure a bounded rotating file logger separated from ``config.db_path``."""
    config.log_dir.mkdir(parents=True, exist_ok=True)
    log_path: Path = config.log_dir / LOG_FILENAME

    logger = logging.getLogger(LOGGER_NAME)
    close_logging(logger)
    logger.setLevel(getattr(logging, config.log_level))
    logger.propagate = False

    handler = RotatingFileHandler(
        filename=str(log_path),
        maxBytes=config.log_max_bytes,
        backupCount=config.log_backup_count,
        encoding="utf-8",
    )
    handler.setLevel(getattr(logging, config.log_level))
    handler.setFormatter(
        logging.Formatter(
            fmt="%(asctime)sZ %(levelname)s %(name)s %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S",
        )
    )
    handler.addFilter(PrivacyFilter())
    logger.addHandler(handler)
    return logger, handler


def close_logging(logger: logging.Logger | None = None) -> None:
    """Flush and close all handlers attached to the agent logger (releases Windows file locks)."""
    target = logger if logger is not None else logging.getLogger(LOGGER_NAME)
    for handler in list(target.handlers):
        target.removeHandler(handler)
        try:
            handler.flush()
        finally:
            handler.close()
