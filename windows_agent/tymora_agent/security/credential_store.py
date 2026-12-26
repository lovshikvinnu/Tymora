"""Atomic DPAPI-protected device credential store (Slice H).

File envelope format (outer, stored at ``<data_dir>\\device_credential.bin``):
    magic (12 bytes):         b"TYMORA-CRED\\x00"
    version (1 byte uint8):   1
    blob_len (4 bytes >I):    byte length of DPAPI-protected blob (1..65536)
    dpapi_blob (blob_len B):  current-user CryptProtectData output (UI forbidden)

Protected inner payload format (encrypted inside ``dpapi_blob``):
    payload_version (1 byte): 1
    device_id (16 bytes):     raw UUIDv4 bytes (network byte order)
    hmac_secret (32 bytes):   raw 256-bit decoded device HMAC secret
    Total exact length:       49 bytes

Never stores plaintext secrets in SQLite, config, env vars, CLI args, or logs.
"""

from __future__ import annotations

from dataclasses import dataclass
import logging
import os
from pathlib import Path
import shutil
import struct
import sys
import tempfile
from uuid import UUID, uuid4

from tymora_agent.platform.windows_acl import (
    protect_directory_current_user,
    protect_file_current_user,
    verify_owner_only_acl,
)
from tymora_agent.security.dpapi import (
    MAX_DPAPI_DATA_BYTES,
    DpapiError,
    DpapiProtector,
)

CREDENTIAL_FILENAME = "device_credential.bin"
ENVELOPE_MAGIC = b"TYMORA-CRED\x00"
ENVELOPE_VERSION = 1
_HEADER_STRUCT = struct.Struct(">12sBI")
PAYLOAD_VERSION = 1
DEVICE_SECRET_LENGTH_BYTES = 32
_PAYLOAD_LENGTH_BYTES = 1 + 16 + DEVICE_SECRET_LENGTH_BYTES  # 49 bytes exact


class CredentialStoreError(RuntimeError):
    """Base error for local credential store operations."""


class CorruptCredentialError(CredentialStoreError):
    """Raised when an existing credential envelope or payload is corrupt/invalid (preserved untouched)."""


class CredentialPersistenceError(CredentialStoreError):
    """Raised when protecting or atomically persisting a credential fails.

    Enrollment crash-boundary guidance (Stage 3.3 D7):
      If this error occurs after POST /api/v1/agent/enrollments returned HTTP 201,
      NEVER retry the consumed single-use enrollment token. Recover using the owner
      CLI to inspect token_id -> redeemed_device_id, revoke that device, and issue a
      fresh enrollment token.
    """

    def __init__(
        self,
        message: str,
        *,
        device_id: str | None = None,
        display_name: str | None = None,
    ) -> None:
        super().__init__(message)
        self.device_id = device_id
        self.display_name = display_name


class CredentialRollbackFailedError(CredentialPersistenceError):
    """Recovery-critical error raised when post-replacement failure AND backup rollback both fail.

    The preserved backup file at ``backup_path`` is intentionally NOT deleted so the
    previous valid credential remains recoverable.
    """

    def __init__(
        self,
        message: str,
        *,
        backup_path: Path,
        rollback_error_type: str,
        device_id: str | None = None,
        display_name: str | None = None,
    ) -> None:
        super().__init__(message, device_id=device_id, display_name=display_name)
        self.backup_path = backup_path
        self.rollback_error_type = rollback_error_type


class CredentialNotFoundError(CredentialStoreError):
    """Raised when loading a credential that has not been saved yet."""


@dataclass(frozen=True, slots=True)
class DeviceCredential:
    """In-memory enrolled device credential with secret-redacted repr."""

    device_id: str
    hmac_secret: bytes
    format_version: int = PAYLOAD_VERSION

    def __post_init__(self) -> None:
        parsed = _validate_uuidv4(self.device_id)
        object.__setattr__(self, "device_id", str(parsed))
        if not isinstance(self.hmac_secret, (bytes, bytearray)):
            raise CorruptCredentialError("Device HMAC secret must be bytes.")
        secret = bytes(self.hmac_secret)
        if len(secret) != DEVICE_SECRET_LENGTH_BYTES:
            raise CorruptCredentialError(
                f"Device HMAC secret must be exactly {DEVICE_SECRET_LENGTH_BYTES} bytes, got {len(secret)}."
            )
        object.__setattr__(self, "hmac_secret", secret)
        if self.format_version != PAYLOAD_VERSION:
            raise CorruptCredentialError(
                f"Unsupported credential payload version {self.format_version}."
            )

    def __repr__(self) -> str:
        return (
            f"DeviceCredential(device_id={self.device_id!r}, "
            f"hmac_secret=<REDACTED>, format_version={self.format_version})"
        )


