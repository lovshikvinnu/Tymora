# ADR-018: Device HMAC Credentials and Ed25519 Lease Signing

- **Decision ID:** ADR-018
- **Date:** 2026-12-23
- **Status:** accepted (architecture contract frozen in PR A; Stage 3.3 backend implemented through PRs #21–#27, PR #28 closed without merge on 2026-12-25; Stage 3.3 release gate is not merged; Stage 3.4 Windows enforcement agent not implemented; Stage 3.5 dashboard not implemented)
- **Related:** ADR-011, ADR-013, ADR-016

## Context

Stage 3.3 needs both authenticated agent requests and verifiable backend-issued lease contracts. These are separate trust directions: a device proves its identity to the backend, while the agent verifies that a lease was issued by the backend. ADR-013's earlier verifier-only device credential storage statement is incompatible with symmetric HMAC verification because the backend must possess the HMAC secret.

## Options considered

- Reuse `X-Tymora-Request`: rejected; it is a CSRF marker, not authentication.
- Store only a one-way verifier for an HMAC secret: rejected; HMAC verification requires the secret.
- Use a per-device HMAC-SHA256 secret for requests and Ed25519 for lease signatures: proposed.

## Decision

1. Each device receives a unique cryptographically random 256-bit HMAC secret at one-time enrollment (`POST /api/v1/agent/enrollments`, **D7**: no mandatory `Idempotency-Key`, no device HMAC auth, atomic `BEGIN IMMEDIATE` redemption, plaintext secret returned only in the initial HTTP `201` response, never cached in `idempotency_records`).
2. Each agent request, including GET (excluding initial enrollment redemption), signs the exact canonical message joined with single LF (`0x0A`) bytes:
   `UPPERCASE_METHOD + "\n" + RAW_PATH_AND_QUERY + "\n" + UNIX_TIMESTAMP_SECONDS + "\n" + BASE64URL_NONCE + "\n" + LOWERCASE_HEX_SHA256_BODY`.
3. The request signature is lowercase hexadecimal HMAC-SHA256. Timestamp skew is limited to ±60 seconds. Constant-time HMAC verification runs before inserting the unique per-device nonce (retained 10 minutes in SQLite); nonce consumption commits before domain dispatch. Nonce and `Idempotency-Key` have distinct purposes.
4. Backend HMAC secrets are encrypted at rest with **AES-256-GCM** (via `cryptography`, **D5**) using an OS-protected master key stored outside SQLite. The backend may decrypt internally in memory solely to verify authenticated agent HMAC requests. Windows agent secrets use DPAPI. Plaintext secrets, `credential_ciphertext`, and `credential_key_id` are never logged or exposed via owner-facing APIs or CLI recovery operations (**D7**).
5. Backend signs versioned lease contracts using **Ed25519** (via `cryptography`, **D5**) over **RFC 8785 JCS** canonical JSON (UTF-16 property ordering, reject unpaired surrogates, no float/`Decimal`/`NaN`/±Inf, integers `-(2^53 - 1)`..`+(2^53 - 1)`; no separate JCS dependency unless implementation review proves necessity). The agent verifies using a pinned offline root public key and a root-signed online signing-key certificate. Every contract carries `kid`; old public certificates remain valid through the maximum outstanding lease lifetime plus 10 minutes. Exact LF-terminated (`0x0A`) ASCII domain separators: `Tymora-Lease-v1` + LF (**16 bytes**), `Tymora-SigningCert-v1` + LF (**22 bytes**), and `Tymora-KeyRevocation-v1` + LF (**24 bytes**).
6. Signing private keys remain outside SQLite in OS-protected storage. Production and development fail closed if required keys are missing, corrupted, or mismatched; automated tests use dedicated temporary key fixtures with no general-purpose bypass flag (**D6**). Compromise revokes the affected `kid`, stops signing, rotates under the offline root, and requires reconciliation of affected leases.
7. Credential replacement is owner-triggered revoke-and-re-enroll only (**D4**): revoked device rows are never reactivated, and every re-enrollment creates a new `device_id`. Enrollment tokens record `replaces_device_id`, and new devices and credential audits record `replaced_device_id`. The dashboard never receives plaintext device secrets and there is no credential overlap window or in-place secret rotation. Lost enrollment responses recover via trusted local read-only owner CLI `token_id` inspection returning `redeemed_device_id`, revocation, and fresh re-enrollment (**D7**).
8. Revocation reason is explicit: `decommission` permits only the exact pre-revocation final report with same-key idempotent replay; `compromise` hard-blocks all post-revocation agent requests including final reports and requires owner waiver for unresolved leases.
9. Every new lease persists `signing_key_id` and `contract_version`; the root-signed signing certificate is embedded in lease responses and the root-signed revocation list is delivered by authenticated `GET /api/v1/agent/state`. Certificate and revocation payloads use RFC 8785 JCS and their distinct LF-terminated domain separators above.

## Consequences

- HMAC proves device possession for authenticated GET and mutation requests; persistent nonces reject captured replay.
- Ed25519 lets the agent verify lease signatures without receiving backend signing secrets.
- AES-256-GCM encrypted HMAC credential storage is necessary and is a narrow accepted supersession of ADR-013's verifier-only device-credential storage sentence. Enrollment-token verifiers remain one-way SHA-256.
- Stage 3.3 architecture and contracts (**D1–D7**) are accepted and frozen in PR A (when this ADR was frozen, PR B–H were unimplemented and separately gated on owner authorization; for current implementation status, see the Status line above and the [Stage 3.3 Architecture Resolution Addendum](../planning/MILESTONE_3_STAGE_3_3_ARCHITECTURE_RESOLUTION.md)).
