"""Comprehensive unit and adversarial tests for Slice J (Ed25519, JCS, cert, KRL, lease)."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
from uuid import uuid4

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
import pytest

from tymora_agent.security.ed25519_verify import (
    KEY_REVOCATION_DOMAIN_SEPARATOR,
    LEASE_DOMAIN_SEPARATOR,
    SIGNING_CERT_DOMAIN_SEPARATOR,
    CertificateVerificationError,
    KeyRevokedError,
    LeaseVerificationError,
    PinnedTrustAnchor,
    RevocationListError,
    TrustAnchorError,
    verify_key_revocation_list_envelope,
    verify_signed_lease_contract,
    verify_signing_certificate_envelope,
)
from tymora_agent.security.jcs import (
    JCS_INT_MAX,
    JCS_INT_MIN,
    JCSSerializationError,
    canonicalize_jcs,
    loads_json_strict,
)

NOW = datetime(2026, 12, 26, 12, 0, 0, tzinfo=timezone.utc)


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _iso_z(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _make_cert_envelope(
    root_priv: Ed25519PrivateKey,
    online_pub_bytes: bytes,
    *,
    kid: str = "signing-key-v1",
    not_before: datetime | None = None,
    not_after: datetime | None = None,
    domain: bytes = SIGNING_CERT_DOMAIN_SEPARATOR,
    signer_priv: Ed25519PrivateKey | None = None,
) -> dict:
    cert = {
        "schema_version": 1,
        "kid": kid,
        "algorithm": "Ed25519",
        "public_key": _b64u(online_pub_bytes),
        "not_before": _iso_z(not_before or (NOW - timedelta(hours=1))),
        "not_after": _iso_z(not_after or (NOW + timedelta(days=30))),
    }
    sig = _b64u((signer_priv or root_priv).sign(domain + canonicalize_jcs(cert)))
    return {"certificate": cert, "root_signature": sig}


def _make_krl_envelope(
    root_priv: Ed25519PrivateKey,
    *,
    list_version: int = 1,
    issued_at: datetime | None = None,
    expires_at: datetime | None = None,
    revoked_kids: list[str] | None = None,
    domain: bytes = KEY_REVOCATION_DOMAIN_SEPARATOR,
    signer_priv: Ed25519PrivateKey | None = None,
) -> dict:
    rev = {
        "schema_version": 1,
        "list_version": list_version,
        "issued_at": _iso_z(issued_at or (NOW - timedelta(minutes=10))),
        "expires_at": _iso_z(expires_at or (NOW + timedelta(hours=24))),
        "revoked_kids": list(revoked_kids) if revoked_kids is not None else [],
    }
    sig = _b64u((signer_priv or root_priv).sign(domain + canonicalize_jcs(rev)))
    return {"revocation_list": rev, "root_signature": sig}


def _make_lease_contract(
    root_priv: Ed25519PrivateKey,
    online_priv: Ed25519PrivateKey,
    *,
    kid: str = "signing-key-v1",
    device_id: str | None = None,
    session_id: str | None = None,
    lease_id: str | None = None,
    sequence_number: int = 1,
    entitlement_type: str = "wallet",
    authorized_seconds: int = 60,
    issued_at: datetime | None = None,
    expires_at: datetime | None = None,
    target_snapshot_hash: str | None = None,
    extension_authorization_id: str | None = None,
    domain: bytes = LEASE_DOMAIN_SEPARATOR,
    cert_envelope: dict | None = None,
) -> dict:
    t_hash = target_snapshot_hash or hashlib.sha256(b"[]").hexdigest()
    p_hash = hashlib.sha256(b'{"max_lease_seconds":900}').hexdigest()
    payload = {
        "authorized_seconds": authorized_seconds,
        "contract_version": 1,
        "device_id": device_id or str(uuid4()),
        "entertainment_session_id": session_id or str(uuid4()),
        "entitlement_type": entitlement_type,
        "expires_at": _iso_z(expires_at or (NOW + timedelta(seconds=60))),
        "extension_authorization_id": (
            extension_authorization_id
            if entitlement_type == "wallet"
            else (extension_authorization_id or str(uuid4()))
        ),
        "issued_at": _iso_z(issued_at or NOW),
        "kid": kid,
        "lease_id": lease_id or str(uuid4()),
        "policy_snapshot_hash": p_hash,
        "sequence_number": sequence_number,
        "target_snapshot_hash": t_hash,
    }
    sig = _b64u(online_priv.sign(domain + canonicalize_jcs(payload)))
    cert_env = cert_envelope or _make_cert_envelope(
        root_priv, online_priv.public_key().public_bytes_raw(), kid=kid
    )
    return {
        "payload": payload,
        "signature": sig,
        "signing_certificate": cert_env,
    }


def test_jcs_canonicalization_rules_and_rejections() -> None:
    # UTF-16 code-unit sort order: U+E000 (0xE000) sorts AFTER U+1F600 (0xD83D 0xDE00).
    obj = {
        "\ue000": 1,
        "\U0001f600": 2,
        "b/c": "a/b\n\t\"\\",
        "a": [True, False, None, 0, JCS_INT_MIN, JCS_INT_MAX],
    }
    expected = (
        '{"a":[true,false,null,0,-9007199254740991,9007199254740991],'
        '"b/c":"a/b\\n\\t\\"\\\\",'
        '"\U0001f600":2,'
        '"\ue000":1}'
    ).encode("utf-8")
    assert canonicalize_jcs(obj) == expected

    # Forbidden values: float, Decimal, NaN, Inf, out-of-range ints, surrogates, non-str keys.
    for bad in (
        1.5,
        float("nan"),
        float("inf"),
        Decimal("1.0"),
        JCS_INT_MAX + 1,
        JCS_INT_MIN - 1,
        "\ud800",
        {"\udfff": 1},
        {1: "bad"},
        object(),
    ):
        with pytest.raises(JCSSerializationError):
            canonicalize_jcs(bad)


def test_pinned_trust_anchor_validation_and_secret_free_repr() -> None:
    root_priv = Ed25519PrivateKey.generate()
    raw = root_priv.public_key().public_bytes_raw()
    pem = root_priv.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    a1 = PinnedTrustAnchor.from_raw_bytes(raw)
    a2 = PinnedTrustAnchor.from_base64url(_b64u(raw))
    a3 = PinnedTrustAnchor.from_pem(pem)
    assert a1.fingerprint_sha256 == a2.fingerprint_sha256 == a3.fingerprint_sha256
    assert "public_key=" not in repr(a1)

    for bad_raw in (b"", b"short", b"\x00" * 31, b"\x00" * 33):
        with pytest.raises(TrustAnchorError):
            PinnedTrustAnchor.from_raw_bytes(bad_raw)
    with pytest.raises(TrustAnchorError):
        PinnedTrustAnchor.from_base64url(_b64u(raw) + "=")
    with pytest.raises(TrustAnchorError):
        PinnedTrustAnchor.from_pem(b"not-a-pem")


def test_signing_certificate_verification_and_adversarial_cases() -> None:
    root_priv = Ed25519PrivateKey.generate()
    wrong_root = Ed25519PrivateKey.generate()
    online_priv = Ed25519PrivateKey.generate()
    anchor = PinnedTrustAnchor.from_raw_bytes(root_priv.public_key().public_bytes_raw())

    valid_env = _make_cert_envelope(root_priv, online_priv.public_key().public_bytes_raw())
    verified = verify_signing_certificate_envelope(
        trust_anchor=anchor, envelope=valid_env, now_utc=NOW, expected_kid="signing-key-v1"
    )
    assert verified.kid == "signing-key-v1"

    # Wrong root signer.
    wrong_env = _make_cert_envelope(
        root_priv, online_priv.public_key().public_bytes_raw(), signer_priv=wrong_root
    )
    with pytest.raises(CertificateVerificationError):
        verify_signing_certificate_envelope(trust_anchor=anchor, envelope=wrong_env, now_utc=NOW)

    # Wrong domain separator (cross-domain confusion attack).
    cross_domain = _make_cert_envelope(
        root_priv, online_priv.public_key().public_bytes_raw(), domain=LEASE_DOMAIN_SEPARATOR
    )
    with pytest.raises(CertificateVerificationError):
        verify_signing_certificate_envelope(trust_anchor=anchor, envelope=cross_domain, now_utc=NOW)

    # Not yet valid / expired (exact boundary: current == not_after is expired).
    future_env = _make_cert_envelope(
        root_priv, online_priv.public_key().public_bytes_raw(), not_before=NOW + timedelta(seconds=1)
    )
    with pytest.raises(CertificateVerificationError):
        verify_signing_certificate_envelope(trust_anchor=anchor, envelope=future_env, now_utc=NOW)
    expired_env = _make_cert_envelope(
        root_priv, online_priv.public_key().public_bytes_raw(), not_after=NOW
    )
    with pytest.raises(CertificateVerificationError):
        verify_signing_certificate_envelope(trust_anchor=anchor, envelope=expired_env, now_utc=NOW)

    # Expected kid mismatch & tampered payload.
    with pytest.raises(CertificateVerificationError):
        verify_signing_certificate_envelope(
            trust_anchor=anchor, envelope=valid_env, now_utc=NOW, expected_kid="other-kid"
        )
    tampered = {"certificate": {**valid_env["certificate"], "kid": "tampered"}, "root_signature": valid_env["root_signature"]}
    with pytest.raises(CertificateVerificationError):
        verify_signing_certificate_envelope(trust_anchor=anchor, envelope=tampered, now_utc=NOW)

    # Extra key, padded signature, non-Z timestamp, wrong algorithm, bool schema_version.
    with pytest.raises(CertificateVerificationError):
        verify_signing_certificate_envelope(
            trust_anchor=anchor, envelope={**valid_env, "extra": 1}, now_utc=NOW
        )
    with pytest.raises(CertificateVerificationError):
        verify_signing_certificate_envelope(
            trust_anchor=anchor,
            envelope={**valid_env, "root_signature": valid_env["root_signature"] + "="},
            now_utc=NOW,
        )
    bad_alg = {"certificate": {**valid_env["certificate"], "algorithm": "RSA"}, "root_signature": valid_env["root_signature"]}
    with pytest.raises(CertificateVerificationError):
        verify_signing_certificate_envelope(trust_anchor=anchor, envelope=bad_alg, now_utc=NOW)
    bool_ver = {"certificate": {**valid_env["certificate"], "schema_version": True}, "root_signature": valid_env["root_signature"]}
    with pytest.raises(CertificateVerificationError):
        verify_signing_certificate_envelope(trust_anchor=anchor, envelope=bool_ver, now_utc=NOW)
    non_z = {
        "certificate": {**valid_env["certificate"], "not_after": "2027-01-25T12:00:00+00:00"},
        "root_signature": valid_env["root_signature"],
    }
    with pytest.raises(CertificateVerificationError):
        verify_signing_certificate_envelope(trust_anchor=anchor, envelope=non_z, now_utc=NOW)


def test_krl_verification_expiry_rollback_and_unsorted_kids() -> None:
    root_priv = Ed25519PrivateKey.generate()
    wrong_root = Ed25519PrivateKey.generate()
    anchor = PinnedTrustAnchor.from_raw_bytes(root_priv.public_key().public_bytes_raw())

    valid = _make_krl_envelope(root_priv, list_version=3, revoked_kids=["k-a", "k-b"])
    krl = verify_key_revocation_list_envelope(
        trust_anchor=anchor, envelope=valid, now_utc=NOW, min_list_version=3
    )
    assert krl.list_version == 3
    assert krl.revoked_kids == frozenset({"k-a", "k-b"})

    # Rollback rejected.
    with pytest.raises(RevocationListError, match="rollback"):
        verify_key_revocation_list_envelope(
            trust_anchor=anchor, envelope=valid, now_utc=NOW, min_list_version=4
        )
    # Expired & not-yet-issued rejected.
    expired = _make_krl_envelope(root_priv, expires_at=NOW)
    with pytest.raises(RevocationListError):
        verify_key_revocation_list_envelope(trust_anchor=anchor, envelope=expired, now_utc=NOW)
    future = _make_krl_envelope(root_priv, issued_at=NOW + timedelta(seconds=1))
    with pytest.raises(RevocationListError):
        verify_key_revocation_list_envelope(trust_anchor=anchor, envelope=future, now_utc=NOW)
    # Wrong signer & cross-domain rejected.
    with pytest.raises(RevocationListError):
        verify_key_revocation_list_envelope(
            trust_anchor=anchor,
            envelope=_make_krl_envelope(root_priv, signer_priv=wrong_root),
            now_utc=NOW,
        )
    with pytest.raises(RevocationListError):
        verify_key_revocation_list_envelope(
            trust_anchor=anchor,
            envelope=_make_krl_envelope(root_priv, domain=LEASE_DOMAIN_SEPARATOR),
            now_utc=NOW,
        )
    # Unsorted / duplicate revoked_kids rejected.
    unsorted = _make_krl_envelope(root_priv, revoked_kids=["k-b", "k-a"])
    with pytest.raises(RevocationListError):
        verify_key_revocation_list_envelope(trust_anchor=anchor, envelope=unsorted, now_utc=NOW)
    dup = _make_krl_envelope(root_priv, revoked_kids=["k-a", "k-a"])
    with pytest.raises(RevocationListError):
        verify_key_revocation_list_envelope(trust_anchor=anchor, envelope=dup, now_utc=NOW)
    # Extra field / bool version rejected.
    with pytest.raises(RevocationListError):
        verify_key_revocation_list_envelope(
            trust_anchor=anchor, envelope={**valid, "extra": True}, now_utc=NOW
        )
    with pytest.raises(RevocationListError):
        verify_key_revocation_list_envelope(
            trust_anchor=anchor,
            envelope={**valid, "revocation_list": {**valid["revocation_list"], "list_version": True}},
            now_utc=NOW,
        )


def test_signed_lease_verification_bindings_revocation_and_tampering() -> None:
    root_priv = Ed25519PrivateKey.generate()
    online_priv = Ed25519PrivateKey.generate()
    other_online = Ed25519PrivateKey.generate()
    anchor = PinnedTrustAnchor.from_raw_bytes(root_priv.public_key().public_bytes_raw())
    krl = verify_key_revocation_list_envelope(
        trust_anchor=anchor,
        envelope=_make_krl_envelope(root_priv, list_version=1, revoked_kids=["revoked-kid"]),
        now_utc=NOW,
    )

    device_id = str(uuid4())
    session_id = str(uuid4())
    lease_id = str(uuid4())
    target_hash = hashlib.sha256(b'[{"display_name":"Game","force_terminate":false,"target_key":"game.exe"}]').hexdigest()
    contract = _make_lease_contract(
        root_priv,
        online_priv,
        device_id=device_id,
        session_id=session_id,
        lease_id=lease_id,
        sequence_number=2,
        authorized_seconds=45,
        target_snapshot_hash=target_hash,
    )
    verified = verify_signed_lease_contract(
        trust_anchor=anchor,
        contract=contract,
        verified_krl=krl,
        now_utc=NOW,
        expected_device_id=device_id,
        expected_session_id=session_id,
        expected_lease_id=lease_id,
        expected_sequence_number=2,
        expected_entitlement_type="wallet",
        expected_authorized_seconds=45,
        expected_target_snapshot_hash=target_hash,
        expected_kid="signing-key-v1",
        expected_contract_version=1,
        expected_extension_authorization_id=None,
        check_extension_authorization_id=True,
    )
    assert verified.lease_id == lease_id
    assert verified.device_id == device_id
    assert verified.authorized_seconds == 45

    # Revoked signing key MUST fail closed with KeyRevokedError.
    revoked_contract = _make_lease_contract(root_priv, online_priv, kid="revoked-kid")
    with pytest.raises(KeyRevokedError):
        verify_signed_lease_contract(
            trust_anchor=anchor, contract=revoked_contract, verified_krl=krl, now_utc=NOW
        )

    # Binding mismatches rejected.
    with pytest.raises(LeaseVerificationError):
        verify_signed_lease_contract(
            trust_anchor=anchor, contract=contract, verified_krl=krl, now_utc=NOW, expected_device_id=str(uuid4())
        )
    with pytest.raises(LeaseVerificationError):
        verify_signed_lease_contract(
            trust_anchor=anchor, contract=contract, verified_krl=krl, now_utc=NOW, expected_session_id=str(uuid4())
        )
    with pytest.raises(LeaseVerificationError):
        verify_signed_lease_contract(
            trust_anchor=anchor, contract=contract, verified_krl=krl, now_utc=NOW, expected_target_snapshot_hash=hashlib.sha256(b"other").hexdigest()
        )
    with pytest.raises(LeaseVerificationError):
        verify_signed_lease_contract(
            trust_anchor=anchor, contract=contract, verified_krl=krl, now_utc=NOW, expected_sequence_number=3
        )

    # Tampered payload rejected.
    tampered = {**contract, "payload": {**contract["payload"], "authorized_seconds": 999}}
    with pytest.raises(LeaseVerificationError):
        verify_signed_lease_contract(
            trust_anchor=anchor, contract=tampered, verified_krl=krl, now_utc=NOW
        )

    # Mismatched online key / cert public key rejected.
    wrong_cert = _make_cert_envelope(root_priv, other_online.public_key().public_bytes_raw())
    swapped_cert = _make_lease_contract(root_priv, online_priv, cert_envelope=wrong_cert)
    with pytest.raises(LeaseVerificationError):
        verify_signed_lease_contract(
            trust_anchor=anchor, contract=swapped_cert, verified_krl=krl, now_utc=NOW
        )

    # Wrong domain separator rejected.
    wrong_domain = _make_lease_contract(root_priv, online_priv, domain=SIGNING_CERT_DOMAIN_SEPARATOR)
    with pytest.raises(LeaseVerificationError):
        verify_signed_lease_contract(
            trust_anchor=anchor, contract=wrong_domain, verified_krl=krl, now_utc=NOW
        )

    # Expired lease rejected when require_currently_valid=True.
    expired_contract = _make_lease_contract(
        root_priv,
        online_priv,
        issued_at=NOW - timedelta(seconds=120),
        expires_at=NOW - timedelta(seconds=1),
    )
    with pytest.raises(LeaseVerificationError):
        verify_signed_lease_contract(
            trust_anchor=anchor, contract=expired_contract, verified_krl=krl, now_utc=NOW
        )

    # Wallet lease with non-null extension_authorization_id rejected.
    bad_wallet = _make_lease_contract(
        root_priv, online_priv, entitlement_type="wallet", extension_authorization_id=str(uuid4())
    )
    with pytest.raises(LeaseVerificationError):
        verify_signed_lease_contract(
            trust_anchor=anchor, contract=bad_wallet, verified_krl=krl, now_utc=NOW
        )

    # Valid extension lease succeeds and binds extension_authorization_id.
    ext_id = str(uuid4())
    ext_contract = _make_lease_contract(
        root_priv, online_priv, entitlement_type="extension", extension_authorization_id=ext_id
    )
    verified_ext = verify_signed_lease_contract(
        trust_anchor=anchor,
        contract=ext_contract,
        verified_krl=krl,
        now_utc=NOW,
        expected_extension_authorization_id=ext_id,
        check_extension_authorization_id=True,
    )
    assert verified_ext.entitlement_type == "extension"
    assert verified_ext.extension_authorization_id == ext_id


def test_lease_timestamp_binding_and_strict_json_duplicate_key_rejection() -> None:
    root_priv = Ed25519PrivateKey.generate()
    online_priv = Ed25519PrivateKey.generate()
    anchor = PinnedTrustAnchor.from_raw_bytes(root_priv.public_key().public_bytes_raw())
    krl = verify_key_revocation_list_envelope(
        trust_anchor=anchor, envelope=_make_krl_envelope(root_priv), now_utc=NOW
    )
    issued = NOW - timedelta(seconds=5)
    expires = NOW + timedelta(seconds=55)
    contract = _make_lease_contract(
        root_priv, online_priv, issued_at=issued, expires_at=expires
    )

    # Exact UTC match (including equivalent +00:00 offset) succeeds.
    assert verify_signed_lease_contract(
        trust_anchor=anchor,
        contract=contract,
        verified_krl=krl,
        now_utc=NOW,
        expected_issued_at=issued,
        expected_expires_at=expires,
    ).issued_at == issued

    # Differing issued_at or expires_at fails closed even with valid signature.
    with pytest.raises(LeaseVerificationError, match="issued_at"):
        verify_signed_lease_contract(
            trust_anchor=anchor,
            contract=contract,
            verified_krl=krl,
            now_utc=NOW,
            expected_issued_at=issued + timedelta(seconds=1),
            expected_expires_at=expires,
        )
    with pytest.raises(LeaseVerificationError, match="expires_at"):
        verify_signed_lease_contract(
            trust_anchor=anchor,
            contract=contract,
            verified_krl=krl,
            now_utc=NOW,
            expected_issued_at=issued,
            expected_expires_at=expires - timedelta(microseconds=1),
        )

    # Duplicate keys at top level, nested objects, inside arrays, and non-standard constants rejected.
    for bad_json in (
        '{"a":1,"a":2}',
        '{"outer":{"k":"revoked","k":"active"}}',
        '[{"display_name":"A","target_key":"a.exe","target_key":"b.exe"}]',
        '{"x":NaN}',
        '{"x":Infinity}',
    ):
        with pytest.raises(JCSSerializationError):
            loads_json_strict(bad_json)
