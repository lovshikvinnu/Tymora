# Database Design Addendum — Stage 3.3 Migration 0007 (T1 Merged in PR #22; PR B–F Merged, PR G Implemented)

This is the Stage 3.3 schema addendum to [DATABASE.md](DATABASE.md). It does not alter the accepted 0001–0006 migrations or existing wallet/debt invariants. Migration `0007_stage_3_3_agent_commands_and_recovery` is merged in PR #22 (`a230614`), PR C (`#23`, `b0cb31d`), PR D (`#24`, `0e96818`), PR E (`#25`, `09c2c85`), and PR F (`#26`, `d1e6a2a`) are merged; PR G (T7 recovery waiver, periodic reconciler, and read-only startup integrity scan) uses Migration `0007` verbatim with no new migration (pending review/merge). Integration and release gate (**PR H**) remains unimplemented. Online-only SQLite migration; preflight historical rows, preserve data, verify critical indexes and run `PRAGMA foreign_key_check` before commit. Downgrade is also online-only and refuses to run once Stage 3.3 records or non-NULL session/lease bindings exist, preventing destructive loss of device, command, nonce, or recovery history.

## 1. Enrollment and device tables

### enforcement_enrollment_tokens
- `id` UUID PK.
- `token_verifier` CHAR(64) NOT NULL UNIQUE (SHA-256 verifier of a high-entropy one-time token).
- `replaces_device_id` UUID NULL FK to `enforcement_devices(id)` (**D4** provenance for re-enrollment; RESTRICT/NO ACTION).
- `created_at`, `expires_at` NOT NULL; nullable `redeemed_at`, `redeemed_device_id` FK to `enforcement_devices`; `created_by` non-empty owner actor reference.
- CHECK `expires_at > created_at`; redemption fields are both NULL or both non-NULL; a token is valid only while unexpired and not redeemed.
- Redemption is rate-limited and consumed atomically under `BEGIN IMMEDIATE` (**D7**; no mandatory `Idempotency-Key`, never cached in `idempotency_records`). Token plaintext is never persisted.
- Local read-only owner CLI token-status inspection reads `id` (`token_id`) and non-secret metadata including `redeemed_device_id` for lost-response recovery (**D7**); this is not a new HTTP endpoint.

### enforcement_devices
- `id` UUID PK; `display_name` VARCHAR(120) NOT NULL (trimmed 1–120 chars at enrollment); `status` CHECK active/revoked.
- `credential_ciphertext` BLOB NOT NULL (AES-256-GCM); `credential_key_id` VARCHAR(64) NOT NULL; `credential_version` INTEGER CHECK >= 1.
- `replaced_device_id` UUID NULL FK to `enforcement_devices(id)` (**D4**; `CHECK (replaced_device_id IS NULL OR replaced_device_id != id)`).
- `created_at`, nullable `revoked_at`, nullable `last_seen_at`; nullable `revoke_reason` CHECK in (`decommission`, `compromise`); CHECK active implies revoked_at/revoke_reason NULL and revoked implies both NOT NULL.
- `target_version` INTEGER NOT NULL CHECK >= 0; `target_hash` CHAR(64) NOT NULL for the current canonical target set.
- Credential ciphertext is encrypted with AES-256-GCM using an OS-protected master key held outside SQLite; the backend decrypts it internally in memory solely to verify authenticated agent HMAC requests. Never persist plaintext or a one-way verifier for an HMAC key that the backend must use to verify HMACs. Owner-facing APIs and CLI recovery operations never expose plaintext secrets, `credential_ciphertext`, or `credential_key_id` (**D7**).
- Credential replacement is owner-triggered revoke-and-re-enroll only (**D4**): revoked device rows are never reactivated, and every re-enrollment creates a new `device_id`. No prior-credential grace columns or overlap window exist. Revocation/re-enrollment is audited in append-only `device_credential_audits` (UUID PK, device FK, nullable `replaced_device_id` FK preserving provenance, action enrollment/re-enrollment/revocation, `credential_version`, `actor_reference`, `review_note` where applicable, nullable `idempotency_key` UNIQUE — populated on owner revocation and `NULL` on initial enrollment per **D7**, `created_at`); one-time enrollment tokens are the only secret-delivery mechanism.

