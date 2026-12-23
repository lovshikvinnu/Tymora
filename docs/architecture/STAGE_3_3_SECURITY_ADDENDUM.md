# Security Architecture Addendum — Stage 3.3 Agent and Owner Planes

This addendum refines [SECURITY.md](SECURITY.md) for Stage 3.3. It does not weaken accepted ADR-006 browser CSRF protections or ADR-013 least-privilege agent boundaries.

## 1. Route-class isolation

The global `TYMORA_ALLOW_TRUSTED_LOCAL_SERVICES` setting is not an authorization mechanism. Owner/browser routes must reject non-browser callers even when this setting is enabled for another service. Agent routes must not inherit a broad trusted-local bypass.

- **Owner/browser plane:** all routes are classified before the existing global middleware's method shortcuts. Owner routes require loopback Host validation and browser Origin/Referer/Sec-Fetch-Site policy; owner mutations additionally require `X-Tymora-Request` and owner authorization. Requests classified as non-browser are rejected unconditionally on owner routes even when trusted-local services are enabled. Agent credentials never satisfy owner authorization.
- **Agent plane:** every GET and POST under `/api/v1/agent/*` is dispatched to the agent authentication path before generic GET/HEAD/OPTIONS handling and requires HMAC authentication, timestamp, nonce, device status, and session/lease/command binding. CORS `OPTIONS` preflight may pass without HMAC only when it is a preflight for an explicitly allowlisted agent origin/method/header set; it never reaches a domain handler. GET is not exempt.
- **Enrollment:** one-time enrollment token verifier only, rate-limited and consumed atomically.
- **Recovery:** owner/browser only. No device or enrollment credential can invoke waiver, device revocation, policy, focus, extension confirmation, or debt administration.
- **Public:** only health liveness is available without owner/device authentication.

## 2. HMAC-SHA256 request protocol

Generate a unique 32-byte random secret per device. Canonical request byte sequence:

```text
UPPERCASE_METHOD
RAW_PATH_AND_QUERY
UNIX_TIMESTAMP_SECONDS
BASE64URL_NONCE
LOWERCASE_HEX_SHA256_BODY
```

`RAW_PATH_AND_QUERY` is the exact ASGI `scope["raw_path"]` byte sequence, followed only when `scope["query_string"]` is non-empty by the literal `?` byte and the exact `scope["query_string"]` bytes. Do not decode, normalize, percent-decode/re-encode, reorder, or otherwise canonicalize either component. Construct the signed byte string by joining the five fields with single LF (`0x0A`) separator bytes; all textual fields use ASCII/UTF-8 as applicable, and the raw path/query bytes are inserted unchanged. The nonce is base64url-encoded without `=` padding. For GET or any empty body, the body digest is the lowercase hex SHA-256 of zero bytes: `e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855`.

Verification order is mandatory: validate timestamp and parse headers; load the device secret; compute and compare HMAC using constant-time comparison; only after successful HMAC verification, insert `(device_id, nonce)` under `BEGIN IMMEDIATE`. Commit nonce consumption before domain-handler execution, including when the handler later returns 409/422. Invalid signatures must never consume nonce rows.

Signature is lowercase hex HMAC-SHA256 over those exact bytes. Headers: `X-Tymora-Device-Id`, `X-Tymora-Timestamp`, `X-Tymora-Nonce`, `X-Tymora-Signature`. Sign exact raw request body bytes before parsing. Accept timestamp skew of at most ±60 seconds. Nonce must be unique per device and is persisted in SQLite for 10 minutes after successful HMAC verification and before domain route execution. A nonce is not an idempotency key. Duplicate nonce, invalid signature, stale timestamp, or resource/device mismatch is rejected without leaking comparison detail.

Backend stores the device HMAC secret encrypted at rest, not as a one-way verifier: HMAC verification requires the secret. The encryption master key is held outside SQLite in OS-protected storage. The Windows agent stores its copy using DPAPI. Never log or return the secret after enrollment.

## 3. Ed25519 lease contract

Backend signs a versioned canonical lease payload with Ed25519. Agent verifies using a pinned offline root public key and a root-signed online signing-key certificate. Contract includes signing `kid`, certificate validity, lease/session/device IDs, entitlement type, sequence, authorized seconds, issue/expiry timestamps, policy/target snapshot hashes, version and signature.

Private signing key remains outside SQLite in OS-protected storage. Old public certificates remain valid through max outstanding lease lifetime plus 10 minutes. Key compromise stops new signatures, revokes the affected `kid`, rotates the online key under offline root, and forces reconciliation/owner waiver for affected outstanding leases. HMAC request key and Ed25519 signing key are separate.

The root-signed online certificate unsigned JCS object contains `schema_version`, `kid`, `algorithm: "Ed25519"`, `public_key` (raw 32-byte key encoded base64url without padding), `not_before`, and `not_after`; its `root_signature` is carried separately and is computed over the domain separator plus JCS bytes of the unsigned object. The root-signed revocation unsigned JCS object contains `schema_version`, monotonically increasing `list_version`, `issued_at`, `expires_at`, and sorted unique `revoked_kids`; its `root_signature` is likewise carried separately and computed over the domain separator plus JCS bytes of the unsigned object. The agent rejects rollback to an older list version and fails closed when the cached list expires and a fresh authenticated state response cannot be obtained.

## 4. Revocation and final-report grace

Revocation requires `reason="decommission"` or `reason="compromise"`. After either revocation, reject normal device operations. For decommission only, permit the exact final report/completion for the persisted lease and command issued before revocation, with matching device binding, bounded usage, valid HMAC freshness, and the original idempotency key. Identical same-key retries replay the original result after a lost response; a new key or altered payload is rejected. For compromise, hard-block every post-revocation request, including final reports/completions; owner waiver is required for unresolved leases. Neither reason permits state polling, renewals, or new commands after revocation.

## 5. Key custody, rotation and audit

- Device secret: random 256-bit value; encrypted backend storage with OS-protected master key; DPAPI agent storage. Credential replacement is owner-triggered revoke-and-re-enroll through a one-time token; no browser response contains a device secret and no previous-secret grace columns are required. Revocation reason distinguishes decommission from compromise.
- Signing key: Ed25519 private key outside DB; `kid` and contract version persisted on every new lease; root-signed online public-key certificate embedded in lease responses; root-signed revocation list delivered by `GET /api/v1/agent/state`; overlap for outstanding leases; explicit compromise revocation.
- Credential rotation/revocation and signing-key lifecycle events are auditable. Never store secrets in repository, dashboard bundle, logs, URLs or unprotected configuration.
- Root-signed certificate and revocation payloads use JCS and distinct domain separators `Tymora-SigningCert-v1\\n` and `Tymora-KeyRevocation-v1\\n`; certificate and revocation schemas include schema version, `kid`, algorithm, issue/expiry times, and root signature. The agent pins only the offline root public key.
- On Windows, backend key material is protected by DPAPI under the service identity; on Linux Lovshik Hub deployments, use a root-owned systemd credential/secret file with restrictive permissions (or an equivalent OS secret store), never a checked-in environment file. Startup fails closed if the HMAC master key or active Ed25519 private key cannot be loaded and validated.
- Remote Lovshik Hub deployments require authenticated TLS over the approved private network in addition to device authentication.
