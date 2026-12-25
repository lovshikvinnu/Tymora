"""Focused Stage 3.3 PR D (T4) tests: entertainment session create, reads, and D1 resume."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
from threading import Barrier
from uuid import UUID, uuid4

from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.crypto import encrypt_device_secret, generate_device_secret
from app.core.exceptions import ConflictError
from app.core.security import REQUIRED_CUSTOM_HEADER
from app.core.time import utc_now
from app.database.session import immediate_transaction
from app.main import create_app
from app.models.debt import ExtensionAuthorization, EntertainmentExtensionRequest
from app.models.enforcement import EnforcementDevice, SessionCommand
from app.models.entertainment import (
    EntertainmentSession,
    EntertainmentSessionLease,
    EntertainmentSessionSegment,
)
from app.models.focus import FocusSession, FocusSessionSegment
from app.services import entertainment_service, wallet_service

BACKEND_DIR = Path(__file__).resolve().parents[1]
BROWSER_GET_HEADERS = {
    "Host": "127.0.0.1:8000",
    "Origin": "http://127.0.0.1:5173",
    "Sec-Fetch-Site": "same-origin",
}
BROWSER_MUT_HEADERS = {**BROWSER_GET_HEADERS, REQUIRED_CUSTOM_HEADER: "1"}
EMPTY_SHA256 = hashlib.sha256(b"[]").hexdigest()


def _setup_app(
    tmp_path: Path, *, allow_trusted_local_services: bool = False
) -> tuple[TestClient, str]:
    db_path = tmp_path / "ent_sessions.db"
    db_url = f"sqlite:///{db_path.as_posix()}"
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")
    settings = Settings(
        _env_file=None,
        env="test",
        database_url=db_url,
        allow_trusted_local_services=allow_trusted_local_services,
    )
    app = create_app(settings)
    return TestClient(app, base_url="http://127.0.0.1:8000"), db_url


def _seed_device(engine, *, status: str = "active", revoke_reason: str | None = None) -> UUID:
    now = utc_now()
    device_id = uuid4()
    cipher = encrypt_device_secret(
        plaintext=generate_device_secret(),
        master_key=b"\x22" * 32,
        key_id="master-v1",
        device_id=device_id,
    )
    with immediate_transaction(engine) as session:
        session.add(
            EnforcementDevice(
                id=device_id,
                display_name="PC",
                status=status,
                credential_ciphertext=cipher,
                credential_key_id="master-v1",
                credential_version=1,
                created_at=now,
                revoked_at=now if status == "revoked" else None,
                revoke_reason=revoke_reason if status == "revoked" else None,
                target_version=0,
                target_hash=EMPTY_SHA256,
            )
        )
    return device_id


def _seed_credits(engine, policy_id: UUID, seconds: int = 600) -> None:
    now = utc_now()
    with immediate_transaction(engine) as session:
        fs = FocusSession(
            id=uuid4(),
            policy_id=policy_id,
            title="Study",
            category="coding",
            session_mode="manual_online",
            status="completed",
            started_at=now - timedelta(minutes=10),
            ended_at=now,
            total_active_seconds=max(60, seconds // 2),
            reward_seconds_granted=seconds,
        )
        session.add(fs)
        session.flush()
        wallet_service.earn_credits_in_tx(
            session,
            focus_session_id=fs.id,
            policy_id=policy_id,
            requested_reward_seconds=seconds,
            idempotency_key=str(uuid4()),
            now_utc=now,
        )


def _seed_active_focus(engine, policy_id: UUID) -> UUID:
    now = utc_now()
    fs_id = uuid4()
    with immediate_transaction(engine) as session:
        session.add(
            FocusSession(
                id=fs_id,
                policy_id=policy_id,
                title="Active Work",
                category="coding",
                session_mode="manual_online",
                status="active",
                started_at=now,
                total_active_seconds=0,
            )
        )
        session.flush()
        session.add(
            FocusSessionSegment(
                id=uuid4(),
                focus_session_id=fs_id,
                segment_index=1,
                started_at=now,
            )
        )
    return fs_id


def _seed_paused_entertainment(engine, *, device_id: UUID | None) -> UUID:
    now = utc_now() - timedelta(minutes=5)
    ent_id = uuid4()
    with immediate_transaction(engine) as session:
        session.add(
            EntertainmentSession(
                id=ent_id,
                device_id=device_id,
                activity_label="Paused Video",
                status="paused",
                started_at=now,
                paused_at=now + timedelta(minutes=1),
                total_active_seconds=60,
                credits_deducted_seconds=60,
                overdraft_seconds=0,
                created_at=now,
                updated_at=now + timedelta(minutes=1),
            )
        )
        session.flush()
        session.add(
            EntertainmentSessionSegment(
                id=uuid4(),
                entertainment_session_id=ent_id,
                segment_index=1,
                started_at=now,
                ended_at=now + timedelta(minutes=1),
                duration_seconds=60,
                created_at=now,
            )
        )
    return ent_id


def _snapshot_counts(engine) -> dict[str, int]:
    tables = (
        "entertainment_sessions",
        "entertainment_session_segments",
        "entertainment_session_leases",
        "wallet_transactions",
        "credit_lots",
        "debt_lots",
        "idempotency_records",
    )
    with engine.connect() as conn:
        return {
            t: int(conn.execute(text(f'SELECT COUNT(*) FROM "{t}"')).scalar_one())
            for t in tables
        }


class TestEntertainmentSessionCreationAndReads:
    def test_start_read_only_queries_pagination_and_no_lease_issued(self, tmp_path: Path) -> None:
        client, _ = _setup_app(tmp_path)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            policy_id = client.app.state.default_policy_id  # type: ignore[attr-defined]
            device_id = _seed_device(engine)
            _seed_credits(engine, policy_id, seconds=600)

            # Empty current
            cur_empty = client.get("/api/v1/entertainment-sessions/current", headers=BROWSER_GET_HEADERS)
            assert cur_empty.status_code == 200
            assert cur_empty.json()["session"] is None

            # Start session (no client-supplied totals accepted)
            bad_extra = client.post(
                "/api/v1/entertainment-sessions",
                headers=BROWSER_MUT_HEADERS,
                json={"device_id": str(device_id), "activity_label": "YT", "total_active_seconds": 99},
            )
            assert bad_extra.status_code == 422

            start = client.post(
                "/api/v1/entertainment-sessions",
                headers=BROWSER_MUT_HEADERS,
                json={"device_id": str(device_id), "activity_label": "YouTube", "notes": "  chill  "},
            )
            assert start.status_code == 201
            body = start.json()
            assert body["status"] == "active"
            assert body["device_id"] == str(device_id)
            assert body["notes"] == "chill"
            assert body["total_active_seconds"] == 0
            assert body["credits_deducted_seconds"] == 0
            assert body["overdraft_seconds"] == 0
            assert len(body["segments"]) == 1
            assert body["segments"][0]["ended_at"] is None
            assert body["leases"] == []  # No lease issued in T4!
            assert body["active_command"] is None
            assert body["transition_pending"] is False
            ent_id = body["id"]

            # Seed one historical completed session for pagination order check
            t_old = utc_now() - timedelta(hours=2)
            old_id = uuid4()
            with immediate_transaction(engine) as s:
                s.add(
                    EntertainmentSession(
                        id=old_id,
                        device_id=device_id,
                        activity_label="Old Movie",
                        status="completed",
                        started_at=t_old,
                        ended_at=t_old + timedelta(minutes=30),
                        total_active_seconds=1800,
                        credits_deducted_seconds=1800,
                        overdraft_seconds=0,
                    )
                )

            # Read endpoints MUST NOT mutate database state
            before = _snapshot_counts(engine)
            cur = client.get("/api/v1/entertainment-sessions/current", headers=BROWSER_GET_HEADERS)
            assert cur.status_code == 200
            assert cur.json()["session"]["id"] == ent_id

            detail = client.get(f"/api/v1/entertainment-sessions/{ent_id}", headers=BROWSER_GET_HEADERS)
            assert detail.status_code == 200
            assert detail.json()["id"] == ent_id
            assert "credential_ciphertext" not in detail.text
            assert "hmac_secret" not in detail.text

            page = client.get(
                "/api/v1/entertainment-sessions?limit=1&offset=0",
                headers=BROWSER_GET_HEADERS,
            )
            assert page.status_code == 200
            assert page.json()["total"] == 2
            assert [i["id"] for i in page.json()["items"]] == [ent_id]

            page2 = client.get(
                "/api/v1/entertainment-sessions?limit=1&offset=1",
                headers=BROWSER_GET_HEADERS,
            )
            assert [i["id"] for i in page2.json()["items"]] == [str(old_id)]
            assert _snapshot_counts(engine) == before

            # Second open session rejected
            dup = client.post(
                "/api/v1/entertainment-sessions",
                headers=BROWSER_MUT_HEADERS,
                json={"device_id": str(device_id), "activity_label": "Gaming"},
            )
            assert dup.status_code == 409
            assert dup.json()["error"]["code"] == "ACTIVE_ENTERTAINMENT_SESSION_EXISTS"

            # Pause/Stop command routes exist as of PR F and require Idempotency-Key (422 when missing).
            assert (
                client.post(
                    f"/api/v1/entertainment-sessions/{ent_id}/pause",
                    headers=BROWSER_MUT_HEADERS,
                ).status_code
                == 422
            )
            assert (
                client.post(
                    f"/api/v1/entertainment-sessions/{ent_id}/stop",
                    headers=BROWSER_MUT_HEADERS,
                ).status_code
                == 422
            )
            # PR G recovery waiver route exists and requires Idempotency-Key + valid payload (422 when empty).
            assert (
                client.post(
                    f"/api/v1/entertainment-sessions/{ent_id}/recovery/waive",
                    headers=BROWSER_MUT_HEADERS,
                ).status_code
                == 422
            )

    def test_start_rejections_device_entitlement_adr010_and_concurrency(self, tmp_path: Path) -> None:
        client, _ = _setup_app(tmp_path)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            policy_id = client.app.state.default_policy_id  # type: ignore[attr-defined]
            active_dev = _seed_device(engine)
            revoked_dev = _seed_device(engine, status="revoked", revoke_reason="compromise")

            # No credits
            r_no_cred = client.post(
                "/api/v1/entertainment-sessions",
                headers=BROWSER_MUT_HEADERS,
                json={"device_id": str(active_dev), "activity_label": "YT"},
            )
            assert r_no_cred.status_code == 409
            assert r_no_cred.json()["error"]["code"] == "INSUFFICIENT_CREDITS"

            _seed_credits(engine, policy_id, seconds=300)

            # Missing & revoked device
            assert (
                client.post(
                    "/api/v1/entertainment-sessions",
                    headers=BROWSER_MUT_HEADERS,
                    json={"device_id": str(uuid4()), "activity_label": "YT"},
                ).status_code
                == 404
            )
            r_rev = client.post(
                "/api/v1/entertainment-sessions",
                headers=BROWSER_MUT_HEADERS,
                json={"device_id": str(revoked_dev), "activity_label": "YT"},
            )
            assert r_rev.status_code == 409
            assert r_rev.json()["error"]["code"] == "DEVICE_REVOKED"

            # ADR-010: active focus blocks entertainment start
            fs_id = _seed_active_focus(engine, policy_id)
            r_conflict = client.post(
                "/api/v1/entertainment-sessions",
                headers=BROWSER_MUT_HEADERS,
                json={"device_id": str(active_dev), "activity_label": "YT"},
            )
            assert r_conflict.status_code == 409
            assert r_conflict.json()["error"]["code"] == "CONFLICTING_ACTIVE_SESSION"

            # Clear active focus and test concurrent starts -> exactly 1 wins
            with immediate_transaction(engine) as s:
                fs = s.get(FocusSession, fs_id)
                assert fs is not None
                fs.status = "paused"
                fs.paused_at = utc_now()

            barrier = Barrier(4)

            def _start(idx: int) -> int:
                barrier.wait()
                try:
                    entertainment_service.start_entertainment_session(
                        engine, device_id=active_dev, activity_label=f"Race-{idx}"
                    )
                    return 201
                except ConflictError:
                    return 409

            with ThreadPoolExecutor(max_workers=4) as pool:
                outcomes = sorted(pool.map(_start, range(4)))
            assert outcomes == [201, 409, 409, 409]


class TestEntertainmentSessionResumeD1:
    def test_legacy_null_device_resume_requires_active_device_and_binds_atomically(
        self, tmp_path: Path
    ) -> None:
        client, _ = _setup_app(tmp_path)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            policy_id = client.app.state.default_policy_id  # type: ignore[attr-defined]
            dev = _seed_device(engine)
            ent_id = _seed_paused_entertainment(engine, device_id=None)
            _seed_credits(engine, policy_id, seconds=300)

            # Omitting device_id on legacy NULL-device session -> 422
            r_missing = client.post(
                f"/api/v1/entertainment-sessions/{ent_id}/resume",
                headers=BROWSER_MUT_HEADERS,
                json={},
            )
            assert r_missing.status_code == 422

            # ADR-010 conflict rolls back device binding atomically!
            fs_id = _seed_active_focus(engine, policy_id)
            r_adr = client.post(
                f"/api/v1/entertainment-sessions/{ent_id}/resume",
                headers=BROWSER_MUT_HEADERS,
                json={"device_id": str(dev)},
            )
            assert r_adr.status_code == 409
            assert r_adr.json()["error"]["code"] == "CONFLICTING_ACTIVE_SESSION"
            with Session(engine) as s:
                row = s.get(EntertainmentSession, ent_id)
                assert row is not None and row.device_id is None and row.status == "paused"

            with immediate_transaction(engine) as s:
                fs = s.get(FocusSession, fs_id)
                assert fs is not None
                fs.status = "paused"

            # Explicit active device binds and resumes atomically (segment #2 opened, no lease issued)
            r_ok = client.post(
                f"/api/v1/entertainment-sessions/{ent_id}/resume",
                headers=BROWSER_MUT_HEADERS,
                json={"device_id": str(dev)},
            )
            assert r_ok.status_code == 200
            body = r_ok.json()
            assert body["status"] == "active"
            assert body["device_id"] == str(dev)
            assert len(body["segments"]) == 2
            assert body["leases"] == []

    def test_bound_session_omission_exact_match_and_mismatch_409(self, tmp_path: Path) -> None:
        client, _ = _setup_app(tmp_path)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            policy_id = client.app.state.default_policy_id  # type: ignore[attr-defined]
            dev1 = _seed_device(engine)
            dev2 = _seed_device(engine)
            _seed_credits(engine, policy_id, seconds=300)

            # Different device -> 409 INVALID_STATE_TRANSITION (never reassign)
            ent_id = _seed_paused_entertainment(engine, device_id=dev1)
            r_diff = client.post(
                f"/api/v1/entertainment-sessions/{ent_id}/resume",
                headers=BROWSER_MUT_HEADERS,
                json={"device_id": str(dev2)},
            )
            assert r_diff.status_code == 409
            assert r_diff.json()["error"]["code"] == "INVALID_STATE_TRANSITION"

            # Omitting device_id succeeds
            r_omit = client.post(
                f"/api/v1/entertainment-sessions/{ent_id}/resume",
                headers=BROWSER_MUT_HEADERS,
            )
            assert r_omit.status_code == 200
            assert r_omit.json()["status"] == "active"
            assert r_omit.json()["device_id"] == str(dev1)

            # Exact match succeeds on a second paused session
            with immediate_transaction(engine) as s:
                row = s.get(EntertainmentSession, ent_id)
                assert row is not None
                row.status = "completed"
                row.ended_at = utc_now()
            ent2_id = _seed_paused_entertainment(engine, device_id=dev1)
            r_exact = client.post(
                f"/api/v1/entertainment-sessions/{ent2_id}/resume",
                headers=BROWSER_MUT_HEADERS,
                json={"device_id": str(dev1)},
            )
            assert r_exact.status_code == 200
            assert r_exact.json()["device_id"] == str(dev1)

    def test_resume_blocked_by_unresolved_lease_or_command_and_allows_extension_entitlement(
        self, tmp_path: Path
    ) -> None:
        client, _ = _setup_app(tmp_path)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            dev = _seed_device(engine)
            ent_id = _seed_paused_entertainment(engine, device_id=dev)
            now = utc_now()

            # Add active extension authorization (no wallet credits!)
            with immediate_transaction(engine) as s:
                ent_policy_id = s.execute(
                    text("SELECT id FROM entertainment_policies WHERE is_active = 1")
                ).scalar_one()
                reward_policy_id = s.execute(
                    text("SELECT id FROM reward_policies WHERE is_active = 1")
                ).scalar_one()
                req_id = uuid4()
                s.add(
                    EntertainmentExtensionRequest(
                        id=req_id,
                        entertainment_session_id=ent_id,
                        policy_id=UUID(ent_policy_id) if isinstance(ent_policy_id, str) else ent_policy_id,
                        reward_policy_id=UUID(reward_policy_id) if isinstance(reward_policy_id, str) else reward_policy_id,
                        requested_seconds=300,
                        quoted_outstanding_debt_seconds=300,
                        quoted_productive_repayment_seconds=150,
                        created_at=now,
                        expires_at=now + timedelta(minutes=5),
                    )
                )
                s.flush()
                auth_id = uuid4()
                s.add(
                    ExtensionAuthorization(
                        id=auth_id,
                        request_id=req_id,
                        entertainment_session_id=ent_id,
                        policy_id=UUID(ent_policy_id) if isinstance(ent_policy_id, str) else ent_policy_id,
                        approved_seconds=300,
                        consumed_seconds=0,
                        released_seconds=0,
                        status="active",
                        idempotency_key=str(uuid4()),
                        confirmed_at=now,
                    )
                )
                s.flush()
                lease_id = uuid4()
                s.add(
                    EntertainmentSessionLease(
                        id=lease_id,
                        device_id=dev,
                        entertainment_session_id=ent_id,
                        extension_authorization_id=auth_id,
                        sequence_number=1,
                        entitlement_type="extension",
                        authorized_seconds=30,
                        status="unsettled_missing",
                        issued_at=now - timedelta(seconds=60),
                        expires_at=now - timedelta(seconds=30),
                    )
                )

            # Unresolved lease blocks resume
            r_lease = client.post(
                f"/api/v1/entertainment-sessions/{ent_id}/resume",
                headers=BROWSER_MUT_HEADERS,
            )
            assert r_lease.status_code == 409
            assert r_lease.json()["error"]["code"] == "LEASE_UNRECONCILED"

            # Settle lease, insert unresolved command -> blocks resume
            with immediate_transaction(engine) as s:
                lease = s.get(EntertainmentSessionLease, lease_id)
                assert lease is not None
                lease.status = "cancelled"
                s.add(
                    SessionCommand(
                        id=uuid4(),
                        entertainment_session_id=ent_id,
                        device_id=dev,
                        lease_id=None,
                        sequence_number=1,
                        command_type="pause",
                        status="pending",
                        idempotency_key=str(uuid4()),
                        request_hash="a" * 64,
                        created_at=now,
                    )
                )
            r_cmd = client.post(
                f"/api/v1/entertainment-sessions/{ent_id}/resume",
                headers=BROWSER_MUT_HEADERS,
            )
            assert r_cmd.status_code == 409
            assert r_cmd.json()["error"]["code"] == "INVALID_STATE_TRANSITION"

            # Resolve command -> resume succeeds using unused extension authorization!
            with immediate_transaction(engine) as s:
                cmd = s.execute(select(SessionCommand)).scalar_one()
                cmd.status = "waived"
                cmd.resolved_at = now
            r_ext_ok = client.post(
                f"/api/v1/entertainment-sessions/{ent_id}/resume",
                headers=BROWSER_MUT_HEADERS,
            )
            assert r_ext_ok.status_code == 200
            assert r_ext_ok.json()["status"] == "active"

    def test_current_session_selection_with_historical_multiple_open_rows(
        self, tmp_path: Path
    ) -> None:
        from sqlalchemy.exc import IntegrityError

        client, _ = _setup_app(tmp_path)
        with client:
            engine = client.app.state.db_engine  # type: ignore[attr-defined]
            dev = _seed_device(engine)
            t_older = utc_now() - timedelta(hours=1)
            t_newer = utc_now() - timedelta(minutes=5)
            older_id = uuid4()
            newer_id = uuid4()

            with immediate_transaction(engine) as s:
                s.add(
                    EntertainmentSession(
                        id=older_id,
                        device_id=dev,
                        activity_label="Older Open",
                        status="paused",
                        started_at=t_older,
                        paused_at=t_older + timedelta(minutes=1),
                        total_active_seconds=0,
                        credits_deducted_seconds=0,
                        overdraft_seconds=0,
                    )
                )

            # Single-open partial unique index prevents normal insertion of a second open row.
            with pytest.raises(IntegrityError):
                with immediate_transaction(engine) as s:
                    s.add(
                        EntertainmentSession(
                            id=newer_id,
                            device_id=dev,
                            activity_label="Newer Open",
                            status="active",
                            started_at=t_newer,
                            total_active_seconds=0,
                            credits_deducted_seconds=0,
                            overdraft_seconds=0,
                        )
                    )

            # Simulate historical/corrupted multi-open state on an isolated test DB and confirm
            # GET /current deterministically returns the newest open row (started_at DESC, id DESC).
            with engine.begin() as conn:
                conn.exec_driver_sql("DROP INDEX uq_entertainment_sessions_single_open")
            with immediate_transaction(engine) as s:
                s.add(
                    EntertainmentSession(
                        id=newer_id,
                        device_id=dev,
                        activity_label="Newer Open",
                        status="active",
                        started_at=t_newer,
                        total_active_seconds=0,
                        credits_deducted_seconds=0,
                        overdraft_seconds=0,
                    )
                )
            before = _snapshot_counts(engine)
            cur = client.get(
                "/api/v1/entertainment-sessions/current",
                headers=BROWSER_GET_HEADERS,
            )
            assert cur.status_code == 200
            assert cur.json()["session"]["id"] == str(newer_id)
            assert _snapshot_counts(engine) == before
