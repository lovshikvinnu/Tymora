"""Tests for Slice G: independent SQLite WAL store, migrations, integrity, outbox, and Windows ACLs."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import sys
from threading import Barrier
from uuid import uuid4

import pytest

from tymora_agent.platform.windows_acl import (
    ACCESS_ALLOWED_ACE_TYPE,
    ACCESS_DENIED_ACE_TYPE,
    FILE_ALL_ACCESS,
    INHERITED_ACE,
    AceInfo,
    AclProtectionError,
    DaclSnapshot,
    get_current_user_sid,
    parse_raw_ace,
    protect_directory_current_user,
    verify_owner_only_acl,
)
from tymora_agent.storage import (
    CURRENT_SCHEMA_VERSION,
    SQLITE_BUSY_TIMEOUT_MS,
    AgentDatabase,
    CorruptDatabaseError,
    DuplicateLeaseReportError,
    ImmutableOutboxError,
    UnsupportedSchemaVersionError,
    get_schema_version,
)
from tymora_agent.storage import repository


def test_db_init_pragmas_schema_version_and_no_wallet_or_debt_tables(tmp_path: Path) -> None:
    db_path = tmp_path / "agent" / "agent.db"
    with AgentDatabase(db_path, enforce_windows_acl=False) as db:
        conn = db.get_connection()
        assert str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower() == "wal"
        assert int(conn.execute("PRAGMA foreign_keys").fetchone()[0]) == 1
        assert int(conn.execute("PRAGMA busy_timeout").fetchone()[0]) == SQLITE_BUSY_TIMEOUT_MS
        assert int(conn.execute("PRAGMA synchronous").fetchone()[0]) == 2  # FULL
        assert get_schema_version(conn) == CURRENT_SCHEMA_VERSION

        tables = {
            str(row[0])
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        }
        assert {"agent_metadata", "recovery_journal", "report_outbox"}.issubset(tables)
        # Wallet and debt tables belong exclusively to the backend.
        for forbidden in (
            "wallet_transactions",
            "credit_lots",
            "wallet_allocations",
            "debt_lots",
            "extension_authorizations",
        ):
            assert forbidden not in tables

    # Re-opening is idempotent and preserves schema version.
    with AgentDatabase(db_path, enforce_windows_acl=False) as db2:
        assert get_schema_version(db2.get_connection()) == CURRENT_SCHEMA_VERSION


def test_unsupported_future_schema_version_rejected_without_modification(tmp_path: Path) -> None:
    db_path = tmp_path / "future" / "agent.db"
    with AgentDatabase(db_path, enforce_windows_acl=False) as db:
        with db.immediate_transaction() as conn:
            repository.set_metadata(conn, key="agent_id", value="keep-me")
        db.get_connection().execute(f"PRAGMA user_version = {CURRENT_SCHEMA_VERSION + 5}")

    with pytest.raises(UnsupportedSchemaVersionError):
        AgentDatabase(db_path, enforce_windows_acl=False).initialize()

    # Original metadata and future version remain completely untouched.
    raw = sqlite3.connect(str(db_path))
    try:
        assert int(raw.execute("PRAGMA user_version").fetchone()[0]) == CURRENT_SCHEMA_VERSION + 5
        assert raw.execute("SELECT value FROM agent_metadata WHERE key = 'agent_id'").fetchone()[0] == "keep-me"
    finally:
        raw.close()


def test_transaction_commit_rollback_and_metadata_secret_guard(tmp_path: Path) -> None:
    db_path = tmp_path / "tx" / "agent.db"
    with AgentDatabase(db_path, enforce_windows_acl=False) as db:
        with db.immediate_transaction() as conn:
            repository.set_metadata(conn, key="last_sync_status", value="clean")
        assert repository.get_metadata(db.get_connection(), "last_sync_status") == "clean"

        # Rollback preserves prior state.
        with pytest.raises(RuntimeError, match="abort"):
            with db.immediate_transaction() as conn:
                repository.set_metadata(conn, key="last_sync_status", value="dirty")
                raise RuntimeError("abort")
        assert repository.get_metadata(db.get_connection(), "last_sync_status") == "clean"

        # Secret/credential keys forbidden by CHECK constraint.
        for bad_key in ("hmac_secret", "device_credential", "enrollment_token", "private_key"):
            with pytest.raises(sqlite3.IntegrityError):
                with db.immediate_transaction() as conn:
                    repository.set_metadata(conn, key=bad_key, value="never-store-this")


def test_concurrent_write_serialization_across_connections(tmp_path: Path) -> None:
    db_path = tmp_path / "conc" / "agent.db"
    db = AgentDatabase(db_path, enforce_windows_acl=False)
    db.initialize()
    db.close()

    barrier = Barrier(4)

    def _worker(idx: int) -> str:
        conn = db.connect()
        try:
            barrier.wait()
            with db.immediate_transaction(connection=conn):
                repository.append_journal_entry(
                    conn,
                    event_type="concurrent_probe",
                    state="pending",
                    reference_id=f"ref-{idx}",
                )
            return f"ok-{idx}"
        finally:
            conn.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(_worker, range(4)))
    assert sorted(results) == [f"ok-{i}" for i in range(4)]

    with AgentDatabase(db_path, enforce_windows_acl=False) as verify_db:
        entries = repository.list_journal_entries(verify_db.get_connection())
        assert len(entries) == 4


def test_recovery_journal_append_only_immutability(tmp_path: Path) -> None:
    db_path = tmp_path / "journal" / "agent.db"
    with AgentDatabase(db_path, enforce_windows_acl=False) as db:
        with db.immediate_transaction() as conn:
            row_id = repository.append_journal_entry(
                conn,
                event_type="startup_reconciliation",
                state="pending",
                reference_id="lease-abc",
                details_json='{"step":"init"}',
            )
        assert row_id >= 1
        with pytest.raises(sqlite3.DatabaseError, match="append-only; UPDATE is prohibited"):
            with db.immediate_transaction() as conn:
                conn.execute("UPDATE recovery_journal SET state = 'resolved' WHERE id = ?", (row_id,))
        with pytest.raises(sqlite3.DatabaseError, match="append-only; DELETE is prohibited"):
            with db.immediate_transaction() as conn:
                conn.execute("DELETE FROM recovery_journal WHERE id = ?", (row_id,))


def test_outbox_uniqueness_immutability_retry_and_acknowledgement(tmp_path: Path) -> None:
    db_path = tmp_path / "outbox" / "agent.db"
    lease_1 = str(uuid4())
    lease_2 = str(uuid4())
    idem_1 = str(uuid4())
    payload = '{"reported_active_seconds":30,"sequence_number":1}'

    with AgentDatabase(db_path, enforce_windows_acl=False) as db:
        with db.immediate_transaction() as conn:
            rec = repository.enqueue_outbox_report(
                conn,
                lease_id=lease_1,
                idempotency_key=idem_1,
                request_body=payload,
                created_at="2026-12-26T10:00:00Z",
            )
        assert rec.status == "pending"
        assert rec.request_body == payload
        assert rec.retry_count == 0
        assert rec.acknowledged_at is None

        # Duplicate lease_id rejected.
        with pytest.raises(DuplicateLeaseReportError):
            with db.immediate_transaction() as conn:
                repository.enqueue_outbox_report(
                    conn,
                    lease_id=lease_1,
                    idempotency_key=str(uuid4()),
                    request_body=payload,
                )

        # Duplicate idempotency_key rejected.
        with pytest.raises(DuplicateLeaseReportError):
            with db.immediate_transaction() as conn:
                repository.enqueue_outbox_report(
                    conn,
                    lease_id=lease_2,
                    idempotency_key=idem_1,
                    request_body=payload,
                )

        # SQLite triggers block mutating lease_id, idempotency_key, request_body, created_at, or DELETE.
        for bad_sql, params in (
            ("UPDATE report_outbox SET request_body = '{}' WHERE lease_id = ?", (lease_1,)),
            ("UPDATE report_outbox SET idempotency_key = 'other' WHERE lease_id = ?", (lease_1,)),
            ("UPDATE report_outbox SET created_at = '2020-01-01T00:00:00Z' WHERE lease_id = ?", (lease_1,)),
            ("DELETE FROM report_outbox WHERE lease_id = ?", (lease_1,)),
        ):
            with pytest.raises(sqlite3.DatabaseError):
                with db.immediate_transaction() as conn:
                    conn.execute(bad_sql, params)

        # Retry metadata updates cleanly without changing payload/idempotency identity.
        with db.immediate_transaction() as conn:
            retried = repository.record_outbox_retry(
                conn,
                lease_id=lease_1,
                last_error_code="NETWORK_TIMEOUT",
                last_attempt_at="2026-12-26T10:00:05Z",
                next_retry_at="2026-12-26T10:00:10Z",
            )
        assert retried.retry_count == 1
        assert retried.request_body == payload
        assert retried.idempotency_key == idem_1
        assert retried.last_error_code == "NETWORK_TIMEOUT"

        # Acknowledge is idempotent and preserves original payload.
        with db.immediate_transaction() as conn:
            ack1 = repository.mark_outbox_acknowledged(
                conn,
                lease_id=lease_1,
                acknowledged_at="2026-12-26T10:00:12Z",
            )
            ack2 = repository.mark_outbox_acknowledged(
                conn,
                lease_id=lease_1,
                acknowledged_at="2026-12-26T10:05:00Z",
            )
        assert ack1.status == "acknowledged"
        assert ack1.acknowledged_at == "2026-12-26T10:00:12Z"
        assert ack2.acknowledged_at == ack1.acknowledged_at
        assert ack1.request_body == payload
        assert repository.list_pending_outbox_reports(db.get_connection()) == []

        # Cannot record retry or needs_attention after acknowledgement.
        with pytest.raises(ImmutableOutboxError):
            with db.immediate_transaction() as conn:
                repository.record_outbox_retry(conn, lease_id=lease_1, last_error_code="LATE")
        with pytest.raises(ImmutableOutboxError):
            with db.immediate_transaction() as conn:
                repository.mark_outbox_needs_attention(conn, lease_id=lease_1, last_error_code="LATE")

        # CHECK constraint rejects status='acknowledged' with NULL acknowledged_at.
        with pytest.raises(sqlite3.IntegrityError):
            with db.immediate_transaction() as conn:
                conn.execute(
                    "INSERT INTO report_outbox (lease_id, idempotency_key, request_body, created_at, status) "
                    "VALUES (?, ?, '{}', '2026-12-26T10:00:00Z', 'acknowledged')",
                    (str(uuid4()), str(uuid4())),
                )


def test_corrupt_database_preserved_untouched_and_fails_closed(tmp_path: Path) -> None:
    # Case 1: garbage bytes / invalid header
    corrupt_path = tmp_path / "corrupt" / "agent.db"
    corrupt_path.parent.mkdir(parents=True, exist_ok=True)
    garbage = b"NOT_A_VALID_SQLITE_DATABASE_CONTENT_12345"
    corrupt_path.write_bytes(garbage)

    with pytest.raises(CorruptDatabaseError):
        AgentDatabase(corrupt_path, enforce_windows_acl=False).initialize()
    assert corrupt_path.read_bytes() == garbage  # preserved byte-for-byte!

    # Case 2: empty file
    empty_path = tmp_path / "empty" / "agent.db"
    empty_path.parent.mkdir(parents=True, exist_ok=True)
    empty_path.write_bytes(b"")
    with pytest.raises(CorruptDatabaseError):
        AgentDatabase(empty_path, enforce_windows_acl=False).initialize()
    assert empty_path.exists() and empty_path.stat().st_size == 0

    # Case 3: truncated header
    trunc_path = tmp_path / "trunc" / "agent.db"
    trunc_path.parent.mkdir(parents=True, exist_ok=True)
    trunc_path.write_bytes(b"SQLite")
    with pytest.raises(CorruptDatabaseError):
        AgentDatabase(trunc_path, enforce_windows_acl=False).initialize()
    assert trunc_path.read_bytes() == b"SQLite"


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="Windows-native NTFS ACL test")
def test_windows_restrictive_owner_only_acl_applied_and_verified(tmp_path: Path) -> None:
    agent_dir = tmp_path / "protected_agent"
    db_path = agent_dir / "agent.db"
    sid = get_current_user_sid()

    with AgentDatabase(db_path, enforce_windows_acl=True) as db:
        assert db.owner_sid == sid
        verify_owner_only_acl(agent_dir, expected_sid=sid)
        verify_owner_only_acl(db_path, expected_sid=sid)

    # Log dir can be protected identically.
    log_dir = agent_dir / "logs"
    protect_directory_current_user(log_dir, sid=sid)
    verify_owner_only_acl(log_dir, expected_sid=sid)


def test_acl_failure_after_db_init_closes_connection_and_preserves_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR #36 review fix: ACL failure post-migration closes connection, clears _conn, and preserves DB/WAL/SHM."""
    import tymora_agent.storage.database as db_mod

    db_path = tmp_path / "acl_fail" / "agent.db"
    # Pre-create a valid migrated DB with metadata so we prove it is preserved untouched.
    with AgentDatabase(db_path, enforce_windows_acl=False) as seed_db:
        with seed_db.immediate_transaction() as conn:
            repository.set_metadata(conn, key="agent_note", value="preserve-me")
    db_bytes_before = db_path.read_bytes()

    monkeypatch.setattr(db_mod.sys, "platform", "win32")
    monkeypatch.setattr(db_mod, "protect_directory_current_user", lambda _p: "S-1-5-21-1-2-3-1000")

    def _fail_file_acl(_path: Path, *, sid: str | None = None) -> str:
        raise AclProtectionError("simulated ACL failure")

    monkeypatch.setattr(db_mod, "protect_file_current_user", _fail_file_acl)

    failing_db = AgentDatabase(db_path, enforce_windows_acl=True)
    with pytest.raises(AclProtectionError, match="simulated ACL failure"):
        failing_db.initialize()

    assert failing_db.is_open is False
    assert failing_db._conn is None
    assert db_path.exists()
    assert db_path.read_bytes() == db_bytes_before
    # Confirm database remains readable and intact.
    with AgentDatabase(db_path, enforce_windows_acl=False) as check_db:
        assert repository.get_metadata(check_db.get_connection(), "agent_note") == "preserve-me"


