# Security Architecture Addendum — Stage 3.3 Agent and Owner Planes (PR A–G Merged; PR H #28 Closed Without Merge)

This addendum refines [SECURITY.md](SECURITY.md) for Stage 3.3 and incorporates approved owner decisions **D4–D7**. It does not weaken accepted ADR-006 browser CSRF protections or ADR-013 least-privilege agent boundaries. **PR A–G (`#21`–`#27`, latest `f91ec9f`) are merged** into `main`, covering enrollment, cryptographic key custody, HMAC/nonce authentication, Ed25519+JCS lease signing, KRL delivery, route-class isolation, decommission-vs-compromise revocation, owner recovery waivers, and read-only startup integrity scans (#1–#13). PR H (#28, T8 — Integration & Release Gate) was closed without merge on 2026-12-25 verifies the integrated security boundary end-to-end with zero security or schema changes. **Stage 3.4 and Stage 3.5 remain unimplemented and separately gated.**

## 1. Route-class isolation

The global `TYMORA_ALLOW_TRUSTED_LOCAL_SERVICES` setting is not an authorization mechanism. Owner/browser routes must reject non-browser callers even when this setting is enabled for another service. Agent routes must not inherit a broad trusted-local bypass.

- **Owner/browser plane:** all routes are classified before the existing global middleware's method shortcuts. Stage 3.3 owner routes (`/api/v1/devices*`, `/api/v1/entertainment-sessions*`) enforce loopback Host validation and browser Origin/Referer/Sec-Fetch-Site policy across **all** methods including `GET`/`HEAD` (with `OPTIONS` preflight allowed only for allowlisted local origins), unconditionally rejecting non-browser callers even when `TYMORA_ALLOW_TRUSTED_LOCAL_SERVICES=true`; owner mutations additionally require `X-Tymora-Request` and owner authorization. Legacy Stage 1–3.2 read-only `GET` endpoints retain Host-validated ADR-006 compatibility while unconditionally rejecting non-browser mutations. Agent credentials never satisfy owner authorization.
- **Agent plane:** every GET and POST under `/api/v1/agent/*` (except initial enrollment redemption `POST /api/v1/agent/enrollments`) is dispatched to the agent authentication path before generic GET/HEAD/OPTIONS handling and requires HMAC authentication, timestamp, nonce, device status, and session/lease/command binding. CORS `OPTIONS` preflight may pass without HMAC only when it is a preflight for an explicitly allowlisted agent origin/method/header set; it never reaches a domain handler. GET is not exempt.
- **Enrollment:** `POST /api/v1/agent/enrollments` accepts a one-time enrollment token verifier only, rate-limited and consumed atomically under `BEGIN IMMEDIATE` (**D7**); no device HMAC authentication, no mandatory `Idempotency-Key`, and never cached in `idempotency_records`.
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

Backend stores the device HMAC secret encrypted at rest using **AES-256-GCM** (via the `cryptography` package, **D5**), not as a one-way verifier: HMAC verification requires the secret. The encryption master key is held outside SQLite in OS-protected storage. The backend may decrypt the secret internally in memory solely to verify authenticated agent HMAC requests. The Windows agent stores its copy using DPAPI. Never log the secret, never return it after the initial HTTP `201` enrollment response, and never expose plaintext secrets, `credential_ciphertext`, or `credential_key_id` through owner-facing APIs or CLI recovery operations (**D7**).

## 3. Ed25519 lease contract, domain separators, and RFC 8785 JCS (D5)

Backend signs a versioned canonical lease payload with Ed25519 using the `cryptography` package (no separate JCS dependency unless implementation review demonstrates necessity). Agent verifies using a pinned offline root public key and a root-signed online signing-key certificate. Contract includes signing `kid`, certificate validity, lease/session/device IDs, entitlement type, sequence, authorized seconds, issue/expiry timestamps, policy/target snapshot hashes, version and signature.

### 3.1 Exact domain separators

Each domain separator is the exact ASCII prefix followed by a **single LF byte (`0x0A`)** — never the two visible characters `\` and `n`:

| Purpose | Prefix | Length |
| --- | --- | ---: |
| Lease | `Tymora-Lease-v1` + LF (`0x0A`) | 16 bytes |
| Signing certificate | `Tymora-SigningCert-v1` + LF (`0x0A`) | 22 bytes |
| Key revocation | `Tymora-KeyRevocation-v1` + LF (`0x0A`) | 24 bytes |

### 3.2 RFC 8785 JCS canonicalization rules (D5)

Signed payloads MUST follow **RFC 8785 JCS**, not generic `json.dumps(sort_keys=True)`:
- Object property sorting by **UTF-16 code-unit order**.
- Reject unpaired UTF-16 surrogates.
- Correct canonical string escaping.
- Raw unescaped UTF-8 output for valid Unicode.
- No insignificant whitespace.
- Do not escape forward slash (`/`).
- Reject floats, `Decimal`, `NaN`, and positive/negative infinity.
- Integer bounds: `-(2^53 - 1)` through `+(2^53 - 1)` (`-9007199254740991` through `+9007199254740991`).
- Deterministic test vectors covering ordering, escaping, numeric boundaries, and rejection cases are required in implementation PR C.

Private signing key remains outside SQLite in OS-protected storage. Old public certificates remain valid through max outstanding lease lifetime plus 10 minutes. Key compromise stops new signatures, revokes the affected `kid`, rotates the online key under offline root, and forces reconciliation/owner waiver for affected outstanding leases. HMAC request key and Ed25519 signing key are separate.

The root-signed online certificate unsigned JCS object contains `schema_version`, `kid`, `algorithm: "Ed25519"`, `public_key` (raw 32-byte key encoded base64url without padding), `not_before`, and `not_after`; its `root_signature` is carried separately and is computed over the domain separator plus JCS bytes of the unsigned object. The root-signed revocation unsigned JCS object contains `schema_version`, monotonically increasing `list_version`, `issued_at`, `expires_at`, and sorted unique `revoked_kids`; its `root_signature` is likewise carried separately and computed over the domain separator plus JCS bytes of the unsigned object. The agent rejects rollback to an older list version and fails closed when the cached list expires and a fresh authenticated state response cannot be obtained.

## 4. Revocation and final-report grace

Revocation requires `reason="decommission"` or `reason="compromise"`. After either revocation, reject normal device operations. For decommission only, permit the exact final report/completion for the persisted lease and command issued before revocation, with matching device binding, bounded usage, valid HMAC freshness, and the original idempotency key. Identical same-key retries replay the original result after a lost response; a new key or altered payload is rejected. For compromise, hard-block every post-revocation request, including final reports/completions; owner waiver is required for unresolved leases. Neither reason permits state polling, renewals, or new commands after revocation.

## 5. Key custody, provisioning, and audit

- Device secret: random 256-bit value; AES-256-GCM encrypted backend storage with OS-protected master key; DPAPI agent storage. Backend may decrypt internally in memory solely to verify HMAC requests; owner APIs and CLI never expose plaintext secrets, `credential_ciphertext`, or `credential_key_id` (**D7**). Credential replacement is owner-triggered revoke-and-re-enroll through a fresh one-time token with `replaces_device_id` (**D4**); revoked device rows are never reactivated, every re-enrollment creates a new `device_id`, no browser response contains a device secret, and no prior-secret overlap window exists. Revocation reason distinguishes `decommission` from `compromise`.
- Signing key: Ed25519 private key outside DB; `kid` and contract version persisted on every new lease; root-signed online public-key certificate embedded in lease responses; root-signed revocation list delivered by `GET /api/v1/agent/state`; overlap for outstanding leases; explicit compromise revocation.
- Credential replacement/revocation and signing-key lifecycle events are auditable (preserving `replaced_device_id` on `device_credential_audits`). Never store secrets in repository, dashboard bundle, logs, URLs or unprotected configuration.
- Root-signed certificate and revocation payloads use RFC 8785 JCS and the exact LF-terminated domain separators in §3.1 (`Tymora-SigningCert-v1` + LF, 22 bytes; `Tymora-KeyRevocation-v1` + LF, 24 bytes); certificate and revocation schemas include schema version, `kid`, algorithm, issue/expiry times, and root signature. The agent pins only the offline root public key.
- **Key provisioning (D6):** On Windows, backend key material is protected by DPAPI under the service identity; on Linux Lovshik Hub deployments, use a root-owned systemd credential/secret file with restrictive permissions (or an equivalent OS secret store), never a checked-in environment file. Production and development fail closed if required keys are missing, corrupted, or mismatched. Automated test environments use dedicated temporary key fixtures. No general-purpose security bypass flag is permitted.
- Remote Lovshik Hub deployments require authenticated TLS over the approved private network in addition to device authentication.
