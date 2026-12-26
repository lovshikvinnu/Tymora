"""DPAPI credential custody and atomic encrypted credential store (Slice H)."""

from tymora_agent.security.credential_store import (
    CREDENTIAL_FILENAME,
    ENVELOPE_VERSION,
    CorruptCredentialError,
    CredentialMetadata,
    CredentialPersistenceError,
    CredentialRollbackFailedError,
    CredentialStore,
    CredentialStoreError,
    DeviceCredential,
)
from tymora_agent.security.dpapi import (
    CRYPTPROTECT_UI_FORBIDDEN,
    MAX_DPAPI_DATA_BYTES,
    DpapiError,
    DpapiOperationError,
    DpapiProtector,
    DpapiUnavailableError,
)

__all__ = [
    "CREDENTIAL_FILENAME",
    "CRYPTPROTECT_UI_FORBIDDEN",
    "CorruptCredentialError",
    "CredentialMetadata",
    "CredentialPersistenceError",
    "CredentialRollbackFailedError",
    "CredentialStore",
    "CredentialStoreError",
    "DeviceCredential",
    "DpapiError",
    "DpapiOperationError",
    "DpapiProtector",
    "DpapiUnavailableError",
    "ENVELOPE_VERSION",
    "MAX_DPAPI_DATA_BYTES",
]