### enforcement_targets
- `id` UUID PK; `device_id` FK; `target_key` VARCHAR(255); `display_name` VARCHAR(120); `enabled` BOOLEAN; `force_terminate` BOOLEAN NOT NULL DEFAULT 0; `created_at`, `updated_at`.
- UNIQUE `(device_id, target_key)`; non-empty target key and display name. Validate executable identity, not arbitrary command lines. No cascade delete.
- `enforcement_target_snapshots` stores immutable per-device snapshots: UUID PK, device FK, version, SHA-256 hash, canonical JSON payload, created_at; UNIQUE `(device_id, version)` and non-unique index `ix_target_snapshots_device_hash` on `(device_id, hash)`. Reverting to an earlier hash at a new version is allowed. An unchanged-current-hash PUT is a zero-write no-op. Each new lease stores nullable `target_snapshot_id` FK and `target_snapshot_hash`; historical leases remain NULL-compatible.

## 2. Existing table evolution

- Add nullable `device_id` FK to `entertainment_sessions` and `entertainment_session_leases`. Add nullable `target_snapshot_id` FK, nullable `target_snapshot_hash` (`VARCHAR(64)` with `ck_entertainment_leases_target_snapshot_hash` requiring lowercase 64-char hex when non-NULL), nullable `signing_key_id` `VARCHAR(64)`, and nullable `contract_version` `INTEGER` to `entertainment_session_leases`; new leases require these fields and historical rows may remain NULL. NULL device is retained for historical rows. New Stage 3.3 sessions require an active device; every new lease device must equal the session device.
- Keep existing unique indexes `uq_entertainment_sessions_single_open`, `uq_entertainment_lease_single_unsettled`, lease sequence uniqueness, reservation/report checks, and wallet transaction invariants unchanged.
- Historical paused sessions with NULL device remain readable and require an explicit `device_id` when resumed via `POST /api/v1/entertainment-sessions/{session_id}/resume` (**D1**; binding and resume execute atomically inside `BEGIN IMMEDIATE`). Active legacy sessions with NULL device fail startup integrity validation and require owner recovery. A revoked but correctly bound device is not a startup integrity error; a decommissioned device may submit only its exact pre-revocation final report, while a compromised device is hard-blocked and requires owner waiver for unresolved leases. No automatic device assignment.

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
- **SHA-256 hex representation CHECKs:** All SHA-256 hex columns (`enforcement_enrollment_tokens.token_verifier`, `enforcement_devices.target_hash`, `enforcement_target_snapshots.hash`, `session_commands.request_hash`, and non-NULL `entertainment_session_leases.target_snapshot_hash`) enforce lowercase 64-character hexadecimal strings via `length(col) = 64 AND col NOT GLOB '*[^0-9a-f]*'` (case-sensitive SQLite `GLOB`).
- **Referential consistency boundary (T1 vs T4–T7):** In T1, `session_commands` and `lease_recovery_audits` enforce **entity-existence FKs only** (`ON DELETE NO ACTION`). Cross-row binding agreement (`session.device_id == command.device_id == lease.device_id`, `lease.entertainment_session_id == command.entertainment_session_id`, and matching recovery audit `session`/`lease`/`device`/`command` references) is intentionally not modeled via composite FKs in T1 because `entertainment_sessions.device_id` and `entertainment_session_leases.device_id` are nullable for historical compatibility (under SQLite `MATCH SIMPLE`, nullable parent columns bypass composite FK checks) and rebuilding those tables would risk altering pre-existing Stage 3.1/3.2 partial/expression indexes. **T4/T5/T6/T7** MUST enforce cross-row consistency transactionally inside `BEGIN IMMEDIATE`, and **T7's startup read-only integrity scan** MUST verify cross-row agreement and fail closed with `EntertainmentRecoveryIntegrityError`.

## 4. Append-only event and recovery records

### session_command_events
- `id` UUID PK; `command_id` FK NOT NULL; `event_sequence` INTEGER 1..2147483647; `event_type` CHECK in created/delivered/acknowledged/retry/deadline_elapsed/completion_received/failed/superseded/waived; `occurred_at`; `actor_class`; nullable JSON `details`.
- UNIQUE `(command_id, event_sequence)`; index `(command_id, occurred_at)`. No update/delete APIs; no cascade.

