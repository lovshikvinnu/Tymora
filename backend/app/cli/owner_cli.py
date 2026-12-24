"""Trusted local owner CLI for enrollment token provisioning and inspection (D4, D7).

Usage:
  python -m app.cli.owner_cli create-enrollment-token --created-by owner [--ttl-seconds 600] [--replaces-device-id <uuid>]
  python -m app.cli.owner_cli inspect-enrollment-token --token-id <uuid>

Security boundary:
- ``create-enrollment-token`` displays the one-time enrollment token once on stdout;
  only its SHA-256 verifier is persisted in SQLite.
- ``inspect-enrollment-token`` is strictly read-only and returns non-secret metadata
  only (including ``redeemed_device_id`` for D7 lost-response correlation). It never
  exposes ``token_verifier``, plaintext secrets, ``credential_ciphertext``, or
  ``credential_key_id``.
"""

from __future__ import annotations

import argparse
import json
import sys

from app.core.config import get_settings
from app.core.time import to_utc_iso
from app.database.session import build_engine
from app.services import device_service


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli.owner_cli",
        description="Tymora trusted local owner CLI (enrollment token operations).",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    create_cmd = sub.add_parser(
        "create-enrollment-token",
        help="Generate a one-time enrollment token (displayed once; verifier stored in DB).",
    )
    create_cmd.add_argument("--created-by", required=True, help="Non-empty owner actor identifier.")
    create_cmd.add_argument(
        "--ttl-seconds",
        type=int,
        default=device_service.DEFAULT_ENROLLMENT_TOKEN_TTL_SECONDS,
        help="Token lifetime in seconds (default: 600).",
    )
    create_cmd.add_argument(
        "--replaces-device-id",
        default=None,
        help="Optional UUIDv4 of a revoked device being replaced (D4 provenance).",
    )

    inspect_cmd = sub.add_parser(
        "inspect-enrollment-token",
        help="Read-only inspection of enrollment token status and redeemed_device_id (D7).",
    )
    inspect_cmd.add_argument("--token-id", required=True, help="UUIDv4 token_id to inspect.")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    settings = get_settings()
    engine = build_engine(settings.database_url, busy_timeout_ms=settings.sqlite_busy_timeout_ms)
    try:
        if args.command == "create-enrollment-token":
            created = device_service.create_enrollment_token(
                engine,
                created_by=args.created_by,
                ttl_seconds=args.ttl_seconds,
                replaces_device_id=args.replaces_device_id,
            )
            payload = {
                "token_id": str(created.token_id),
                "enrollment_token": created.enrollment_token,
                "created_by": created.created_by,
                "replaces_device_id": (
                    str(created.replaces_device_id) if created.replaces_device_id else None
                ),
                "created_at": to_utc_iso(created.created_at),
                "expires_at": to_utc_iso(created.expires_at),
            }
            print(json.dumps(payload, indent=2))
            return 0

        if args.command == "inspect-enrollment-token":
            status = device_service.inspect_enrollment_token_status(
                engine,
                token_id=args.token_id,
            )
            payload = {
                "token_id": str(status.token_id),
                "status": status.status,
                "created_by": status.created_by,
                "replaces_device_id": (
                    str(status.replaces_device_id) if status.replaces_device_id else None
                ),
                "created_at": to_utc_iso(status.created_at),
                "expires_at": to_utc_iso(status.expires_at),
                "redeemed_at": to_utc_iso(status.redeemed_at) if status.redeemed_at else None,
                "redeemed_device_id": (
                    str(status.redeemed_device_id) if status.redeemed_device_id else None
                ),
            }
            print(json.dumps(payload, indent=2))
            return 0

        parser.error(f"Unknown command: {args.command}")
        return 2
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        engine.dispose()


if __name__ == "__main__":
    raise SystemExit(main())
