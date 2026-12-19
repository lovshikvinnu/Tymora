"""Tests for idempotency key validation, fingerprinting, replay/conflict, and 7-day retention."""

from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
import pytest
from sqlalchemy import text

from app.core.exceptions import ConflictError
from app.database.session import build_engine, create_session_factory, immediate_transaction, read_session
from app.models.policy import RewardPolicy
from app.models.wallet import IdempotencyRecord
from app.services.idempotency_service import (
    IDEMPOTENCY_RETENTION_DAYS,
    InvalidIdempotencyKeyError,
    compute_request_hash,
    lookup_cached_response,
    prune_expired_records,
    store_cached_response,
    validate_idempotency_key,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _setup_db(tmp_path: Path, name: str = "idempotency.db") -> str:
    db_path = tmp_path / name
    db_url = f"sqlite:///{db_path.as_posix()}"
    alembic_cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(alembic_cfg, "head")
    return db_url


class TestIdempotencyValidationAndFingerprinting:
    def test_valid_uuidv4_keys_accepted_and_normalized(self) -> None:
        raw_upper = str(uuid4()).upper()
        normalized = validate_idempotency_key(raw_upper)
        assert normalized == raw_upper.lower()
        assert UUID(normalized).version == 4

    @pytest.mark.parametrize(
        "bad_key",
        [
            "",
            "   ",
            f" {uuid4()}",
            f"{uuid4()} ",
            "not-a-uuid",
            "550e8400-e29b-11d4-a716-446655440000",  # UUID version 1
            "6ba7b810-9dad-11d1-80b4-00c04fd430c8",  # UUID version 1
            f"{{{uuid4()}}}",
            f"urn:uuid:{uuid4()}",
            "a" * 65,
        ],
    )
    def test_rejects_invalid_malformed_padded_and_non_v4_keys(self, bad_key: str) -> None:
        with pytest.raises(InvalidIdempotencyKeyError) as exc_info:
            validate_idempotency_key(bad_key)
        assert exc_info.value.status_code == 422
        assert exc_info.value.code == "VALIDATION_ERROR"

    def test_request_fingerprint_is_deterministic_and_sensitive_to_target_and_payload(self) -> None:
        target_id = uuid4()
        ts_utc = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc)
        ts_ist = ts_utc.astimezone(timezone(timedelta(hours=5, minutes=30)))

        h1 = compute_request_hash(
            operation="focus_review",
            target_resource_id=target_id,
            payload={"b": 2, "a": {"z": ts_utc, "m": [1, 2]}, "u": target_id},
        )
        h2 = compute_request_hash(
            operation="focus_review",
            target_resource_id=str(target_id).upper(),
            payload={"u": str(target_id), "a": {"m": [1, 2], "z": ts_ist}, "b": 2},
        )
        assert h1 == h2
        assert len(h1) == 64

        diff_payload = compute_request_hash(
            operation="focus_review",
            target_resource_id=target_id,
            payload={"b": 3, "a": {"z": ts_utc, "m": [1, 2]}, "u": target_id},
        )
        diff_target = compute_request_hash(
            operation="focus_review",
            target_resource_id=uuid4(),
            payload={"b": 2, "a": {"z": ts_utc, "m": [1, 2]}, "u": target_id},
        )
        diff_op = compute_request_hash(
            operation="focus_complete",
            target_resource_id=target_id,
            payload={"b": 2, "a": {"z": ts_utc, "m": [1, 2]}, "u": target_id},
        )
        assert len({h1, diff_payload, diff_target, diff_op}) == 4

    def test_fingerprint_rejects_arbitrary_non_json_objects(self) -> None:
        class _Unserializable:
            pass

        with pytest.raises(TypeError, match="Unsupported value type"):
            compute_request_hash(operation="focus_complete", payload={"obj": _Unserializable()})