@dataclass(frozen=True, slots=True)
class CredentialMetadata:
    """Strictly non-secret metadata inspected without invoking DPAPI unprotect."""

    path: Path
    exists: bool
    file_size: int | None
    envelope_version: int | None
    protected_blob_size: int | None
    leftover_backup_files: tuple[Path, ...] = ()


def _validate_uuidv4(raw_id: str | UUID) -> UUID:
    if isinstance(raw_id, UUID):
        parsed = raw_id
    elif isinstance(raw_id, str):
        try:
            parsed = UUID(raw_id.strip())
        except ValueError as exc:
            raise CorruptCredentialError("device_id is not a valid UUID.") from exc
    else:
        raise CorruptCredentialError("device_id must be a UUIDv4 string.")
    if parsed.version != 4:
        raise CorruptCredentialError("device_id must be a UUIDv4.")
    return parsed


def _encode_payload(credential: DeviceCredential) -> bytes:
    parsed = _validate_uuidv4(credential.device_id)
    if len(credential.hmac_secret) != DEVICE_SECRET_LENGTH_BYTES:
        raise CredentialPersistenceError("HMAC secret must be exactly 32 bytes.")
    return bytes([PAYLOAD_VERSION]) + parsed.bytes + credential.hmac_secret


def _decode_payload(plaintext: bytes) -> DeviceCredential:
    if len(plaintext) != _PAYLOAD_LENGTH_BYTES:
        raise CorruptCredentialError(
            f"Decrypted credential payload has invalid length {len(plaintext)} (expected {_PAYLOAD_LENGTH_BYTES})."
        )
    version = plaintext[0]
    if version != PAYLOAD_VERSION:
        raise CorruptCredentialError(
            f"Unsupported credential payload version {version}."
        )
    try:
        parsed_id = UUID(bytes=plaintext[1:17])
    except ValueError as exc:
        raise CorruptCredentialError("Decrypted credential device_id bytes are invalid.") from exc
    if parsed_id.version != 4:
        raise CorruptCredentialError("Decrypted credential device_id is not UUIDv4.")
    secret = bytes(plaintext[17:49])
    return DeviceCredential(
        device_id=str(parsed_id),
        hmac_secret=secret,
        format_version=version,
    )


def _encode_envelope(dpapi_blob: bytes) -> bytes:
    if not (1 <= len(dpapi_blob) <= MAX_DPAPI_DATA_BYTES):
        raise CredentialPersistenceError(
            f"DPAPI blob length {len(dpapi_blob)} is out of bounds."
        )
    return _HEADER_STRUCT.pack(ENVELOPE_MAGIC, ENVELOPE_VERSION, len(dpapi_blob)) + dpapi_blob


def _decode_envelope(raw: bytes) -> tuple[int, bytes]:
    if len(raw) < _HEADER_STRUCT.size:
        raise CorruptCredentialError(
            f"Credential file is truncated ({len(raw)} bytes < header {_HEADER_STRUCT.size})."
        )
    magic, version, blob_len = _HEADER_STRUCT.unpack_from(raw, 0)
    if magic != ENVELOPE_MAGIC:
        raise CorruptCredentialError("Credential file has invalid magic header.")
    if version != ENVELOPE_VERSION:
        raise CorruptCredentialError(
            f"Unsupported credential envelope version {version}."
        )
    if blob_len <= 0 or blob_len > MAX_DPAPI_DATA_BYTES:
        raise CorruptCredentialError(
            f"Credential envelope reports invalid protected blob length {blob_len}."
        )
    expected_total = _HEADER_STRUCT.size + blob_len
    if len(raw) != expected_total:
        raise CorruptCredentialError(
            f"Credential file length mismatch: expected {expected_total} bytes, got {len(raw)}."
        )
    return version, raw[_HEADER_STRUCT.size : expected_total]


