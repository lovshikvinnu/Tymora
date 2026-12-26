"""Tests for Slice H: DPAPI credential custody and atomic encrypted credential store."""

from __future__ import annotations

import logging
import os
from pathlib import Path
import struct
import sys
from uuid import uuid4

import pytest

from tymora_agent.logging_setup import close_logging, configure_logging
from tymora_agent.config import AgentConfig
from tymora_agent.platform.windows_acl import get_current_user_sid, verify_owner_only_acl
from tymora_agent.security import (
    CRYPTPROTECT_UI_FORBIDDEN,
    MAX_DPAPI_DATA_BYTES,
    CorruptCredentialError,
    CredentialPersistenceError,
    CredentialRollbackFailedError,
    CredentialStore,
    CredentialStoreError,
    DeviceCredential,
    DpapiOperationError,
    DpapiProtector,
)
from tymora_agent.security.dpapi import CRYPTPROTECT_LOCAL_MACHINE
from tymora_agent.security.credential_store import (
    ENVELOPE_MAGIC,
    ENVELOPE_VERSION,
    CredentialNotFoundError,
)


class _FakeDpapiApi:
    """Deterministic XOR-tagged DPAPI stub verifying flags and size checks."""

    def __init__(self, *, fail_protect: bool = False, fail_unprotect: bool = False) -> None:
        self.fail_protect = fail_protect
        self.fail_unprotect = fail_unprotect
        self.seen_protect_flags: list[int] = []
        self.seen_unprotect_flags: list[int] = []

    def protect(self, plaintext: bytes, *, flags: int, description: str) -> bytes:
        self.seen_protect_flags.append(flags)
        if self.fail_protect:
            raise DpapiOperationError("simulated protect failure")
        return b"STUB:" + bytes(b ^ 0x5A for b in plaintext)

    def unprotect(self, ciphertext: bytes, *, flags: int) -> bytes:
        self.seen_unprotect_flags.append(flags)
        if self.fail_unprotect or not ciphertext.startswith(b"STUB:"):
            raise DpapiOperationError("simulated unprotect failure")
        return bytes(b ^ 0x5A for b in ciphertext[5:])


def test_dpapi_protector_flags_and_size_bounds() -> None:
    api = _FakeDpapiApi()
    protector = DpapiProtector(api=api)

    blob = protector.protect(b"hello-world")
    assert api.seen_protect_flags == [CRYPTPROTECT_UI_FORBIDDEN]
    assert not (api.seen_protect_flags[0] & CRYPTPROTECT_LOCAL_MACHINE)

    out = protector.unprotect(blob)
    assert out == b"hello-world"
    assert api.seen_unprotect_flags == [CRYPTPROTECT_UI_FORBIDDEN]

    with pytest.raises(DpapiOperationError):
        protector.protect(b"")
    with pytest.raises(DpapiOperationError):
        protector.protect(b"x" * (MAX_DPAPI_DATA_BYTES + 1))
    with pytest.raises(DpapiOperationError):
        protector.unprotect(b"")
    with pytest.raises(DpapiOperationError):
        protector.unprotect(b"x" * (MAX_DPAPI_DATA_BYTES + 1))


def test_credential_store_save_load_metadata_redaction_and_delete(tmp_path: Path) -> None:
    api = _FakeDpapiApi()
    store = CredentialStore(
        tmp_path / "agent",
        protector=DpapiProtector(api=api),
        enforce_windows_acl=False,
    )
    device_id = str(uuid4())
    secret = os.urandom(32)

    meta_empty = store.inspect_metadata()
    assert meta_empty.exists is False
    with pytest.raises(CredentialNotFoundError):
        store.load_credential()

    saved_meta = store.save_credential(device_id=device_id, hmac_secret=secret)
    assert saved_meta.exists is True
    assert saved_meta.envelope_version == ENVELOPE_VERSION
    assert saved_meta.protected_blob_size is not None and saved_meta.protected_blob_size > 0

    # Non-secret metadata inspection never triggers DPAPI unprotect.
    api.seen_unprotect_flags.clear()
    inspected = store.inspect_metadata()
    assert inspected == saved_meta
    assert api.seen_unprotect_flags == []

    # Secret never appears in raw file bytes or repr.
    assert secret not in store.path.read_bytes()
    loaded = store.load_credential()
    assert loaded.device_id == device_id
    assert loaded.hmac_secret == secret
    assert "REDACTED" in repr(loaded)
    assert secret.hex() not in repr(loaded)

    # Delete requires explicit owner authorization.
    with pytest.raises(CredentialStoreError):
        store.delete_credential(authorized_by_owner=False)
    assert store.path.exists()
    assert store.delete_credential(authorized_by_owner=True) is True
    assert store.delete_credential(authorized_by_owner=True) is False
    assert not store.path.exists()


