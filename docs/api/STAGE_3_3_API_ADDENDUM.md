# API Specification Addendum — Stage 3.3 (PR C–G Subset Implemented; PR H Not Implemented)

This document is the Stage 3.3 future-route addendum to [API_SPEC.md](API_SPEC.md). It does not change implemented Stage 3.1/3.2 endpoints. It reconciles the Stage 3.3 contract with the existing canonical route names in API_SPEC §5 and incorporates approved owner decisions **D1–D7**. PR B (`#22`, `a230614`), PR C (`#23`, `b0cb31d`), PR D (`#24`, `0e96818`), PR E (`#25`, `09c2c85`), and PR F (`#26`, `d1e6a2a`) are merged. PR G (T7, pending review/merge) implements `POST /api/v1/entertainment-sessions/{session_id}/recovery/waive` (owner-only audited waiver enforcing D3 explicit `target_action` for command-less waivers, append-only `lease_recovery_audits`, wallet reservation release + overdue lot materialization with no synthetic report/spend, and extension cancel with Pause preserve / Stop release), plus the bounded 5-second periodic command-deadline & expired-lease reconciler and read-only startup integrity scan. **Integration and release gate (PR H) remains unimplemented and separately gated.**

## Authorization classes

- **Owner/browser:** loopback Host + Origin/Referer allowlist + Sec-Fetch-Site + `X-Tymora-Request` on mutations. Non-browser callers are rejected even when trusted local services are enabled.
- **Agent/device:** every GET and POST under `/api/v1/agent/*` (except initial enrollment redemption) requires HMAC-SHA256 device authentication, timestamp/nonce replay protection, and device/resource binding. CSRF header is not authentication.
- **Enrollment:** `POST /api/v1/agent/enrollments` uses a one-time enrollment token only, atomically redeemed once under `BEGIN IMMEDIATE`; no device HMAC authentication and no mandatory `Idempotency-Key` (**D7**).
- **Recovery/waiver:** owner/browser only. Agent credentials are never accepted.

## Owner/browser routes

| Method and path | Contract |
| --- | --- |
| POST `/api/v1/entertainment-sessions` | Start a session bound to one active enrolled device; check ADR-010 and positive available entitlement under `BEGIN IMMEDIATE`; return 201. Initial lease is issued only through the agent renew flow. |
| GET `/api/v1/entertainment-sessions` | Paginated, read-only list. |
| GET `/api/v1/entertainment-sessions/current` | Read-only current non-terminal session plus command/lease summary. |
| GET `/api/v1/entertainment-sessions/{session_id}` | Read-only detail, segments, lease and command history. |
| POST `/api/v1/entertainment-sessions/{session_id}/pause` | Required Idempotency-Key. Persist command and return 202 while agent confirmation is pending. |
| POST `/api/v1/entertainment-sessions/{session_id}/resume` | Return 200; require paused session, no unresolved lease/command, available entitlement and no active focus (ADR-010). Request schema has optional `device_id`: **mandatory** when resuming a historical paused session with `device_id IS NULL`; already-bound sessions permit omission or exact match; a different `device_id` returns `409 INVALID_STATE_TRANSITION`. Binding and resume execute atomically inside `BEGIN IMMEDIATE` (**D1**). |
| POST `/api/v1/entertainment-sessions/{session_id}/stop` | Required Idempotency-Key. Return 202 when agent action is required; return 200 for already-paused clean Stop finalized synchronously. |
| POST `/api/v1/entertainment-sessions/{session_id}/recovery/waive` | Required Idempotency-Key, explicit confirmation and mandatory `review_note` (1–1000 trimmed chars); owner-only audited recovery. Lease-backed waivers supply `lease_id` and write an append-only `lease_recovery_audits` row; zero-lease command waivers (`session_commands.lease_id IS NULL`) omit `lease_id`, supply `command_id`, create no fake lease/`lease_recovery_audits` row (since Migration `0007` makes `lease_recovery_audits.lease_id NOT NULL`), return explicit `null` for non-existent lease metrics (`audit_id`, `lease_id`, `entitlement_type`, `previous_lease_status`, `final_lease_status`, `released_reservation_seconds`, `expired_lot_count`, `expired_lot_seconds` — never fabricated zeros), and durably audit via append-only `session_command_events` (`event_type='waived'`, `actor_class='owner'`, `details.zero_lease=true`). Cross-path permanent key uniqueness across BOTH lease-backed and zero-lease waivers is schema-enforced via `idempotency_records` (`operation='recovery_waive_permanent'`, `uq_idempotency_op_key`, `expires_at=9999-12-31T23:59:59Z`, never removed by `prune_expired_records()`). Command-less waivers require explicit `target_action: "pause" | "stop"` (no inference); contradiction with an active command returns `409`; `pause` preserves unused extension authorization, `stop` releases it via `debt_service.release_extension_authorization_in_tx()` (**D3**). Same-key replay within the 7-day `idempotency_records` window returns exact original execution metrics with `metrics_available: true`; after 7-day cache pruning, permanent replay compares `target_action` **strictly** in all cases (`409 IDEMPOTENCY_KEY_CONFLICT` if omitted or changed on a command-bound/zero-lease waiver; `422` if omitted on a command-less waiver), fails closed on corrupted metadata, preserves durable audit fields verbatim, and returns explicit `null` for transient per-execution metrics with `metrics_available: false` (never fabricated zeros, consistent with `IMPL-002`). |
| GET `/api/v1/devices` | Existing read-only owner/browser endpoint ordered deterministically by `created_at DESC, id DESC`. See contract table below. |
| POST `/api/v1/devices/{device_id}/revoke` | Owner-only revocation with required Idempotency-Key and explicit reason (`decommission` or `compromise`). Revoked devices are never reactivated (**D4**). Credential replacement after revocation uses a local owner CLI operation to issue a fresh one-time enrollment token with `replaces_device_id`; re-enrollment creates a new `device_id`. Neither token nor device secret is returned to the dashboard. |
| GET/PUT `/api/v1/devices/{device_id}/targets` | Read or replace the device's validated executable target configuration. PUT creates a new target version/hash. |

