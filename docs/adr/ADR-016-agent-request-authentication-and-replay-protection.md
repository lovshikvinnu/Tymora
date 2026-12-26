# ADR-016: Agent Request Authentication and Replay Protection

- **Decision ID:** ADR-016
- **Date:** 2026-12-23
- **Status:** accepted (architecture contract frozen in PR A; Stage 3.3 backend implemented through PRs #21–#27, PR #28 closed without merge on 2026-12-25; Stage 3.3 release gate is not merged; Stage 3.4 Windows enforcement agent not implemented; Stage 3.5 dashboard not implemented)

## Context and Problem

ADR-013 accepts unique per-device credentials and distinguishes agent authentication from browser CSRF protection. Stage 3.3 must define how each agent request proves possession of its device credential and how captured requests are prevented from being replayed.

## Options Considered

1. Reuse `X-Tymora-Request`. Rejected: it is a CSRF marker, not an agent credential.
2. Use a static bearer credential without request freshness. Rejected as the sole control: captured requests could be replayed.
3. Use per-device HMAC authentication with request freshness and separate operation idempotency. Selected; exact protocol is frozen in the accepted Stage 3.3 binding resolution and ADR-018.

## Historical proposal — superseded by the accepted Stage 3.3 security contract

- Every agent operation is authenticated as one enrolled device; authorization checks bind the device to the session, lease, and command.
- Device credential verification is separate from browser CSRF middleware.
- Requests include replay-protection material (for example, timestamp plus unique nonce or a server challenge) and a distinct idempotency key for retryable state-changing operations.
- Replay-protection material and idempotency keys are not interchangeable: freshness rejects captured stale requests; idempotency makes legitimate retries safe.
- The backend enforces a documented clock-skew window, nonce uniqueness/retention, and canonical request binding before processing mutations.
- Credential material is never returned to the dashboard. ADR-013's verifier-only storage sentence is narrowly superseded for device HMAC credentials by accepted ADR-018: the backend stores AES-256-GCM ciphertext and decrypts it internally only for HMAC verification. Enrollment-token verifiers remain one-way SHA-256.
- Revocation and rotation are owner-controlled. A revoked device cannot obtain new leases or create new owner commands.

## Historical open questions — resolved by the accepted Stage 3.3 security contract

These questions were open when this ADR was first drafted. They are now resolved by the accepted [Stage 3.3 Architecture Resolution Addendum](../planning/MILESTONE_3_STAGE_3_3_ARCHITECTURE_RESOLUTION.md), [ADR-018](ADR-018-device-hmac-and-ed25519-lease-signing.md), and [security addendum](../architecture/STAGE_3_3_SECURITY_ADDENDUM.md): per-device 256-bit HMAC-SHA256 secrets; byte-exact canonical requests; ±60-second timestamp skew; 10-minute persistent nonce retention; AES-256-GCM credential encryption with OS-protected master-key custody; Ed25519 lease signing; RFC 8785 JCS; exact LF-terminated domain separators; and fail-closed key provisioning. These contracts are accepted; when this ADR was frozen in PR A, implementation was separately gated. For current implementation status, see the Status line above and the [Stage 3.3 Architecture Resolution Addendum](../planning/MILESTONE_3_STAGE_3_3_ARCHITECTURE_RESOLUTION.md).

## Consequences and Trade-Offs

- Adds request verification and replay-state management.
- Protects the agent API from credential replay and cross-device access when correctly implemented.
- Requires a precise cryptographic protocol and security tests before implementation.


The preceding proposal and open-question list are retained as historical context only; they are not current requirements. The accepted binding documents cited above are normative.

## Stage 3.3 Binding Resolution

Accepted protocol: per-device random 256-bit HMAC-SHA256 secret; canonical signed method, raw path/query, timestamp, base64url nonce, and lowercase hex SHA-256 body hash joined with single LF (`0x0A`) bytes; ±60-second timestamp skew; SQLite nonce retention 10 minutes (constant-time HMAC verified before nonce insertion; nonce commits before domain dispatch). All agent GET and POST routes (except initial enrollment redemption `POST /api/v1/agent/enrollments`, **D7**) require device authentication. Ed25519 signs lease contracts with `kid`, root-signed online signing-key certificates, and an offline root public key pinned by the agent. Key custody, AES-256-GCM storage (narrow supersession of ADR-013's verifier-only device credential storage sentence; enrollment tokens remain SHA-256 verifier-only), RFC 8785 JCS, exact LF-terminated domain separators (16/22/24 bytes), and fail-closed provisioning (**D5**, **D6**) are recorded in accepted [ADR-018](ADR-018-device-hmac-and-ed25519-lease-signing.md) and the [security addendum](../architecture/STAGE_3_3_SECURITY_ADDENDUM.md).