def test_credential_store_rejects_corrupt_truncated_unsupported_and_invalid_inputs(tmp_path: Path) -> None:
    api = _FakeDpapiApi()
    store = CredentialStore(
        tmp_path / "agent",
        protector=DpapiProtector(api=api),
        enforce_windows_acl=False,
    )
    store.path.parent.mkdir(parents=True, exist_ok=True)
    device_id = str(uuid4())
    secret = os.urandom(32)

    # Invalid inputs rejected before writing.
    with pytest.raises(CredentialPersistenceError):
        store.save_credential(device_id=device_id, hmac_secret=b"too-short")
    with pytest.raises(CredentialPersistenceError):
        store.save_credential(device_id="not-a-uuid", hmac_secret=secret)
    with pytest.raises(CredentialPersistenceError):
        store.save_credential(device_id=str(uuid4()).replace("-", "")[:12] + "1" + "0" * 19, hmac_secret=secret)
    assert not store.path.exists()

    # Truncated file.
    store.path.write_bytes(b"TYMORA")
    with pytest.raises(CorruptCredentialError, match="truncated"):
        store.load_credential()
    assert store.path.read_bytes() == b"TYMORA"  # never overwritten!

    # Unsupported envelope version.
    bad_ver = struct.pack(">12sBI", ENVELOPE_MAGIC, 99, 10) + b"0" * 10
    store.path.write_bytes(bad_ver)
    with pytest.raises(CorruptCredentialError, match="Unsupported credential envelope version"):
        store.load_credential()

    # Trailing garbage / length mismatch.
    bad_len = struct.pack(">12sBI", ENVELOPE_MAGIC, ENVELOPE_VERSION, 10) + b"0" * 12
    store.path.write_bytes(bad_len)
    with pytest.raises(CorruptCredentialError, match="length mismatch"):
        store.load_credential()

    # Corrupt DPAPI blob -> fails cleanly.
    bad_blob = struct.pack(">12sBI", ENVELOPE_MAGIC, ENVELOPE_VERSION, 10) + b"BAD-BLOB!!"
    store.path.write_bytes(bad_blob)
    with pytest.raises(CorruptCredentialError, match="DPAPI"):
        store.load_credential()

    # Invalid inner payload length after unprotect.
    short_inner = DpapiProtector(api=api).protect(b"short")
    store.path.write_bytes(struct.pack(">12sBI", ENVELOPE_MAGIC, ENVELOPE_VERSION, len(short_inner)) + short_inner)
    with pytest.raises(CorruptCredentialError, match="invalid length"):
        store.load_credential()

    # Invalid inner payload version.
    bad_inner = bytes([99]) + b"\x00" * 48
    enc_bad_inner = DpapiProtector(api=api).protect(bad_inner)
    store.path.write_bytes(struct.pack(">12sBI", ENVELOPE_MAGIC, ENVELOPE_VERSION, len(enc_bad_inner)) + enc_bad_inner)
    with pytest.raises(CorruptCredentialError, match="Unsupported credential payload version"):
        store.load_credential()


