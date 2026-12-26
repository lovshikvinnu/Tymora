"""CLI runtime entrypoint: ``python -m tymora_agent``."""

from __future__ import annotations

import argparse
import signal
import sys
import threading

from tymora_agent.application import TymoraAgentApp
from tymora_agent.config import AgentConfig
from tymora_agent.platform.windows_instance import AlreadyRunningError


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

    app = TymoraAgentApp(config)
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
