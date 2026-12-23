# Database Design Addendum — Stage 3.3 Migration 0007 (Proposed)

This is the Stage 3.3 schema addendum to [DATABASE.md](DATABASE.md). It does not alter the accepted 0001–0006 migrations or existing wallet/debt invariants. Proposed migration name: `0007_stage_3_3_agent_commands_and_recovery`. Online-only SQLite migration; preflight historical rows, preserve data, verify critical indexes and run `PRAGMA foreign_key_check` before commit.

## 1. Enrollment and device tables

### enforcement_enrollment_tokens
- `id` UUID PK.
- `token_verifier` CHAR(64) NOT NULL UNIQUE (SHA-256 verifier of a high-entropy one-time token).
- `created_at`, `expires_at` NOT NULL; nullable `redeemed_at`, `redeemed_device_id` FK to enforcement_devices; `created_by` non-empty owner actor reference.
- CHECK `expires_at > created_at`; redemption fields are both NULL or both non-NULL; a token is valid only while unexpired and not redeemed.
- Redemption is rate-limited and consumed under BEGIN IMMEDIATE. Token plaintext is never persisted.

### enforcement_devices
- `id` UUID PK; `display_name` VARCHAR(120); `status` CHECK active/revoked.
- `credential_ciphertext` BLOB NOT NULL; `credential_key_id` VARCHAR(64) NOT NULL; `credential_version` INTEGER CHECK >= 1.
- `created_at`, nullable `revoked_at`, nullable `last_seen_at`; nullable `revoke_reason` CHECK in (`decommission`, `compromise`); CHECK active implies revoked_at/revoke_reason NULL and revoked implies both NOT NULL.
- `target_version` INTEGER NOT NULL CHECK >= 0; `target_hash` CHAR(64) NOT NULL for the current canonical target set.
- Credential ciphertext is decryptable only through an OS-protected master key held outside SQLite. Never persist plaintext or a one-way verifier for an HMAC key that the backend must use to verify HMACs.
- Credential replacement is owner-triggered revoke-and-re-enroll only. No `previous_credential_*` columns or overlap window exist. Revocation/re-enrollment is audited in append-only `device_credential_audits` (UUID PK, device FK, action enrollment/re-enrollment/revocation, credential_version, actor_reference, review_note where applicable, idempotency_key UNIQUE, created_at); one-time enrollment tokens are the only secret-delivery mechanism.

### enforcement_targets
- `id` UUID PK; `device_id` FK; `target_key` VARCHAR(255); `display_name` VARCHAR(120); `enabled` BOOLEAN; `force_terminate` BOOLEAN NOT NULL DEFAULT 0; `created_at`, `updated_at`.
- UNIQUE `(device_id, target_key)`; non-empty target key and display name. Validate executable identity, not arbitrary command lines. No cascade delete.
- `enforcement_target_snapshots` stores immutable per-device snapshots: UUID PK, device FK, version, SHA-256 hash, canonical JSON payload, created_at; UNIQUE `(device_id, version)` and non-unique index `ix_target_snapshots_device_hash` on `(device_id, hash)`. Reverting to an earlier hash at a new version is allowed. An unchanged-current-hash PUT is a zero-write no-op. Each new lease stores nullable `target_snapshot_id` FK and `target_snapshot_hash`; historical leases remain NULL-compatible.

## 2. Existing table evolution

- Add nullable `device_id` FK to `entertainment_sessions` and `entertainment_session_leases`. Add nullable `signing_key_id` VARCHAR(64) and `contract_version` INTEGER to `entertainment_session_leases`; new leases require both and historical rows may remain NULL. NULL device is retained for historical rows. New Stage 3.3 sessions require an active device; every new lease device must equal the session device.
- Keep existing unique indexes `uq_entertainment_sessions_single_open`, `uq_entertainment_lease_single_unsettled`, lease sequence uniqueness, reservation/report checks, and wallet transaction invariants unchanged.
- Historical paused sessions with NULL device remain readable but cannot resume until owner-authorized rebind. Active legacy sessions with NULL device fail startup integrity validation and require owner recovery. A revoked but correctly bound device is not a startup integrity error; a decommissioned device may submit only its exact pre-revocation final report, while a compromised device is hard-blocked and requires owner waiver for unresolved leases. No automatic device assignment.

## 3. session_commands

