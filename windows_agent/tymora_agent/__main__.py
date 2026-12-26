"""CLI runtime entrypoint: ``python -m tymora_agent``."""

from __future__ import annotations

import argparse
import signal
import sys
import threading

from tymora_agent.application import TymoraAgentApp
from tymora_agent.config import AgentConfig
from tymora_agent.platform.windows_acl import protect_directory_current_user
from tymora_agent.platform.windows_instance import AlreadyRunningError
from tymora_agent.security.credential_store import CredentialStore
from tymora_agent.storage import AgentDatabase


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="tymora_agent",
        description="Tymora Windows user-session enforcement agent (foundation runtime).",
    )
    parser.add_argument(
        "--data-dir",
        default=None,
        help="Override agent data directory (defaults to %%LOCALAPPDATA%%\\Tymora\\agent).",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
        help="Logging level (default: INFO).",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Start, verify lifecycle bootstrap, shut down cleanly, and exit.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    config = AgentConfig.from_data_dir(
        data_dir=args.data_dir,
        log_level=args.log_level,
    )
    stop_event = threading.Event()

    def _signal_handler(_signum, _frame) -> None:
        stop_event.set()

    for sig_name in ("SIGINT", "SIGTERM", "SIGBREAK"):
        sig = getattr(signal, sig_name, None)
        if sig is not None:
            signal.signal(sig, _signal_handler)

    database = AgentDatabase(config.db_path)

    def _on_start(cfg: AgentConfig, logger) -> None:
        if sys.platform == "win32":
            protect_directory_current_user(cfg.log_dir)
        version = database.initialize()
        logger.info("event=local_db_initialized schema_version=%d", version)
        leftover_backups = CredentialStore(cfg.data_dir, enforce_windows_acl=False).list_backup_files()
        if leftover_backups:
            logger.warning(
                "event=credential_leftover_backup_detected count=%d backup_paths=%s",
                len(leftover_backups),
                ",".join(str(p) for p in leftover_backups),
            )

    def _on_stop(logger) -> None:
        database.close()
        logger.info("event=local_db_closed")

    app = TymoraAgentApp(config, on_start=_on_start, on_stop=_on_stop)
    if args.once:
        stop_event.set()

    try:
        return app.run(stop_event=stop_event)
    except AlreadyRunningError:
        return 2
    except KeyboardInterrupt:
        stop_event.set()
        return 0
    except Exception:
        return 1


if __name__ == "__main__":
    sys.exit(main())
