# ADR-018: Device HMAC Credentials and Ed25519 Lease Signing

- **Decision ID:** ADR-018
- **Date:** 2026-12-23
- **Status:** proposed
- **Related:** ADR-011, ADR-013, ADR-016

## Context

Stage 3.3 needs both authenticated agent requests and verifiable backend-issued lease contracts. These are separate trust directions: a device proves its identity to the backend, while the agent verifies that a lease was issued by the backend. ADR-013's earlier verifier-only device credential storage statement is incompatible with symmetric HMAC verification because the backend must possess the HMAC secret.

## Options considered

- Reuse `X-Tymora-Request`: rejected; it is a CSRF marker, not authentication.
- Store only a one-way verifier for an HMAC secret: rejected; HMAC verification requires the secret.
- Use a per-device HMAC-SHA256 secret for requests and Ed25519 for lease signatures: proposed.

## Proposed decision

1. Each device receives a unique cryptographically random 256-bit HMAC secret at one-time enrollment.
2. Each agent request, including GET, signs the exact canonical message:
   `UPPERCASE_METHOD\nRAW_PATH_AND_QUERY\nUNIX_TIMESTAMP_SECONDS\nBASE64URL_NONCE\nLOWERCASE_HEX_SHA256_BODY`.
3. The request signature is lowercase hexadecimal HMAC-SHA256. Timestamp skew is limited to ±60 seconds. A unique per-device nonce is stored in SQLite for 10 minutes. Nonce and Idempotency-Key have distinct purposes.
4. Backend HMAC secrets are encrypted at rest with an OS-protected master key stored outside SQLite. Windows agent secrets use DPAPI. Plaintext is never logged or returned after enrollment.
5. Backend signs versioned lease contracts using Ed25519. The agent verifies using a pinned offline root public key and a root-signed online signing-key certificate. Every contract carries `kid`; old public certificates remain valid through the maximum outstanding lease lifetime plus 10 minutes.
6. Signing private keys remain outside SQLite in OS-protected storage. Compromise revokes the affected `kid`, stops signing, rotates under the offline root, and requires reconciliation of affected leases.
7. Credential replacement is owner-triggered revoke-and-re-enroll through a fresh one-time enrollment token; the dashboard never receives plaintext device secrets and there is no previous-secret grace window.
8. Revocation reason is explicit: `decommission` permits only the exact pre-revocation final report with same-key idempotent replay; `compromise` hard-blocks all post-revocation agent requests including final reports and requires owner waiver for unresolved leases.
9. Every new lease persists `signing_key_id` and `contract_version`; the root-signed signing certificate is embedded in lease responses and the root-signed revocation list is delivered by authenticated `GET /api/v1/agent/state`. Certificate and revocation payloads use distinct JCS domain separators.

## Consequences

- HMAC proves device possession for both GET and mutation requests; persistent nonces reject captured replay.
- Ed25519 lets the agent verify lease signatures without receiving backend signing secrets.
- Encrypted HMAC credential storage is necessary and is a narrow proposed supersession of ADR-013's verifier-only device-credential storage sentence. Enrollment-token verifiers remain one-way.
- The architecture remains proposed until the Stage 3.3 addendum passes independent review; no implementation is authorized.