Columns:
- `id` UUID PK.
- `entertainment_session_id` UUID NOT NULL FK.
- `device_id` UUID NOT NULL FK.
- `lease_id` UUID NULL FK to entertainment_session_leases.
- `sequence_number` INTEGER NOT NULL CHECK 1..2147483647.
- `command_type` VARCHAR(8) CHECK IN ('pause','stop').
- `status` VARCHAR(24) CHECK IN ('pending','acknowledged','recovery_required','completed','waived','superseded').
- `idempotency_key` VARCHAR(64) NOT NULL; `request_hash` CHAR(64) NOT NULL.
- `created_at` NOT NULL; nullable `acknowledged_at`, `completed_at`, `resolved_at`; nullable `failure_code`.

Constraints/indexes:
- UNIQUE `(entertainment_session_id, sequence_number)`.
- UNIQUE `(entertainment_session_id, idempotency_key)`. Compute `request_hash` using the repository's `idempotency_service.compute_request_hash()` over canonical JSON containing session ID and command intent (`pause` or `stop`), excluding transport headers and timestamps.
- CHECK positive sequence, valid command/status enum, non-empty idempotency key, and timestamp/status consistency: acknowledged_at required for acknowledged/completed (a valid completion received before a separate ack sets it implicitly in the completion transaction); completed_at is NOT NULL iff status is completed; resolved_at is NULL for pending/acknowledged/recovery_required and NOT NULL for every terminal state completed/waived/superseded.
- Partial unique `uq_session_commands_single_unresolved` on `entertainment_session_id` WHERE status IN ('pending','acknowledged','recovery_required').
- All FKs RESTRICT/NO ACTION; no ON DELETE CASCADE.

## 4. Append-only event and recovery records

### session_command_events
- `id` UUID PK; `command_id` FK NOT NULL; `event_sequence` INTEGER 1..2147483647; `event_type` CHECK in created/delivered/acknowledged/retry/deadline_elapsed/completion_received/failed/superseded/waived; `occurred_at`; `actor_class`; nullable JSON `details`.
- UNIQUE `(command_id, event_sequence)`; index `(command_id, occurred_at)`. No update/delete APIs; no cascade.

### lease_recovery_audits
- `id` UUID PK; session, lease, device FKs NOT NULL; nullable command FK; `action` CHECK evidence_reconciled/owner_waiver; `entitlement_type`; `previous_lease_status`; `final_lease_status`; `review_note` VARCHAR(1000) NOT NULL CHECK trimmed length 1..1000; `actor_reference` NOT NULL; `idempotency_key` VARCHAR(64) NOT NULL UNIQUE; `resolved_at`, `created_at`.
- Append-only; no cascade; indexes by lease and session. One successful waiver/reconciliation per lease.

### device_request_nonces
- `id` UUID PK; `device_id` FK NOT NULL; `nonce` VARCHAR(64) NOT NULL; `request_timestamp`; `expires_at`; `created_at`.
- UNIQUE `(device_id, nonce)`; CHECK expires_at > created_at; index on expires_at. Retain for 10 minutes, then prune only expired rows in bounded maintenance transactions. No cascade.

## 5. Accounting waiver invariants

Wallet waiver cancels the lease; active CreditLotReservation rows become released with consumed_seconds=0, released_seconds=reserved_seconds, resolved_at set. Call `wallet_service.materialize_expired_lots(session, now_utc=resolved_now)` after reservation release in the same transaction. Close any open EntertainmentSessionSegment at resolved_now; its duration_seconds is the accepted usage accumulated in that segment. Open-segment duration_seconds remains NULL until close. Create no EntertainmentLeaseReport, WalletTransaction or WalletAllocation.

Extension waiver cancels the lease without DebtLot or mutation to ExtensionAuthorization.consumed_seconds. Pause waiver retains unused active authorization; Stop waiver calls `debt_service.release_extension_authorization_in_tx()` in the same transaction. Both close any open EntertainmentSessionSegment at resolved_now with accepted accumulated usage only. Waived lease reports are rejected and cannot be replayed as a settlement.

## 6. Startup preflight and integrity

At startup, read-only checks validate non-null active session/device binding, no multiple unresolved commands or leases, matching session/device/lease FKs, valid command timestamps/status, no completed/waived command with unresolved lease, target snapshot/key availability, active extension exposure reconciliation, and presence of critical unique indexes/FK integrity. A revoked but correctly bound device enters report-only recovery mode. Startup does not settle, cancel, waive, synthesize reports, or finalize. Integrity failure blocks agent lease/command operations and raises `EntertainmentRecoveryIntegrityError`.