def test_verify_owner_only_acl_rejects_unexpected_principals_inherited_aces_and_unprotected_dacl(
    tmp_path: Path,
) -> None:
    """PR #36 review fix: locale-independent DACL verification checks SIDs, inheritance, and protection."""
    owner = "S-1-5-21-111-222-333-1001"
    other = "S-1-5-32-545"  # BUILTIN\Users
    target = tmp_path / "sample.db"

    # Valid protected owner-only DACL passes.
    good = DaclSnapshot(
        protected=True,
        aces=(AceInfo(ace_type=ACCESS_ALLOWED_ACE_TYPE, ace_flags=0, mask=FILE_ALL_ACCESS, sid=owner),),
    )
    verify_owner_only_acl(target, expected_sid=owner, inspector=lambda _p: good)

    # Unexpected principal SID rejected.
    with pytest.raises(AclProtectionError, match="Unexpected principal SID"):
        verify_owner_only_acl(
            target,
            expected_sid=owner,
            inspector=lambda _p: DaclSnapshot(
                protected=True,
                aces=(
                    AceInfo(ace_type=ACCESS_ALLOWED_ACE_TYPE, ace_flags=0, mask=FILE_ALL_ACCESS, sid=owner),
                    AceInfo(ace_type=ACCESS_ALLOWED_ACE_TYPE, ace_flags=0, mask=FILE_ALL_ACCESS, sid=other),
                ),
            ),
        )

    # Inherited ACE rejected.
    with pytest.raises(AclProtectionError, match="Inherited ACE detected"):
        verify_owner_only_acl(
            target,
            expected_sid=owner,
            inspector=lambda _p: DaclSnapshot(
                protected=True,
                aces=(
                    AceInfo(
                        ace_type=ACCESS_ALLOWED_ACE_TYPE,
                        ace_flags=INHERITED_ACE,
                        mask=FILE_ALL_ACCESS,
                        sid=owner,
                    ),
                ),
            ),
        )

    # Unprotected DACL rejected.
    with pytest.raises(AclProtectionError, match="SE_DACL_PROTECTED"):
        verify_owner_only_acl(
            target,
            expected_sid=owner,
            inspector=lambda _p: DaclSnapshot(
                protected=False,
                aces=(AceInfo(ace_type=ACCESS_ALLOWED_ACE_TYPE, ace_flags=0, mask=FILE_ALL_ACCESS, sid=owner),),
            ),
        )

    # NULL/empty DACL rejected.
    with pytest.raises(AclProtectionError, match="empty or NULL"):
        verify_owner_only_acl(
            target,
            expected_sid=owner,
            inspector=lambda _p: DaclSnapshot(protected=True, aces=()),
        )

    # Missing full-control mask rejected.
    with pytest.raises(AclProtectionError, match="full-control ACE"):
        verify_owner_only_acl(
            target,
            expected_sid=owner,
            inspector=lambda _p: DaclSnapshot(
                protected=True,
                aces=(AceInfo(ace_type=ACCESS_ALLOWED_ACE_TYPE, ace_flags=0, mask=0x00120089, sid=owner),),
            ),
        )


