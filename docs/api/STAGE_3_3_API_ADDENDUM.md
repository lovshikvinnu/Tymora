# API Specification Addendum — Stage 3.3 (Proposed)

This document is the Stage 3.3 future-route addendum to [API_SPEC.md](API_SPEC.md). It does not change implemented Stage 3.1/3.2 endpoints. It reconciles the Stage 3.3 contract with the existing canonical route names in API_SPEC §5. It is documentation-only and remains subject to independent architecture review.

## Authorization classes

- **Owner/browser:** loopback Host + Origin/Referer allowlist + Sec-Fetch-Site + `X-Tymora-Request` on mutations. Non-browser callers are rejected even when trusted local services are enabled.
- **Agent/device:** every GET and POST under `/api/v1/agent/*` requires HMAC-SHA256 device authentication, timestamp/nonce replay protection, and device/resource binding. CSRF header is not authentication.
- **Enrollment:** one-time enrollment token only, atomically redeemed once.
- **Recovery/waiver:** owner/browser only. Agent credentials are never accepted.

## Owner/browser routes

| Method and path | Contract |
| --- | --- |
| POST `/api/v1/entertainment-sessions` | Start a session bound to one active enrolled device; check ADR-010 and positive available entitlement under `BEGIN IMMEDIATE`; return 201. Initial lease is issued only through the agent renew flow. |
| GET `/api/v1/entertainment-sessions` | Paginated, read-only list. |
| GET `/api/v1/entertainment-sessions/current` | Read-only current non-terminal session plus command/lease summary. |
| GET `/api/v1/entertainment-sessions/{session_id}` | Read-only detail, segments, lease and command history. |
| POST `/api/v1/entertainment-sessions/{session_id}/pause` | Required Idempotency-Key. Persist command and return 202 while agent confirmation is pending. |
| POST `/api/v1/entertainment-sessions/{session_id}/resume` | Return 200; require paused session, no unresolved lease/command, available entitlement and no active focus. |
| POST `/api/v1/entertainment-sessions/{session_id}/stop` | Required Idempotency-Key. Return 202 when agent action is required; return 200 for already-paused clean Stop finalized synchronously. |
| POST `/api/v1/entertainment-sessions/{session_id}/recovery/waive` | Required Idempotency-Key, explicit confirmation and mandatory review_note; owner-only audited recovery. |
| GET `/api/v1/devices` | Read-only enrolled-device list/status. |
| POST `/api/v1/devices/{device_id}/revoke` | Owner-only revocation; required Idempotency-Key. |
| POST `/api/v1/devices/{device_id}/revoke` | Owner-only revocation with required Idempotency-Key and explicit reason (`decommission` or `compromise`). Credential replacement after revocation uses a local owner CLI operation to issue a one-time enrollment token; neither token nor device secret is returned to the dashboard. |
| GET/PUT `/api/v1/devices/{device_id}/targets` | Read or replace the device's validated executable target configuration. PUT creates a new target version/hash. |

## Agent routes

| Method and path | Contract |
| --- | --- |
| POST `/api/v1/agent/enrollments` | Redeem one-time enrollment token; return device ID and credential once (201). This preserves the route name in API_SPEC §5. |
| GET `/api/v1/agent/state` | Device-authenticated session, lease/command reconciliation state, target snapshot, and current root-signed Ed25519 key-revocation list with version/issued/expiry metadata. |
| GET `/api/v1/agent/commands/next` | Device-authenticated at-least-once command poll; returns same immutable command ID until resolved. |
| POST `/api/v1/agent/leases/renew` | Check unresolved command before settlement. If an eligible naturally expired prior lease is settled but wallet exhaustion prevents a next lease, commit prior settlement and return 200 with `prior_settlement`, `next_lease: null`, `denial_reason: "INSUFFICIENT_CREDITS"`, and `cutoff_required: true`; do not raise an exception that rolls back settlement. |
| POST `/api/v1/agent/leases/{lease_id}/report` | Standalone natural-expiry/ordinary lease report only. Must not settle a lease bound to an active command. |
| POST `/api/v1/agent/commands/{command_id}/ack` | Acknowledge exact command; duplicate acknowledgement is idempotent. |
| POST `/api/v1/agent/commands/{command_id}/complete` | Single atomic enforcement-stopped confirmation and final usage report (when command.lease_id is non-null), settlement, segment closure and session finalization. |

## Command completion request

The body includes command ID binding, device ID, `enforcement_stopped: true`, and either a final usage object for the exact bound lease or `final_report: null` when the command was created with no unsettled lease. The backend does not accept a different lease ID from the command's persisted nullable lease_id. Reported active seconds are strict integers from 0 through the lease's authorized seconds. The request requires HMAC freshness and an Idempotency-Key. Lease settlement and command/session finalization are one `BEGIN IMMEDIATE` transaction.

The standalone `/agent/leases/{lease_id}/report` remains for ordinary lease expiry, not command completion. This prevents a settled lease from being stranded by a crash before command finalization.

## Responses and error semantics

- Pause/Stop command accepted: 202 with `command_id`, `command_status`, `session_status: "active"`, and `transition_pending: true`.
- Command completion or clean paused Stop: 200 with authoritative final session status.
- Repeated identical idempotency request: replay original response.
- Same key with different payload/target: 409 `IDEMPOTENCY_KEY_CONFLICT`.
- Conflicting unresolved command: 409 `INVALID_STATE_TRANSITION`.
- Unresolved lease: 409 `LEASE_UNRECONCILED`.
- Revoked device ordinary operation: 403 `DEVICE_REVOKED`. `reason="decommission"` permits only the exact pre-revocation final report/completion with same-key idempotent replay; `reason="compromise"` hard-blocks every post-revocation request, including final reports, and requires owner waiver for unresolved leases.
- Late report after waiver: 409 `LEASE_ALREADY_RESOLVED`.
- Invalid HMAC, stale timestamp, duplicate nonce, or wrong device binding: 401/403 without revealing credential-verification detail.

All GET routes remain strictly read-only. No Stage 3.3 route may mutate focus sessions, reward policy, extension confirmation, or mint debt outside the existing debt settlement primitive.
