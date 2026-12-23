# ADR-016: Agent Request Authentication and Replay Protection

- **Decision ID:** ADR-016
- **Date:** 2026-12-23
- **Status:** proposed

## Context and Problem

ADR-013 accepts unique per-device credentials and distinguishes agent authentication from browser CSRF protection. Stage 3.3 must define how each agent request proves possession of its device credential and how captured requests are prevented from being replayed.

## Options Considered

1. Reuse `X-Tymora-Request`. Rejected: it is a CSRF marker, not an agent credential.
2. Use a static bearer credential without request freshness. Rejected as the sole control: captured requests could be replayed.
3. Use per-device authentication with request freshness and operation idempotency. Proposed; exact cryptographic wire format remains open.

## Proposed Decision

- Every agent operation is authenticated as one enrolled device; authorization checks bind the device to the session, lease, and command.
- Device credential verification is separate from browser CSRF middleware.
- Requests include replay-protection material (for example, timestamp plus unique nonce or a server challenge) and a distinct idempotency key for retryable state-changing operations.
- Replay-protection material and idempotency keys are not interchangeable: freshness rejects captured stale requests; idempotency makes legitimate retries safe.
- The backend enforces a documented clock-skew window, nonce uniqueness/retention, and canonical request binding before processing mutations.
- Credential material is never returned to the dashboard and verifier-only storage remains required by ADR-013.
- Revocation and rotation are owner-controlled. A revoked device cannot obtain new leases or create new owner commands.

## Open Security Decisions

The exact HMAC/signature scheme, canonical request representation, key derivation/storage, nonce persistence strategy, clock-skew bounds, and rotation protocol must be specified before implementation. ADR-013's server-signed lease contract also needs a separate signing-key custody and rotation specification. No algorithm or key size is silently selected by this proposal.

## Consequences and Trade-Offs

- Adds request verification and replay-state management.
- Protects the agent API from credential replay and cross-device access when correctly implemented.
- Requires a precise cryptographic protocol and security tests before implementation.