class TestIdempotencyPersistenceAndRetention:
    def test_store_replay_and_conflict_on_mismatched_payload_or_target(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_db(tmp_path)
        engine = build_engine(db_url)
        now = datetime(2026, 12, 19, 10, 0, 0, tzinfo=timezone.utc)
        key = str(uuid4()).upper()
        target_a = uuid4()
        target_b = uuid4()

        hash_a = compute_request_hash(
            operation="focus_complete",
            target_resource_id=target_a,
            payload={"note": "done"},
        )
        hash_a_diff_payload = compute_request_hash(
            operation="focus_complete",
            target_resource_id=target_a,
            payload={"note": "changed"},
        )
        hash_b_same_payload = compute_request_hash(
            operation="focus_complete",
            target_resource_id=target_b,
            payload={"note": "done"},
        )

        with immediate_transaction(engine) as session:
            missed = lookup_cached_response(
                session,
                operation="focus_complete",
                idempotency_key=key,
                request_hash=hash_a,
                now_utc=now,
            )
            assert missed is None

            stored = store_cached_response(
                session,
                operation="focus_complete",
                idempotency_key=key,
                request_hash=hash_a,
                response_status=200,
                response_body='{"credited_seconds":120}',
                now_utc=now,
            )
            assert stored.idempotency_key == key.lower()
            assert stored.expires_at == now + timedelta(days=IDEMPOTENCY_RETENTION_DAYS)

        # Identical replay returns exact status & body
        with immediate_transaction(engine) as session:
            replayed = lookup_cached_response(
                session,
                operation="focus_complete",
                idempotency_key=key.lower(),
                request_hash=hash_a,
                now_utc=now + timedelta(hours=1),
            )
            assert replayed is not None
            assert replayed.status_code == 200
            assert replayed.body == '{"credited_seconds":120}'

        # Mismatched payload -> 409 IDEMPOTENCY_KEY_CONFLICT
        with pytest.raises(ConflictError) as exc_payload:
            with immediate_transaction(engine) as session:
                lookup_cached_response(
                    session,
                    operation="focus_complete",
                    idempotency_key=key,
                    request_hash=hash_a_diff_payload,
                    now_utc=now + timedelta(hours=2),
                )
        assert exc_payload.value.status_code == 409
        assert exc_payload.value.code == "IDEMPOTENCY_KEY_CONFLICT"

        # Mismatched target resource -> 409 IDEMPOTENCY_KEY_CONFLICT
        with pytest.raises(ConflictError) as exc_target:
            with immediate_transaction(engine) as session:
                lookup_cached_response(
                    session,
                    operation="focus_complete",
                    idempotency_key=key,
                    request_hash=hash_b_same_payload,
                    now_utc=now + timedelta(hours=2),
                )
        assert exc_target.value.status_code == 409
        assert exc_target.value.code == "IDEMPOTENCY_KEY_CONFLICT"

        # Same key on another operation does not conflict
        other_op_hash = compute_request_hash(operation="focus_review", target_resource_id=target_a)
        with immediate_transaction(engine) as session:
            other_lookup = lookup_cached_response(
                session,
                operation="focus_review",
                idempotency_key=key,
                request_hash=other_op_hash,
                now_utc=now + timedelta(hours=2),
            )
            assert other_lookup is None

        engine.dispose()

    def test_seven_day_expiry_boundary_pruning_and_read_only_preservation(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_db(tmp_path, "expiry.db")
        engine = build_engine(db_url)
        session_factory = create_session_factory(engine)

        t0 = datetime(2026, 12, 19, 12, 0, 0, tzinfo=timezone.utc)
        expired_key = str(uuid4())
        fresh_key = str(uuid4())

        with immediate_transaction(engine) as session:
            store_cached_response(
                session,
                operation="focus_complete",
                idempotency_key=expired_key,
                request_hash=compute_request_hash(operation="focus_complete"),
                response_status=200,
                response_body='{"v":1}',
                now_utc=t0,
            )
            store_cached_response(
                session,
                operation="focus_complete",
                idempotency_key=fresh_key,
                request_hash=compute_request_hash(operation="focus_complete"),
                response_status=200,
                response_body='{"v":2}',
                now_utc=t0 + timedelta(days=1),
            )

        # Just before 7-day boundary: neither record pruned.
        before_boundary = t0 + timedelta(days=7) - timedelta(seconds=1)
        with immediate_transaction(engine) as session:
            deleted = prune_expired_records(session, now_utc=before_boundary)
            assert deleted == 0

        # Even past boundary, read_session never prunes expired rows.
        exact_boundary = t0 + timedelta(days=7)
        with read_session(session_factory) as ro_session:
            count_before = ro_session.execute(
                text("SELECT COUNT(*) FROM idempotency_records")
            ).scalar_one()
            assert count_before == 2

        # Write-path pruning at exact boundary (expires_at <= now_utc) removes only the expired record.
        with immediate_transaction(engine) as session:
            deleted_at_boundary = prune_expired_records(session, now_utc=exact_boundary)
            assert deleted_at_boundary == 1

        with read_session(session_factory) as ro_session:
            remaining = ro_session.query(IdempotencyRecord).all()
            assert len(remaining) == 1
            assert remaining[0].idempotency_key == fresh_key

        engine.dispose()

    def test_transaction_ownership_and_rollback_removes_both_business_write_and_record(
        self, tmp_path: Path
    ) -> None:
        db_url = _setup_db(tmp_path, "rollback.db")
        engine = build_engine(db_url)
        now = datetime(2026, 12, 19, 14, 0, 0, tzinfo=timezone.utc)
        key = str(uuid4())
        req_hash = compute_request_hash(operation="focus_start", payload={"title": "Study"})

        # No service-level commit happens inside store_cached_response; exception rolls back both.
        with pytest.raises(RuntimeError, match="business mutation failed"):
            with immediate_transaction(engine) as session:
                prune_expired_records(session, now_utc=now)
                assert (
                    lookup_cached_response(
                        session,
                        operation="focus_start",
                        idempotency_key=key,
                        request_hash=req_hash,
                        now_utc=now,
                        prune_expired=False,
                    )
                    is None
                )
                session.add(RewardPolicy(max_balance_seconds=4321, is_active=False))
                store_cached_response(
                    session,
                    operation="focus_start",
                    idempotency_key=key,
                    request_hash=req_hash,
                    response_status=201,
                    response_body='{"status":"created"}',
                    now_utc=now,
                )
                raise RuntimeError("business mutation failed")

        with engine.connect() as conn:
            policy_count = conn.execute(text("SELECT COUNT(*) FROM reward_policies")).scalar_one()
            idem_count = conn.execute(text("SELECT COUNT(*) FROM idempotency_records")).scalar_one()
            assert policy_count == 0
            assert idem_count == 0

        # When the caller transaction succeeds, both commit atomically.
        with immediate_transaction(engine) as session:
            session.add(RewardPolicy(max_balance_seconds=4321, is_active=False))
            store_cached_response(
                session,
                operation="focus_start",
                idempotency_key=key,
                request_hash=req_hash,
                response_status=201,
                response_body='{"status":"created"}',
                now_utc=now,
            )

        with engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM reward_policies")).scalar_one() == 1
            assert conn.execute(text("SELECT COUNT(*) FROM idempotency_records")).scalar_one() == 1

        engine.dispose()