class CredentialStore:
    """Manages atomic DPAPI-protected credential persistence under ``data_dir``."""

    def __init__(
        self,
        data_dir: Path,
        *,
        protector: DpapiProtector | None = None,
        enforce_windows_acl: bool = True,
        filename: str = CREDENTIAL_FILENAME,
    ) -> None:
        self._data_dir = Path(data_dir).expanduser().resolve()
        self._path = self._data_dir / filename
        self._protector = protector if protector is not None else DpapiProtector()
        self._enforce_windows_acl = enforce_windows_acl

    @property
    def path(self) -> Path:
        return self._path

    def save_credential(
        self,
        *,
        device_id: str,
        hmac_secret: bytes,
        display_name: str | None = None,
    ) -> CredentialMetadata:
        """Protect payload via current-user DPAPI and atomically replace destination file."""
        try:
            cred = DeviceCredential(device_id=device_id, hmac_secret=hmac_secret)
            payload = _encode_payload(cred)
            dpapi_blob = self._protector.protect(payload)
            envelope = _encode_envelope(dpapi_blob)
        except (CorruptCredentialError, DpapiError, ValueError) as exc:
            raise CredentialPersistenceError(
                f"Failed to protect device credential: {type(exc).__name__}.",
                device_id=str(device_id),
                display_name=display_name,
            ) from exc

        tmp_path: Path | None = None
        backup_path: Path | None = None
        replaced = False
        owner_sid: str | None = None
        try:
            self._data_dir.mkdir(parents=True, exist_ok=True)
            if self._enforce_windows_acl and sys.platform == "win32":
                owner_sid = protect_directory_current_user(self._data_dir)

            # Prepare and fully verify the temp file (data + fsync + ACL) BEFORE displacing self._path.
            fd, raw_tmp = tempfile.mkstemp(
                prefix=".cred-",
                suffix=".tmp",
                dir=str(self._data_dir),
            )
            tmp_path = Path(raw_tmp)
            with os.fdopen(fd, "wb") as fh:
                fh.write(envelope)
                fh.flush()
                os.fsync(fh.fileno())

            if self._enforce_windows_acl and sys.platform == "win32":
                protect_file_current_user(tmp_path, sid=owner_sid)
                assert owner_sid is not None
                verify_owner_only_acl(tmp_path, expected_sid=owner_sid)

            # Create a durable, owner-only backup so post-replacement failure can restore previous credential.
            if self._path.exists():
                backup_path = self._data_dir / f".{self._path.name}.bak-{uuid4().hex}"
                bfd = os.open(
                    str(backup_path),
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                    0o600,
                )
                with os.fdopen(bfd, "wb") as bfh:
                    with self._path.open("rb") as orig_fh:
                        shutil.copyfileobj(orig_fh, bfh)
                    bfh.flush()
                    os.fsync(bfh.fileno())
                if self._enforce_windows_acl and sys.platform == "win32":
                    protect_file_current_user(backup_path, sid=owner_sid)
                    assert owner_sid is not None
                    verify_owner_only_acl(backup_path, expected_sid=owner_sid)

            os.replace(tmp_path, self._path)
            replaced = True
            tmp_path = None

            if self._enforce_windows_acl and sys.platform == "win32":
                assert owner_sid is not None
                verify_owner_only_acl(self._path, expected_sid=owner_sid)

            # Replacement and post-check both succeeded — remove temporary backup cleanly.
            if backup_path is not None and backup_path.exists():
                try:
                    backup_path.unlink()
                except OSError:
                    pass
                backup_path = None
        except Exception as exc:
            # Roll back immediately if replacement occurred so the previous valid credential is preserved.
            rollback_failed = False
            rollback_error_type: str | None = None
            backup_preserved_path: Path | None = None
            if replaced:
                if backup_path is not None and backup_path.exists():
                    try:
                        os.replace(backup_path, self._path)
                        backup_path = None
                    except OSError as rb_exc:
                        rollback_failed = True
                        rollback_error_type = type(rb_exc).__name__
                        backup_preserved_path = backup_path
                        logging.getLogger("tymora_agent").error(
                            "event=credential_rollback_failed backup_path=%s error_type=%s",
                            backup_path,
                            rollback_error_type,
                        )
                elif self._path.exists():
                    try:
                        self._path.unlink()
                    except OSError:
                        pass
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            # Never delete the backup file when rollback failed — it is the only remaining recovery copy!
            if not rollback_failed and backup_path is not None and backup_path.exists():
                try:
                    backup_path.unlink()
                except OSError:
                    pass
            if rollback_failed and backup_preserved_path is not None and rollback_error_type is not None:
                raise CredentialRollbackFailedError(
                    f"Credential replacement failed ({type(exc).__name__}) AND rollback failed "
                    f"({rollback_error_type}); previous credential backup preserved at {backup_preserved_path}.",
                    backup_path=backup_preserved_path,
                    rollback_error_type=rollback_error_type,
                    device_id=cred.device_id,
                    display_name=display_name,
                ) from exc
            raise CredentialPersistenceError(
                f"Failed to atomically persist device credential: {type(exc).__name__}.",
                device_id=cred.device_id,
                display_name=display_name,
            ) from exc

        return CredentialMetadata(
            path=self._path,
            exists=True,
            file_size=len(envelope),
            envelope_version=ENVELOPE_VERSION,
            protected_blob_size=len(dpapi_blob),
            leftover_backup_files=self.list_backup_files(),
        )

    def list_backup_files(self) -> tuple[Path, ...]:
        """Return any leftover ``.<filename>.bak-*`` recovery files for explicit recovery inspection."""
        if not self._data_dir.exists():
            return ()
        pattern = f".{self._path.name}.bak-*"
        return tuple(sorted(p for p in self._data_dir.glob(pattern) if p.is_file()))

    def load_credential(self) -> DeviceCredential:
        """Load, validate, and DPAPI-unprotect the persisted device credential.

        Fails closed whenever any leftover ``.<filename>.bak-*`` recovery backup exists,
        regardless of whether the primary credential file is present or missing.
        """
        backups = self.list_backup_files()
        if backups:
            primary_exists = self._path.exists()
            state = "present" if primary_exists else "missing"
            backup_list = ", ".join(str(p) for p in backups)
            logging.getLogger("tymora_agent").error(
                "event=credential_load_blocked_leftover_backup count=%d primary_exists=%s",
                len(backups),
                primary_exists,
            )
            raise CorruptCredentialError(
                f"Cannot load credential while leftover recovery backup(s) exist ({len(backups)}; "
                f"primary credential is {state}): {backup_list}. Explicit recovery is required."
            )
        if not self._path.exists():
            raise CredentialNotFoundError(
                f"Device credential file does not exist: {self._path}"
            )
        max_file_size = _HEADER_STRUCT.size + MAX_DPAPI_DATA_BYTES
        size = self._path.stat().st_size
        if size > max_file_size:
            raise CorruptCredentialError(
                f"Credential file exceeds maximum allowed size ({size} > {max_file_size})."
            )
        raw = self._path.read_bytes()
        _version, dpapi_blob = _decode_envelope(raw)
        try:
            plaintext = self._protector.unprotect(dpapi_blob)
        except DpapiError as exc:
            raise CorruptCredentialError(
                f"Failed to unprotect device credential via DPAPI: {type(exc).__name__}."
            ) from exc
        return _decode_payload(plaintext)

    def inspect_metadata(self) -> CredentialMetadata:
        """Inspect non-secret envelope metadata and leftover backup files without invoking DPAPI."""
        backups = self.list_backup_files()
        if not self._path.exists():
            return CredentialMetadata(
                path=self._path,
                exists=False,
                file_size=None,
                envelope_version=None,
                protected_blob_size=None,
                leftover_backup_files=backups,
            )
        max_file_size = _HEADER_STRUCT.size + MAX_DPAPI_DATA_BYTES
        size = self._path.stat().st_size
        if size > max_file_size:
            raise CorruptCredentialError(
                f"Credential file exceeds maximum allowed size ({size} > {max_file_size})."
            )
        raw = self._path.read_bytes()
        version, dpapi_blob = _decode_envelope(raw)
        return CredentialMetadata(
            path=self._path,
            exists=True,
            file_size=size,
            envelope_version=version,
            protected_blob_size=len(dpapi_blob),
            leftover_backup_files=backups,
        )

    def delete_credential(self, *, authorized_by_owner: bool = False) -> bool:
        """Delete the local credential file ONLY when explicitly authorized by the owner."""
        if not authorized_by_owner:
            raise CredentialStoreError(
                "Deleting device credentials requires explicit owner authorization."
            )
        if not self._path.exists():
            return False
        self._path.unlink()
        return True