def _encode_sid(identifier_authority: int, sub_authorities: list[int], *, revision: int = 1) -> bytes:
    out = bytearray([revision, len(sub_authorities)])
    out.extend(identifier_authority.to_bytes(6, byteorder="big"))
    for sa in sub_authorities:
        out.extend(sa.to_bytes(4, byteorder="little"))
    return bytes(out)


def _encode_ace(ace_type: int, ace_flags: int, mask: int, sid_bytes: bytes, *, declared_size: int | None = None) -> bytes:
    body = mask.to_bytes(4, byteorder="little") + sid_bytes
    size = len(body) + 4 if declared_size is None else declared_size
    return bytes([ace_type, ace_flags]) + size.to_bytes(2, byteorder="little") + body


def test_parse_raw_ace_layouts_unsupported_types_truncation_and_malformed_sids(tmp_path: Path) -> None:
    """PR #36 final review fix: header-first bounds-checked ACE parsing fails closed safely."""
    owner_sid_bytes = _encode_sid(5, [21, 111, 222, 333, 1001])
    expected_owner_sid = "S-1-5-21-111-222-333-1001"
    target = tmp_path / "ace_check.db"

    # 1. Valid ACCESS_ALLOWED ACE passes parser and verifier.
    allow_raw = _encode_ace(ACCESS_ALLOWED_ACE_TYPE, 0, FILE_ALL_ACCESS, owner_sid_bytes)
    parsed_allow = parse_raw_ace(allow_raw)
    assert parsed_allow == AceInfo(
        ace_type=ACCESS_ALLOWED_ACE_TYPE,
        ace_flags=0,
        mask=FILE_ALL_ACCESS,
        sid=expected_owner_sid,
    )
    verify_owner_only_acl(
        target,
        expected_sid=expected_owner_sid,
        inspector=lambda _p: DaclSnapshot(protected=True, aces=(parsed_allow,)),
    )

    # 2. Valid ACCESS_DENIED ACE parses cleanly and MUST NOT count as owner full control.
    deny_raw = _encode_ace(ACCESS_DENIED_ACE_TYPE, 0, FILE_ALL_ACCESS, owner_sid_bytes)
    parsed_deny = parse_raw_ace(deny_raw)
    assert parsed_deny == AceInfo(
        ace_type=ACCESS_DENIED_ACE_TYPE,
        ace_flags=0,
        mask=FILE_ALL_ACCESS,
        sid=expected_owner_sid,
    )
    with pytest.raises(AclProtectionError, match="Unexpected ACE type 1"):
        verify_owner_only_acl(
            target,
            expected_sid=expected_owner_sid,
            inspector=lambda _p: DaclSnapshot(protected=True, aces=(parsed_deny,)),
        )

    # 3. Unsupported ACE types (e.g., SYSTEM_AUDIT=2, ACCESS_ALLOWED_OBJECT=5) fail closed.
    for bad_type in (2, 5, 6, 9, 255):
        raw_bad = _encode_ace(bad_type, 0, FILE_ALL_ACCESS, owner_sid_bytes)
        with pytest.raises(AclProtectionError, match=f"Unsupported Windows ACE type {bad_type}"):
            parse_raw_ace(raw_bad)

    # 4. Invalid / truncated ACE sizes fail safely.
    with pytest.raises(AclProtectionError, match="Truncated ACE header"):
        parse_raw_ace(b"\x00\x00")
    with pytest.raises(AclProtectionError, match="Invalid ACE size 2"):
        parse_raw_ace(bytes([ACCESS_ALLOWED_ACE_TYPE, 0, 2, 0]))
    with pytest.raises(AclProtectionError, match="Truncated ACE buffer"):
        parse_raw_ace(_encode_ace(ACCESS_ALLOWED_ACE_TYPE, 0, FILE_ALL_ACCESS, owner_sid_bytes, declared_size=64))
    with pytest.raises(AclProtectionError, match="smaller than minimum"):
        parse_raw_ace(bytes([ACCESS_ALLOWED_ACE_TYPE, 0, 12, 0]) + b"\x00" * 8)

    # 5. Malformed / truncated SID data fails safely.
    bad_rev_sid = _encode_sid(5, [18], revision=2)
    with pytest.raises(AclProtectionError, match="unsupported revision 2"):
        parse_raw_ace(_encode_ace(ACCESS_ALLOWED_ACE_TYPE, 0, FILE_ALL_ACCESS, bad_rev_sid))

    too_many_sa_sid = bytes([1, 16]) + (5).to_bytes(6, "big")
    with pytest.raises(AclProtectionError, match="sub-authority count 16 invalid"):
        parse_raw_ace(_encode_ace(ACCESS_ALLOWED_ACE_TYPE, 0, FILE_ALL_ACCESS, too_many_sa_sid))

    truncated_sid = bytes([1, 3]) + (5).to_bytes(6, "big") + b"\x00" * 4  # claims 3 sub-auths (12B), has 4B
    with pytest.raises(AclProtectionError, match="Truncated SID data"):
        parse_raw_ace(_encode_ace(ACCESS_ALLOWED_ACE_TYPE, 0, FILE_ALL_ACCESS, truncated_sid))

    # 6. Custom converter returning malformed SID string rejected.
    with pytest.raises(AclProtectionError, match="Malformed SID string"):
        parse_raw_ace(allow_raw, sid_converter=lambda _b: "NOT-A-SID")