### `GET /api/v1/devices` contract

- **Ordering:** `created_at DESC, id DESC` (deterministic).
- **Response fields:**
  - `device_id`: UUIDv4, non-null.
  - `display_name`: string, `VARCHAR(120)`, non-null (trimmed and validated to `1–120` chars during enrollment).
  - `status`: `"active" | "revoked"`.
  - `created_at`: UTC timestamp.
  - `replaced_device_id`: nullable UUIDv4.
  - `last_seen_at`: nullable UTC timestamp.
  - `revoked_at`: nullable UTC timestamp.
  - `revoke_reason`: nullable `"decommission" | "compromise"`.
  - `target_version`: non-null integer `>= 0`.
  - `target_hash`: non-null `CHAR(64)`, 64-character hex SHA-256.
- **Strict exclusions:** MUST NOT include plaintext HMAC secrets, `credential_ciphertext`, `credential_key_id`, or enrollment token values/verifiers.
- **Correlation:** For lost-response enrollment recovery (**D7**), the local CLI's `redeemed_device_id` is authoritative for correlating a consumed enrollment token with `GET /api/v1/devices.device_id`. Other metadata is supporting information only.

## Agent routes

| Method and path | Contract |
| --- | --- |
| POST `/api/v1/agent/enrollments` | One-time enrollment token redemption (**D7**). No mandatory `Idempotency-Key` and no device HMAC auth. Atomic `BEGIN IMMEDIATE` token consumption, device creation, and audit insertion. Validates trimmed `display_name` (1–120 chars). Returns plaintext HMAC secret **only** in the initial HTTP `201` response; never cached in `idempotency_records`. Duplicate redemption cannot create another device or replay the secret. |
| GET `/api/v1/agent/state` | Device-authenticated session, lease/command reconciliation state, target snapshot, and current root-signed Ed25519 key-revocation list with version/issued/expiry metadata. |
| GET `/api/v1/agent/commands/next` | Device-authenticated at-least-once command poll; returns same immutable command ID until resolved. |
| POST `/api/v1/agent/leases/renew` | Check unresolved command before settlement (**D2**). If an eligible naturally expired prior lease is settled but the next lease cannot be issued, commit prior settlement and return HTTP `200` with `prior_settlement`, `next_lease: null`, `cutoff_required: true`, and `denial_reason` (`"INSUFFICIENT_CREDITS"` for wallet exhaustion; `"EXTENSION_NOT_AVAILABLE"` for extension exhausted, unavailable, released, or revoked). Never roll back a valid previous settlement. |
| POST `/api/v1/agent/leases/{lease_id}/report` | Standalone natural-expiry/ordinary lease report only. Must not settle a lease bound to an active command. |
| POST `/api/v1/agent/commands/{command_id}/ack` | Acknowledge exact command; duplicate acknowledgement is idempotent. |
| POST `/api/v1/agent/commands/{command_id}/complete` | Single atomic enforcement-stopped confirmation and final usage report (when command.lease_id is non-null), settlement, segment closure and session finalization. |

## Enrollment response-loss recovery (D7)

This is a trusted **local owner CLI read-only inspection operation**, not a new HTTP endpoint:
1. Enrollment commits (`POST /api/v1/agent/enrollments`).
2. HTTP `201` response is lost.
3. Token remains permanently consumed.
4. Owner inspects token status via the trusted local owner CLI using `token_id`.
5. CLI returns non-secret metadata including `redeemed_device_id` (never plaintext secret, `credential_ciphertext`, or `credential_key_id`).
6. `redeemed_device_id` is the authoritative correlation key with `GET /api/v1/devices.device_id`.
7. Owner revokes/decommissions the unusable device via `POST /api/v1/devices/{device_id}/revoke`.
8. Owner creates a fresh token with `replaces_device_id` (**D4**).
9. Re-enrollment creates a new `device_id`.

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
