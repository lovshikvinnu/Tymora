"""Focused Stage 3.3 T3 tests: RFC 8785 JCS, AES-256-GCM, Ed25519, domain separators, and key custody."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from pathlib import Path
import secrets
import sys
from uuid import uuid4

from alembic import command
from alembic.config import Config
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
import pytest

from app.core.config import Settings
from app.core.crypto import (
    CryptoOperationError,
    CryptoVerificationError,
    EMPTY_BODY_SHA256,
    KEY_REVOCATION_DOMAIN_SEPARATOR,
    LEASE_DOMAIN_SEPARATOR,
    SIGNING_CERT_DOMAIN_SEPARATOR,
    b64url_decode,
    b64url_encode,
    build_canonical_hmac_message,
    compute_hmac_signature,
    create_key_revocation_list,
    create_signing_certificate,
    decrypt_device_secret,
    encrypt_device_secret,
    generate_device_secret,
    sign_lease_payload,
    sign_with_domain,
    verify_hmac_signature,
    verify_key_revocation_list,
    verify_lease_payload,
    verify_signing_certificate,
)
from app.core.jcs import JCS_INT_MAX, JCS_INT_MIN, JCSSerializationError, canonicalize_jcs
from app.core.key_custody import (
    CryptoKeyConfigurationError,
    dpapi_protect,
    dpapi_unprotect,
    load_and_validate_crypto_context,
)
from app.main import create_app

BACKEND_DIR = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 24, 15, 0, 0, tzinfo=timezone.utc)


def _migrate_db(db_path: Path) -> str:
    url = f"sqlite:///{db_path.as_posix()}"
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "migrations"))
    cfg.set_main_option("sqlalchemy.url", url)
    command.upgrade(cfg, "head")
    return url


def _write_temp_key_fixture(
    tmp_path: Path,
    *,
    env: str = "production",
    hmac_key: bytes | None = None,
    signing_key: Ed25519PrivateKey | None = None,
    cert_not_before: datetime | None = None,
    cert_not_after: datetime | None = None,
    kid: str = "signing-key-v1",
) -> tuple[Settings, Ed25519PrivateKey, Ed25519PrivateKey]:
    root_priv = Ed25519PrivateKey.generate()
    online_priv = signing_key or Ed25519PrivateKey.generate()
    master_key = secrets.token_bytes(32) if hmac_key is None else hmac_key

    hmac_path = tmp_path / "hmac_master.key"
    hmac_path.write_bytes(master_key)
    sign_path = tmp_path / "signing_priv.pem"
    sign_path.write_bytes(
        online_priv.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    root_pub_path = tmp_path / "root_pub.pem"
    root_pub_path.write_bytes(
        root_priv.public_key().public_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    cert, sig = create_signing_certificate(
        root_private_key=root_priv,
        kid=kid,
        online_public_key=online_priv.public_key(),
        not_before=cert_not_before or (NOW - timedelta(hours=1)),
        not_after=cert_not_after or (NOW + timedelta(days=30)),
    )
    cert_path = tmp_path / "signing_cert.json"
    cert_path.write_text(
        json.dumps({"certificate": cert, "root_signature": sig}),
        encoding="utf-8",
    )
    rev_list, rev_sig = create_key_revocation_list(
        root_private_key=root_priv,
        list_version=1,
        issued_at=NOW - timedelta(hours=1),
        expires_at=NOW + timedelta(days=30),
        revoked_kids=[],
    )
    rev_path = tmp_path / "key_revocation_list.json"
    rev_path.write_text(
        json.dumps({"revocation_list": rev_list, "root_signature": rev_sig}),
        encoding="utf-8",
    )

    db_url = _migrate_db(tmp_path / f"{env}.db")
    settings = Settings(
        _env_file=None,
        env=env,  # type: ignore[arg-type]
        database_url=db_url,
        hmac_master_key_id="master-v1",
        hmac_master_key_file=str(hmac_path),
        signing_key_id=kid,
        signing_private_key_file=str(sign_path),
        signing_certificate_file=str(cert_path),
        root_public_key_file=str(root_pub_path),
        key_revocation_list_file=str(rev_path),
    )
    return settings, root_priv, online_priv


class TestDomainSeparators:
    def test_exact_lf_terminated_byte_values_and_lengths(self) -> None:
        assert LEASE_DOMAIN_SEPARATOR == b"Tymora-Lease-v1\n"
        assert len(LEASE_DOMAIN_SEPARATOR) == 16
        assert SIGNING_CERT_DOMAIN_SEPARATOR == b"Tymora-SigningCert-v1\n"
        assert len(SIGNING_CERT_DOMAIN_SEPARATOR) == 22
        assert KEY_REVOCATION_DOMAIN_SEPARATOR == b"Tymora-KeyRevocation-v1\n"
        assert len(KEY_REVOCATION_DOMAIN_SEPARATOR) == 24
        for sep in (
            LEASE_DOMAIN_SEPARATOR,
            SIGNING_CERT_DOMAIN_SEPARATOR,
            KEY_REVOCATION_DOMAIN_SEPARATOR,
        ):
            assert sep.endswith(b"\n")
            assert not sep.endswith(b"\\n")


class TestRFC8785JCS:
    def test_utf16_code_unit_property_ordering(self) -> None:
        # RFC 8785 §3.2.3: UTF-16 code unit order places astral U+1F600
        # (D83D DE00) BEFORE BMP private-use U+E000, unlike Python UTF-32 order.
        payload = {
            "\u20ac": "Euro Sign",
            "\r": "Carriage Return",
            "\ufb33": "Hebrew Letter Dalet With Dagesh",
            "1": "One",
            "\U0001f600": "Emoji",
            "\u0080": "Control",
            "\u00f6": "Latin Small Letter O With Diaeresis",
            "\ue000": "PUA",
        }
        result = canonicalize_jcs(payload).decode("utf-8")
        expected = (
            '{"\\r":"Carriage Return",'
            '"1":"One",'
            '"\u0080":"Control",'
            '"\u00f6":"Latin Small Letter O With Diaeresis",'
            '"\u20ac":"Euro Sign",'
            '"\U0001f600":"Emoji",'
            '"\ue000":"PUA",'
            '"\ufb33":"Hebrew Letter Dalet With Dagesh"}'
        )
        assert result == expected

    def test_escaping_raw_utf8_unescaped_slash_and_no_whitespace(self) -> None:
        payload = {
            "url": "https://example.com/a/b",
            "ctrl": "\b\f\n\r\t\x00\x1f\"\\",
            "unicode": "café 日本語 🎉",
            "arr": [1, True, False, None],
        }
        raw = canonicalize_jcs(payload)
        assert raw == (
            b'{"arr":[1,true,false,null],'
            b'"ctrl":"\\b\\f\\n\\r\\t\\u0000\\u001f\\"\\\\",'
            b'"unicode":"caf\xc3\xa9 \xe6\x97\xa5\xe6\x9c\xac\xe8\xaa\x9e \xf0\x9f\x8e\x89",'
            b'"url":"https://example.com/a/b"}'
        )

    def test_integer_boundaries(self) -> None:
        assert canonicalize_jcs(0) == b"0"
        assert canonicalize_jcs(JCS_INT_MAX) == b"9007199254740991"
        assert canonicalize_jcs(JCS_INT_MIN) == b"-9007199254740991"
        with pytest.raises(JCSSerializationError):
            canonicalize_jcs(JCS_INT_MAX + 1)
        with pytest.raises(JCSSerializationError):
            canonicalize_jcs(JCS_INT_MIN - 1)

    @pytest.mark.parametrize(
        "bad_value",
        [
            1.5,
            0.0,
            float("nan"),
            float("inf"),
            float("-inf"),
            Decimal("1.0"),
            Decimal("NaN"),
            "\ud800",
            "\udfff",
            {"\ud800": 1},
            {"ok": "\udc00"},
            b"bytes",
            {1, 2},
        ],
    )
    def test_rejects_disallowed_types_and_unpaired_surrogates(self, bad_value) -> None:
        with pytest.raises(JCSSerializationError):
            canonicalize_jcs(bad_value)


class TestAES256GCMDeviceSecret:
    def test_roundtrip_and_fresh_nonces(self) -> None:
        master_key = secrets.token_bytes(32)
        secret = generate_device_secret()
        device_id = uuid4()
        blob1 = encrypt_device_secret(
            plaintext=secret, master_key=master_key, key_id="master-v1", device_id=device_id
        )
        blob2 = encrypt_device_secret(
            plaintext=secret, master_key=master_key, key_id="master-v1", device_id=device_id
        )
        assert blob1 != blob2
        assert decrypt_device_secret(
            blob=blob1, master_key=master_key, key_id="master-v1", device_id=device_id
        ) == secret

    def test_authentication_failures_key_and_aad_mismatch(self) -> None:
        master_key = secrets.token_bytes(32)
        wrong_key = secrets.token_bytes(32)
        secret = generate_device_secret()
        device_id = uuid4()
        blob = encrypt_device_secret(
            plaintext=secret, master_key=master_key, key_id="master-v1", device_id=device_id
        )

        # Wrong master key
        with pytest.raises(CryptoOperationError):
            decrypt_device_secret(
                blob=blob, master_key=wrong_key, key_id="master-v1", device_id=device_id
            )
        # Wrong device_id AAD transplant
        with pytest.raises(CryptoOperationError):
            decrypt_device_secret(
                blob=blob, master_key=master_key, key_id="master-v1", device_id=uuid4()
            )
        # Wrong key_id AAD transplant
        with pytest.raises(CryptoOperationError):
            decrypt_device_secret(
                blob=blob, master_key=master_key, key_id="master-v2", device_id=device_id
            )
        # Tampered ciphertext/tag byte
        tampered = bytearray(blob)
        tampered[-1] ^= 0x01
        with pytest.raises(CryptoOperationError):
            decrypt_device_secret(
                blob=bytes(tampered), master_key=master_key, key_id="master-v1", device_id=device_id
            )
        # Truncated blob
        with pytest.raises(CryptoOperationError):
            decrypt_device_secret(
                blob=blob[:10], master_key=master_key, key_id="master-v1", device_id=device_id
            )


class TestEd25519CertificatesAndRevocations:
    def test_lease_cert_and_revocation_domain_separation(self) -> None:
        root_priv = Ed25519PrivateKey.generate()
        online_priv = Ed25519PrivateKey.generate()

        cert, cert_sig = create_signing_certificate(
            root_private_key=root_priv,
            kid="kid-1",
            online_public_key=online_priv.public_key(),
            not_before=NOW - timedelta(minutes=5),
            not_after=NOW + timedelta(days=1),
        )
        verified_pub = verify_signing_certificate(
            root_public_key=root_priv.public_key(),
            certificate=cert,
            root_signature=cert_sig,
            now_utc=NOW,
            expected_kid="kid-1",
        )
        assert verified_pub.public_bytes_raw() == online_priv.public_key().public_bytes_raw()

        # Cross-domain rejection: cert signed with lease domain must fail cert verification.
        wrong_domain_sig = sign_with_domain(
            private_key=root_priv,
            domain_separator=LEASE_DOMAIN_SEPARATOR,
            payload=cert,
        )
        with pytest.raises(CryptoVerificationError):
            verify_signing_certificate(
                root_public_key=root_priv.public_key(),
                certificate=cert,
                root_signature=wrong_domain_sig,
                now_utc=NOW,
            )

        # Expired cert rejected.
        with pytest.raises(CryptoVerificationError):
            verify_signing_certificate(
                root_public_key=root_priv.public_key(),
                certificate=cert,
                root_signature=cert_sig,
                now_utc=NOW + timedelta(days=2),
            )

        # Lease sign/verify roundtrip & tamper failure.
        lease_payload = {"lease_id": str(uuid4()), "authorized_seconds": 30, "kid": "kid-1"}
        lease_sig = sign_lease_payload(private_key=online_priv, payload=lease_payload)
        verify_lease_payload(public_key=verified_pub, payload=lease_payload, signature_b64=lease_sig)
        with pytest.raises(CryptoVerificationError):
            verify_lease_payload(
                public_key=verified_pub,
                payload={**lease_payload, "authorized_seconds": 31},
                signature_b64=lease_sig,
            )

        # Revocation list roundtrip, rollback rejection, and expiry rejection.
        rev_list, rev_sig = create_key_revocation_list(
            root_private_key=root_priv,
            list_version=2,
            issued_at=NOW - timedelta(minutes=1),
            expires_at=NOW + timedelta(hours=1),
            revoked_kids=["kid-0"],
        )
        verified_list = verify_key_revocation_list(
            root_public_key=root_priv.public_key(),
            revocation_list=rev_list,
            root_signature=rev_sig,
            now_utc=NOW,
            min_list_version=2,
        )
        assert verified_list["revoked_kids"] == ["kid-0"]
        with pytest.raises(CryptoVerificationError, match="rollback"):
            verify_key_revocation_list(
                root_public_key=root_priv.public_key(),
                revocation_list=rev_list,
                root_signature=rev_sig,
                now_utc=NOW,
                min_list_version=3,
            )
        with pytest.raises(CryptoVerificationError, match="not currently valid"):
            verify_key_revocation_list(
                root_public_key=root_priv.public_key(),
                revocation_list=rev_list,
                root_signature=rev_sig,
                now_utc=NOW + timedelta(hours=2),
            )
        with pytest.raises(CryptoVerificationError):
            verify_key_revocation_list(
                root_public_key=root_priv.public_key(),
                revocation_list={**rev_list, "revoked_kids": ["kid-z", "kid-a"]},
                root_signature=rev_sig,
                now_utc=NOW,
            )


class TestHMACCanonicalAndConstantTime:
    def test_exact_canonical_bytes_and_empty_body_hash(self) -> None:
        nonce = b64url_encode(secrets.token_bytes(16))
        msg = build_canonical_hmac_message(
            method="get",
            raw_path=b"/api/v1/agent/a%2Fb",
            query_string=b"z=1&a=2",
            timestamp=1700000000,
            nonce_b64=nonce,
            body=b"",
        )
        assert msg == (
            f"GET\n/api/v1/agent/a%2Fb?z=1&a=2\n1700000000\n{nonce}\n{EMPTY_BODY_SHA256}"
        ).encode("ascii")

        secret = generate_device_secret()
        sig = compute_hmac_signature(secret=secret, message=msg)
        assert verify_hmac_signature(secret=secret, message=msg, signature_hex=sig) is True
        assert verify_hmac_signature(secret=secret, message=msg, signature_hex=sig.upper()) is False
        assert verify_hmac_signature(secret=secret, message=msg, signature_hex="0" * 64) is False

    def test_rejects_raw_cr_lf_and_preserves_percent_encoded_newlines(self) -> None:
        nonce = b64url_encode(secrets.token_bytes(16))

        # Raw CR/LF in path, query, or method MUST be rejected.
        for bad_method, bad_path, bad_query in (
            ("GET\n", b"/api/v1/agent/state", b""),
            ("GET\r", b"/api/v1/agent/state", b""),
            ("GET", b"/api/v1/agent/a\nb", b""),
            ("GET", b"/api/v1/agent/a\rb", b""),
            ("GET", b"/api/v1/agent/state", b"k=v\ninjected"),
            ("GET", b"/api/v1/agent/state", b"k=v\rinjected"),
        ):
            with pytest.raises(CryptoVerificationError):
                build_canonical_hmac_message(
                    method=bad_method,
                    raw_path=bad_path,
                    query_string=bad_query,
                    timestamp=1700000000,
                    nonce_b64=nonce,
                    body=b"",
                )

        # Valid percent-encoded %0A / %0D sequences MUST be preserved verbatim.
        msg = build_canonical_hmac_message(
            method="GET",
            raw_path=b"/api/v1/agent/a%0Ab",
            query_string=b"x=%0D%0A",
            timestamp=1700000000,
            nonce_b64=nonce,
            body=b"",
        )
        assert msg == (
            f"GET\n/api/v1/agent/a%0Ab?x=%0D%0A\n1700000000\n{nonce}\n{EMPTY_BODY_SHA256}"
        ).encode("ascii")


class TestKeyCustodyAndStartupFailClosed:
    @pytest.mark.skipif(sys.platform != "win32", reason="Windows DPAPI test")
    def test_windows_dpapi_roundtrip_and_corruption(self) -> None:
        raw = secrets.token_bytes(32)
        protected = dpapi_protect(raw)
        assert protected != raw
        assert dpapi_unprotect(protected) == raw
        with pytest.raises(CryptoKeyConfigurationError):
            dpapi_unprotect(b"not-a-valid-dpapi-blob")

    def test_valid_key_context_loads_in_prod_and_dev(self, tmp_path: Path) -> None:
        for env in ("development", "production"):
            sub = tmp_path / env
            sub.mkdir()
            settings, _, online_priv = _write_temp_key_fixture(sub, env=env)
            ctx = load_and_validate_crypto_context(settings, now_utc=NOW)
            assert ctx is not None
            assert ctx.signing_private_key.public_key().public_bytes_raw() == online_priv.public_key().public_bytes_raw()
            assert "hmac_master_key=" not in repr(ctx)
            assert "signing_private_key=" not in repr(ctx)

    def test_missing_keys_fail_closed_in_dev_and_prod_lifespan(self, tmp_path: Path) -> None:
        db_url = _migrate_db(tmp_path / "missing_keys.db")
        for env in ("development", "production"):
            settings = Settings(_env_file=None, env=env, database_url=db_url)  # type: ignore[arg-type]
            app = create_app(settings)
            with pytest.raises(CryptoKeyConfigurationError):
                with TestClient(app, base_url="http://127.0.0.1:8000"):
                    pass
            assert app.state.db_engine is None
            assert app.state.crypto_context is None

    def test_mismatched_and_corrupted_key_material_fail_closed(self, tmp_path: Path) -> None:
        # Wrong HMAC key length
        sub1 = tmp_path / "bad_hmac"
        sub1.mkdir()
        s1, _, _ = _write_temp_key_fixture(sub1, hmac_key=b"too-short")
        with pytest.raises(CryptoKeyConfigurationError, match="32 raw bytes"):
            load_and_validate_crypto_context(s1, now_utc=NOW)

        # Mismatched Ed25519 private key vs certificate public key
        sub2 = tmp_path / "mismatch"
        sub2.mkdir()
        s2, _, _ = _write_temp_key_fixture(sub2)
        other_priv = Ed25519PrivateKey.generate()
        Path(s2.signing_private_key_file).write_bytes(  # type: ignore[arg-type]
            other_priv.private_bytes(
                encoding=serialization.Encoding.PEM,
                format=serialization.PrivateFormat.PKCS8,
                encryption_algorithm=serialization.NoEncryption(),
            )
        )
        with pytest.raises(CryptoKeyConfigurationError, match="does not match"):
            load_and_validate_crypto_context(s2, now_utc=NOW)

        # Expired certificate
        sub3 = tmp_path / "expired_cert"
        sub3.mkdir()
        s3, _, _ = _write_temp_key_fixture(
            sub3,
            cert_not_before=NOW - timedelta(days=10),
            cert_not_after=NOW - timedelta(days=1),
        )
        with pytest.raises(CryptoKeyConfigurationError, match="not currently valid"):
            load_and_validate_crypto_context(s3, now_utc=NOW)

        # Revoked active signing key ID fails closed at startup
        sub4 = tmp_path / "revoked_kid"
        sub4.mkdir()
        s4, root_priv4, _ = _write_temp_key_fixture(sub4, kid="kid-revoked")
        bad_rev, bad_rev_sig = create_key_revocation_list(
            root_private_key=root_priv4,
            list_version=2,
            issued_at=NOW - timedelta(minutes=5),
            expires_at=NOW + timedelta(days=1),
            revoked_kids=["kid-revoked"],
        )
        Path(s4.key_revocation_list_file).write_text(  # type: ignore[arg-type]
            json.dumps({"revocation_list": bad_rev, "root_signature": bad_rev_sig}),
            encoding="utf-8",
        )
        with pytest.raises(CryptoKeyConfigurationError, match="is revoked"):
            load_and_validate_crypto_context(s4, now_utc=NOW)

        # Expired revocation list fails closed at startup
        sub5 = tmp_path / "expired_rev"
        sub5.mkdir()
        s5, root_priv5, _ = _write_temp_key_fixture(sub5)
        exp_rev, exp_rev_sig = create_key_revocation_list(
            root_private_key=root_priv5,
            list_version=1,
            issued_at=NOW - timedelta(days=10),
            expires_at=NOW - timedelta(days=1),
            revoked_kids=[],
        )
        Path(s5.key_revocation_list_file).write_text(  # type: ignore[arg-type]
            json.dumps({"revocation_list": exp_rev, "root_signature": exp_rev_sig}),
            encoding="utf-8",
        )
        with pytest.raises(CryptoKeyConfigurationError, match="revocation list validation failed"):
            load_and_validate_crypto_context(s5, now_utc=NOW)

        # Base64url strict decoding rejects padding
        with pytest.raises(CryptoOperationError):
            b64url_decode(b64url_encode(b"abc") + "=")
