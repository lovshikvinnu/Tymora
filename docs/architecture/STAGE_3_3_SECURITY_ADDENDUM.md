# Security Architecture Addendum — Stage 3.3 Agent and Owner Planes

This addendum refines [SECURITY.md](SECURITY.md) for Stage 3.3. It does not weaken accepted ADR-006 browser CSRF protections or ADR-013 least-privilege agent boundaries.

## 1. Route-class isolation

The global `TYMORA_ALLOW_TRUSTED_LOCAL_SERVICES` setting is not an authorization mechanism. Owner/browser routes must reject non-browser callers even when this setting is enabled for another service. Agent routes must not inherit a broad trusted-local bypass.

- **Owner/browser plane:** all mutations require loopback Host validation, allowlisted Origin/Referer, Sec-Fetch-Site policy, and `X-Tymora-Request`; owner authorization is checked in the route dependency. Agent credentials never satisfy owner authorization.
- **Agent plane:** every GET and POST under `/api/v1/agent/*` requires HMAC authentication, timestamp, nonce, active device status, and session/lease/command binding. GET is not exempt.
- **Enrollment:** one-time enrollment token verifier only, rate-limited and consumed atomically.
- **Recovery:** owner/browser only. No device or enrollment credential can invoke waiver, device revocation, policy, focus, extension confirmation, or debt administration.
- **Public:** only health liveness is available without owner/device authentication.

## 2. HMAC-SHA256 request protocol

Generate a unique 32-byte random secret per device. Canonical UTF-8 message:

```text
UPPERCASE_METHOD
RAW_PATH_AND_QUERY
UNIX_TIMESTAMP_SECONDS
BASE64URL_NONCE
LOWERCASE_HEX_SHA256_BODY
```

Signature is lowercase hex HMAC-SHA256 over those exact bytes. Headers: `X-Tymora-Device-Id`, `X-Tymora-Timestamp`, `X-Tymora-Nonce`, `X-Tymora-Signature`. Sign exact raw request body bytes before parsing. Accept timestamp skew of at most ±60 seconds. Nonce must be unique per device and is persisted in SQLite for 10 minutes before route execution. A nonce is not an idempotency key. Duplicate nonce, invalid signature, stale timestamp, or resource/device mismatch is rejected without leaking comparison detail.

Backend stores the device HMAC secret encrypted at rest, not as a one-way verifier: HMAC verification requires the secret. The encryption master key is held outside SQLite in OS-protected storage. The Windows agent stores its copy using DPAPI. Never log or return the secret after enrollment.

## 3. Ed25519 lease contract

Backend signs a versioned canonical lease payload with Ed25519. Agent verifies using a pinned offline root public key and a root-signed online signing-key certificate. Contract includes signing `kid`, certificate validity, lease/session/device IDs, entitlement type, sequence, authorized seconds, issue/expiry timestamps, policy/target snapshot hashes, version and signature.

Private signing key remains outside SQLite in OS-protected storage. Old public certificates remain valid through max outstanding lease lifetime plus 10 minutes. Key compromise stops new signatures, revokes the affected `kid`, rotates the online key under offline root, and forces reconciliation/owner waiver for affected outstanding leases. HMAC request key and Ed25519 signing key are separate.

## 4. Revocation and final-report grace

After `revoked_at`, reject all normal device operations. The only exception is one final report/completion for the exact lease and command issued before revocation, with matching device binding, bounded usage, valid HMAC freshness, and idempotency. No state polling, renewals, new commands, or enrollment is allowed. If the final report is unavailable, owner waiver resolves the lease after expiry plus reconciliation grace.

## 5. Key custody, rotation and audit

- Device secret: random 256-bit value; encrypted backend storage with OS-protected master key; DPAPI agent storage; owner-authorized rotation/revocation.
- Signing key: Ed25519 private key outside DB; `kid` in each contract; root-signed online public-key certificate; overlap for outstanding leases; explicit compromise revocation.
- Credential rotation/revocation and signing-key lifecycle events are auditable. Never store secrets in repository, dashboard bundle, logs, URLs or unprotected configuration.
- Remote Lovshik Hub deployments require authenticated TLS over the approved private network in addition to device authentication.