def test_atomic_write_failure_preserves_previous_credential_and_reports_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    api = _FakeDpapiApi()
    store = CredentialStore(
        tmp_path / "agent",
        protector=DpapiProtector(api=api),
        enforce_windows_acl=False,
    )
    orig_id = str(uuid4())
    orig_secret = os.urandom(32)
    store.save_credential(device_id=orig_id, hmac_secret=orig_secret)
    orig_bytes = store.path.read_bytes()

    # Simulate os.replace failure during credential update.
    def _fail_replace(_src, _dst):
        raise OSError("disk busy")

    monkeypatch.setattr(os, "replace", _fail_replace)
    new_id = str(uuid4())
    with pytest.raises(CredentialPersistenceError) as exc_info:
        store.save_credential(device_id=new_id, hmac_secret=os.urandom(32), display_name="Laptop")

    # Non-secret recovery metadata preserved; no secret leaked in message.
    assert exc_info.value.device_id == new_id
    assert exc_info.value.display_name == "Laptop"
    assert store.path.read_bytes() == orig_bytes
    assert store.load_credential().device_id == orig_id
    # No lingering temp files.
    assert list(store.path.parent.glob(".cred-*.tmp")) == []


def test_credential_never_appears_in_logs(tmp_path: Path) -> None:
    cfg = AgentConfig.from_data_dir(tmp_path / "agent")
    logger, _h = configure_logging(cfg)
    secret = os.urandom(32)
    cred = DeviceCredential(device_id=str(uuid4()), hmac_secret=secret)
    try:
        logger.info("event=credential_loaded cred=%r", cred)
        logger.info("hmac_secret=%s", secret.hex())
    finally:
        close_logging(logger)
    log_text = (cfg.log_dir / "agent.log").read_text(encoding="utf-8")
    assert secret.hex() not in log_text
    assert "REDACTED" in log_text


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="Windows-native DPAPI test")
def test_windows_real_dpapi_roundtrip_corruption_and_acl(tmp_path: Path) -> None:
    agent_dir = tmp_path / "dpapi_agent"
    store = CredentialStore(agent_dir, enforce_windows_acl=True)
    sid = get_current_user_sid()
    device_id = str(uuid4())
    secret = os.urandom(32)

    store.save_credential(device_id=device_id, hmac_secret=secret)
    # Plaintext secret must never appear on disk.
    raw = store.path.read_bytes()
    assert secret not in raw
    assert device_id.encode("ascii") not in raw

    # Restrictive owner-only ACL verified via real Win32 security descriptor APIs.
    verify_owner_only_acl(agent_dir, expected_sid=sid)
    verify_owner_only_acl(store.path, expected_sid=sid)

    # Round trip via real current-user CryptUnprotectData.
    loaded = store.load_credential()
    assert loaded.device_id == device_id
    assert loaded.hmac_secret == secret

    # Corrupt a byte inside the protected blob -> real DPAPI fails closed!
    tampered = bytearray(raw)
    tampered[-1] ^= 0xFF
    store.path.write_bytes(bytes(tampered))
    with pytest.raises(CorruptCredentialError, match="DPAPI"):
        store.load_credential()
    # Tampered file preserved untouched (never silently wiped).
    assert store.path.read_bytes() == bytes(tampered)


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="Windows-native post-replace ACL rollback test")
def test_windows_post_replace_acl_failure_restores_previous_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR #37 P1 fix: failure at post-replacement verify_owner_only_acl rolls back previous credential."""
    import tymora_agent.security.credential_store as cs_mod
    from tymora_agent.platform.windows_acl import AclProtectionError

    agent_dir = tmp_path / "rollback_agent"
    store = CredentialStore(agent_dir, enforce_windows_acl=True)
    orig_id = str(uuid4())
    orig_secret = os.urandom(32)
    store.save_credential(device_id=orig_id, hmac_secret=orig_secret)
    orig_bytes = store.path.read_bytes()

    real_verify = cs_mod.verify_owner_only_acl

    def _fail_only_on_destination(path: Path, *, expected_sid: str, inspector=None) -> None:
        if path == store.path:
            raise AclProtectionError("simulated post-replace ACL verification failure")
        real_verify(path, expected_sid=expected_sid, inspector=inspector)

    monkeypatch.setattr(cs_mod, "verify_owner_only_acl", _fail_only_on_destination)

    new_id = str(uuid4())
    with pytest.raises(CredentialPersistenceError) as exc_info:
        store.save_credential(device_id=new_id, hmac_secret=os.urandom(32), display_name="Laptop")

    assert exc_info.value.device_id == new_id
    # Previous valid credential was restored byte-for-byte and still decrypts via real DPAPI!
    assert store.path.read_bytes() == orig_bytes
    restored = store.load_credential()
    assert restored.device_id == orig_id
    assert restored.hmac_secret == orig_secret
    # No lingering temp or backup files.
    assert list(agent_dir.glob(".cred-*.tmp")) == []
    assert list(agent_dir.glob("*.bak-*")) == []


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="Windows-native double-fault rollback-failure test")
def test_windows_rollback_failure_preserves_backup_and_surfaces_recovery_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PR #37 P1 blocker fix: when post-replace ACL check AND rollback both fail, backup is preserved."""
    import tymora_agent.security.credential_store as cs_mod
    from tymora_agent.platform.windows_acl import AclProtectionError

    agent_dir = tmp_path / "double_fault_agent"
    cfg = AgentConfig.from_data_dir(agent_dir)
    logger, _h = configure_logging(cfg)
    try:
        store = CredentialStore(agent_dir, enforce_windows_acl=True)
        orig_id = str(uuid4())
        orig_secret = os.urandom(32)
        store.save_credential(device_id=orig_id, hmac_secret=orig_secret)
        orig_bytes = store.path.read_bytes()

        real_verify = cs_mod.verify_owner_only_acl
        real_replace = cs_mod.os.replace

        def _fail_dest_acl(path: Path, *, expected_sid: str, inspector=None) -> None:
            if path == store.path:
                raise AclProtectionError("simulated post-replace ACL failure")
            real_verify(path, expected_sid=expected_sid, inspector=inspector)

        def _fail_rollback_replace(src, dst) -> None:
            if ".bak-" in str(src):
                raise OSError("simulated rollback replace failure")
            real_replace(src, dst)

        monkeypatch.setattr(cs_mod, "verify_owner_only_acl", _fail_dest_acl)
        monkeypatch.setattr(cs_mod.os, "replace", _fail_rollback_replace)

        new_id = str(uuid4())
        new_secret = os.urandom(32)
        with pytest.raises(CredentialRollbackFailedError) as exc_info:
            store.save_credential(device_id=new_id, hmac_secret=new_secret, display_name="Laptop")

        preserved_backup = exc_info.value.backup_path
        assert exc_info.value.device_id == new_id
        assert exc_info.value.rollback_error_type == "OSError"
        assert preserved_backup.exists()
        assert preserved_backup.read_bytes() == orig_bytes
        # Leftover backup MUST be surfaced (never silently ignored) by inspect_metadata().
        assert preserved_backup in store.inspect_metadata().leftover_backup_files
        assert list(agent_dir.glob(".cred-*.tmp")) == []

        # Primary disappears while leftover backup exists -> load_credential() refuses to ignore it.
        monkeypatch.setattr(cs_mod.os, "replace", real_replace)
        store.path.unlink()
        with pytest.raises(CorruptCredentialError, match="leftover recovery backup"):
            store.load_credential()

        # Startup entrypoint must also surface leftover recovery backup(s) rather than ignoring them.
        from tymora_agent.__main__ import main as agent_main

        rc = agent_main(["--once", "--data-dir", str(agent_dir)])
        assert rc == 0

        # Restoring the preserved backup succeeds and decrypts the original credential via real DPAPI!
        real_replace(preserved_backup, store.path)
        restored = store.load_credential()
        assert restored.device_id == orig_id
        assert restored.hmac_secret == orig_secret
        assert store.inspect_metadata().leftover_backup_files == ()
    finally:
        close_logging(logger)

    # Diagnostic log contains backup path and error type, zero secrets.
    log_text = (cfg.log_dir / "agent.log").read_text(encoding="utf-8")
    assert "event=credential_rollback_failed" in log_text
    assert "event=credential_leftover_backup_detected" in log_text
    assert str(preserved_backup) in log_text
    assert "OSError" in log_text
    assert orig_secret.hex() not in log_text
    assert new_secret.hex() not in log_text