### lease_recovery_audits
- `id` UUID PK; session, lease, device FKs NOT NULL; nullable command FK; `action` NOT NULL; nullable `target_action`; `entitlement_type`; `previous_lease_status`; `final_lease_status`; `review_note` VARCHAR(1000) NOT NULL CHECK trimmed length 1..1000; `actor_reference` NOT NULL; `idempotency_key` VARCHAR(64) NOT NULL UNIQUE; `resolved_at`, `created_at`.
- Required **D3** CHECK constraints:
  - `ck_lease_recovery_audits_action`: `action IN ('evidence_reconciled', 'owner_waiver')`.
  - `ck_lease_recovery_audits_target_action`: `target_action IS NULL OR target_action IN ('pause', 'stop')`.
  - `ck_lease_recovery_audits_action_target_consistency`: `(action = 'owner_waiver' AND target_action IS NOT NULL AND target_action IN ('pause', 'stop')) OR (action = 'evidence_reconciled' AND target_action IS NULL)`. The explicit `IS NOT NULL` guard is required because SQLite treats a NULL-valued CHECK expression as passing.
- Append-only; no cascade; indexes by lease and session. One successful waiver/reconciliation per lease. Because `lease_id` is `NOT NULL` in Migration `0007`, zero-lease command waivers (`session_commands.lease_id IS NULL`) do **not** insert a fake lease or `lease_recovery_audits` row; they are durably audited in append-only `session_command_events` (`event_type='waived'`, `actor_class='owner'`, `details` storing `zero_lease: true`, `idempotency_key`, `target_action`, `review_note`, and `actor_reference`), and permanent cross-path idempotency-key uniqueness across both lease-backed and zero-lease waivers is schema-enforced by `idempotency_records` (`operation='recovery_waive_permanent'`, `uq_idempotency_op_key`, `expires_at=9999-12-31T23:59:59Z`). Startup integrity scan #12 validates every `details.zero_lease == true` owner `waived` event (command existence, `lease_id IS NULL`, `status='waived'`, timestamp agreement, session/device agreement, strict `target_action == command_type`, non-empty bounds, and cross-path duplicate key rejection against `lease_recovery_audits`) while leaving ordinary non-zero-lease `waived` events untouched. Startup integrity scan #13 validates every `recovery_waive_permanent` key-claim row against its referenced `lease_recovery_audits` or `session_command_events` record (64-char lowercase hex `request_hash`, non-empty trimmed `idempotency_key` `<= 64` chars, `response_status == 200`, permanent `expires_at`, valid JSON, unique target reference, `idempotency_key` match, `owner_waiver` action / owner `waived` event type & actor, and `command_id` agreement); permanent replay enforces full claim↔record↔request linkage before returning. Current T7 runtime creates only `owner_waiver` rows in `lease_recovery_audits`; `evidence_reconciled` is reserved in the frozen schema, and the startup scan validates its schema-supported cross-row invariants (`target_action IS NULL`, `previous_lease_status IN ('active', 'unsettled_missing')`, `final_lease_status IN ('settled', 'cancelled')`, matching `lease.status`, real `EntertainmentLeaseReport` when `settled`, and `completed` bound command when `command_id IS NOT NULL`).

### device_request_nonces
- `id` UUID PK; `device_id` FK NOT NULL; `nonce` VARCHAR(64) NOT NULL; `request_timestamp`; `expires_at`; `created_at`.
- UNIQUE `(device_id, nonce)`; CHECK expires_at > created_at; index on expires_at. Retain for 10 minutes, then prune only expired rows in bounded maintenance transactions. No cascade.

## 5. Accounting waiver invariants

Wallet waiver cancels the lease; active CreditLotReservation rows become released with consumed_seconds=0, released_seconds=reserved_seconds, resolved_at set. Call `wallet_service.materialize_expired_lots(session, now_utc=resolved_now)` after reservation release in the same transaction. Close any open EntertainmentSessionSegment at resolved_now; its duration_seconds is the accepted usage accumulated in that segment. Open-segment duration_seconds remains NULL until close. Create no EntertainmentLeaseReport, WalletTransaction or WalletAllocation.

Extension waiver cancels the lease without DebtLot or mutation to ExtensionAuthorization.consumed_seconds. Pause waiver retains unused active authorization; Stop waiver calls `debt_service.release_extension_authorization_in_tx()` in the same transaction. Both close any open EntertainmentSessionSegment at resolved_now with accepted accumulated usage only. Waived lease reports are rejected and cannot be replayed as a settlement.

## 6. Startup preflight and integrity

At startup, read-only checks validate non-null active session/device binding, no multiple unresolved commands or leases, matching session/device/lease FKs, valid command timestamps/status, no completed/waived command with unresolved lease, target snapshot/key availability, active extension exposure reconciliation, and presence of critical unique indexes/FK integrity. A revoked but correctly bound device enters report-only recovery mode. Startup does not settle, cancel, waive, synthesize reports, or finalize. Integrity failure blocks agent lease/command operations and raises `EntertainmentRecoveryIntegrityError`.