@pytest.mark.windows
@pytest.mark.skipif(sys.platform != "win32", reason="Windows-native leftover backup fail-closed test")
def test_windows_load_credential_fails_closed_when_any_backup_exists(tmp_path: Path) -> None:
    """Any leftover .bak-* file must block load_credential() until explicit recovery removes it."""
    agent_dir = tmp_path / "fail_closed_backups"
    cfg = AgentConfig.from_data_dir(agent_dir)
    logger, _h = configure_logging(cfg)
    try:
        store = CredentialStore(agent_dir, enforce_windows_acl=True)
        device_id = str(uuid4())
        secret = os.urandom(32)
        store.save_credential(device_id=device_id, hmac_secret=secret)
        orig_bytes = store.path.read_bytes()

        # 1. Normal replacement succeeds and removes its temporary backup.
        new_device_id = str(uuid4())
        new_secret = os.urandom(32)
        meta = store.save_credential(device_id=new_device_id, hmac_secret=new_secret)
        assert meta.leftover_backup_files == ()
        assert store.list_backup_files() == ()
        current_bytes = store.path.read_bytes()

        # 2. No backup present + valid primary -> normal loading succeeds.
        loaded = store.load_credential()
        assert loaded.device_id == new_device_id
        assert loaded.hmac_secret == new_secret

        # 3. Primary + single backup present -> loading refused; neither file modified/deleted.
        bak1 = agent_dir / f".{store.path.name}.bak-{uuid4().hex}"
        bak1.write_bytes(orig_bytes)
        with pytest.raises(CorruptCredentialError) as exc_primary_and_bak:
            store.load_credential()
        msg1 = str(exc_primary_and_bak.value)
        assert "Explicit recovery is required" in msg1
        assert str(bak1) in msg1
        assert "primary credential is present" in msg1
        assert store.path.read_bytes() == current_bytes
        assert bak1.read_bytes() == orig_bytes
        assert store.inspect_metadata().leftover_backup_files == (bak1,)

        # 4. Multiple backups + primary present -> loading refused; all backups surfaced and preserved.
        bak2 = agent_dir / f".{store.path.name}.bak-{uuid4().hex}"
        bak2.write_bytes(orig_bytes)
        expected_backups = tuple(sorted((bak1, bak2)))
        with pytest.raises(CorruptCredentialError) as exc_multi:
            store.load_credential()
        msg_multi = str(exc_multi.value)
        assert "Explicit recovery is required" in msg_multi
        assert str(bak1) in msg_multi
        assert str(bak2) in msg_multi
        assert store.inspect_metadata().leftover_backup_files == expected_backups
        assert bak1.read_bytes() == orig_bytes
        assert bak2.read_bytes() == orig_bytes

        # 5. Primary missing + backup(s) present -> loading refused; backups preserved.
        store.path.unlink()
        with pytest.raises(CorruptCredentialError) as exc_missing:
            store.load_credential()
        msg_missing = str(exc_missing.value)
        assert "Explicit recovery is required" in msg_missing
        assert "primary credential is missing" in msg_missing
        assert bak1.exists() and bak2.exists()
        assert store.inspect_metadata().exists is False
        assert store.inspect_metadata().leftover_backup_files == expected_backups

        # Verify error messages contain no secrets or raw credential bytes.
        for err_msg in (msg1, msg_multi, msg_missing):
            assert secret.hex() not in err_msg
            assert new_secret.hex() not in err_msg
            assert orig_bytes.hex() not in err_msg
            assert current_bytes.hex() not in err_msg

        # After explicit recovery removes leftover backups and restores valid primary, loading succeeds.
        bak1.unlink()
        bak2.unlink()
        store.path.write_bytes(current_bytes)
        recovered = store.load_credential()
        assert recovered.device_id == new_device_id
        assert recovered.hmac_secret == new_secret
    finally:
        close_logging(logger)

    log_text = (cfg.log_dir / "agent.log").read_text(encoding="utf-8")
    assert "event=credential_load_blocked_leftover_backup" in log_text
    assert secret.hex() not in log_text
    assert new_secret.hex() not in log_text
    assert orig_bytes.hex() not in log_text
    assert current_bytes.hex() not in log_text
