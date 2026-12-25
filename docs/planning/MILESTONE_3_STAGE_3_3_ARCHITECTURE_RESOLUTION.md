# Stage 3.3 Architecture Resolution Addendum

- **Date:** 2026-12-25
- **Baseline:** `main` at `d1e6a2ae4ae80488ada3033f8484e2020f7bad3d9f649e85d862cc6412715f5c` (PR #26 merged); PR A (`docs(m3): freeze Stage 3.3 implementation contracts`)
- **Status:** Accepted architecture and frozen implementation contracts (D1–D7 approved). PR A (`#21`), PR B (`#22`, `a230614`), PR C (`#23`, `b0cb31d`), PR D (`#24`, `0e96818`), PR E (`#25`, `09c2c85`), and PR F (`#26`, `d1e6a2a`) are merged; PR G (T7 recovery waiver, periodic reconciler, and read-only startup integrity scan) is implemented and pending review/merge. PR H remains gated on separate owner authorization.
- **Scope:** This document records the architecture contract. PR G implements only T7 (`POST /api/v1/entertainment-sessions/{session_id}/recovery/waive`, bounded 5-second command-deadline & expired-lease reconciler, and read-only startup integrity scan integrated into `_lifespan`); it does not authorize PR H or Stage 3.4/3.5 work.

This addendum is normative for Stage 3.3 wherever the original proposal leaves a question open or conflicts with it. It supersedes the provisional portions of the original architecture proposal §§5–12 and §14. ADR-011–ADR-013 remain accepted; the credential-storage refinement is recorded in accepted ADR-018 (narrow supersession of ADR-013's verifier-only device credential storage sentence; enrollment-token verifiers remain one-way SHA-256).

## 1. Owner decisions and selected defaults

The owner approved decisions **D1–D7** and the previously recorded product, lifecycle, and revocation policies. Remaining protocol details use the locked engineering defaults documented here. The resulting Stage 3.3 contract is:

1. **Agent request authentication:** HMAC-SHA256 with a unique random 256-bit secret per device. Canonical request byte sequence is:
   `UPPERCASE_METHOD + "\n" + RAW_PATH_AND_QUERY + "\n" + UNIX_TIMESTAMP_SECONDS + "\n" + BASE64URL_NONCE + "\n" + LOWERCASE_HEX_SHA256_BODY` (single LF `0x0A` byte separators).
   The signature is lowercase hexadecimal HMAC-SHA256. The request carries `X-Tymora-Device-Id`, `X-Tymora-Timestamp`, `X-Tymora-Nonce`, and `X-Tymora-Signature`. The exact raw path/query and exact received body bytes are signed before JSON parsing. Clock skew is at most ±60 seconds. Nonces are unique per device and retained for 10 minutes. The backend verifies the HMAC in constant time before inserting the nonce under `BEGIN IMMEDIATE`; duplicate nonce is rejected. Nonce consumption commits before domain dispatch, including when an authenticated handler later returns 409/422. Idempotency keys remain separate from nonce values.
2. **Lease contract signing & JCS (D5):** Ed25519 via the `cryptography` package (no separate JCS dependency unless implementation review demonstrates necessity). The backend signs a versioned JSON lease payload serialized with **RFC 8785 JSON Canonicalization Scheme (JCS)**, prefixed by the exact ASCII domain separator followed by a single LF byte (`0x0A`): `Tymora-Lease-v1` + LF (16 bytes). Generic `json.dumps(sort_keys=True)` is non-compliant and prohibited for signed payloads (see §2.2 and the [security addendum](../architecture/STAGE_3_3_SECURITY_ADDENDUM.md) for JCS rules). The agent verifies using a pinned offline root public key and a root-signed signing-key certificate containing `kid`, public key, validity interval, and algorithm. Lease payloads include `kid`, signature, lease/session/device IDs, entitlement type, sequence, authorized seconds, issued/expiry UTC timestamps, policy/target snapshot hashes, and contract version. Unknown, expired, revoked, or invalid signing-key certificates fail closed.
3. **Pause/Stop API:** Owner routes are `POST /api/v1/entertainment-sessions/{session_id}/pause` and `/stop`. Agent sends enforcement-stop confirmation and final usage together through `POST /api/v1/agent/commands/{command_id}/complete`. That single request atomically settles the bound lease (if any), closes the segment, releases unused extension authorization on Stop, and finalizes the session. There is no separate lease-report request for a command-bound final lease.
4. **Already-paused Stop:** If the session is paused and has no unresolved command or lease, Stop completes synchronously in one `BEGIN IMMEDIATE` transaction and returns 200. It closes any remaining open segment defensively, releases unused extension authorization, and retains all history.
5. **Revoked-device grace:** Revocation records a mandatory reason: `decommission` or `compromise`. A decommissioned device may submit the exact final report/completion for a lease and command issued before revocation, with bounded usage and valid HMAC freshness. Identical retries using the same `Idempotency-Key` replay the original result; a different key or payload is rejected. A compromised device is hard-blocked immediately: no post-revocation request is accepted, including final reports, and unresolved leases require explicit owner waiver. Neither path permits state reads, renewals, or new commands after revocation.
6. **Deadlines and retries:** Agent acknowledgement deadline is 10 seconds after command creation; completion deadline is 30 seconds after acknowledgement. If no acknowledgement arrives within 10 seconds, the command moves to `recovery_required`; there is no second completion timer while unacknowledged. These are recovery thresholds, not usage cutoffs or successful transitions. Delivery retries use 0.5, 1, 2, 4, then 5-second capped backoff while the command remains eligible. Deadline expiry moves the command to `recovery_required`; it never settles a lease or finalizes a session. A late valid completion may still reconcile a recovery-required command unless it has been waived or superseded.
7. **Waiver & command-less target action (D3):** Owner-only, mandatory non-empty `review_note` (1–1000 trimmed characters), explicit confirmation, idempotency key, and immutable audit. A command-less owner recovery waiver (`command_id IS NULL` / no active command) requires explicit `target_action: "pause" | "stop"` — never infer owner intent; contradiction with an active command returns `409`. Wallet lease waiver cancels the lease, releases all active reservations with zero consumed seconds, and calls `wallet_service.materialize_expired_lots(session, now_utc=resolved_now)` in the same transaction after reservation release. It creates no lease report, spend transaction, or inferred usage. Extension lease waiver cancels the lease without a DebtLot or change to authorization `consumed_seconds`. Pause waiver preserves unused extension authorization; Stop waiver releases it through `debt_service.release_extension_authorization_in_tx()`. A waived lease cannot accept a later report.
8. **Device cardinality & legacy resume (D1):** One entertainment session binds to one active enrolled device at creation. Device switching is not supported within a session; multi-device switching is deferred. On `POST /api/v1/entertainment-sessions/{session_id}/resume`, `device_id` is optional in the request schema, mandatory when resuming a historical paused session with `device_id IS NULL`, optional/exact-match for already-bound sessions, and rejected with `409 INVALID_STATE_TRANSITION` if different. Binding and resume execute atomically inside `BEGIN IMMEDIATE` while preserving ADR-010 mutual exclusion.
9. **Enforcement targets:** Stage 3.3 includes owner-managed per-device target CRUD and immutable target snapshots/hashes in lease contracts. Actual Windows process monitoring/enforcement remains Stage 3.4.

## 1.1 Approved owner decisions D1–D7 summary

| ID | Topic | Locked decision |
| --- | --- | --- |
| **D1** | Legacy session device binding | `resume` accepts optional `device_id`; mandatory when `device_id IS NULL`; mismatch returns `409 INVALID_STATE_TRANSITION`; atomic `BEGIN IMMEDIATE` with ADR-010 check. |
| **D2** | Lease renewal cutoff reasons | Commit valid prior settlement, return HTTP `200`, `next_lease: null`, `cutoff_required: true`; distinguish `INSUFFICIENT_CREDITS` (wallet) vs `EXTENSION_NOT_AVAILABLE` (extension exhausted/unavailable/released/revoked). |
| **D3** | Command-less recovery waiver | Require explicit `target_action: "pause" | "stop"` (no inference); active-command contradiction returns `409`; enforced by `ck_lease_recovery_audits_action`, `ck_lease_recovery_audits_target_action`, and `ck_lease_recovery_audits_action_target_consistency`. |
| **D4** | Device replacement and provenance | Never reactivate revoked devices; every re-enrollment creates a new `device_id`; tokens record `replaces_device_id`, new devices and credential audits record `replaced_device_id`. |
| **D5** | Crypto dependency & RFC 8785 JCS | Add `cryptography` (Ed25519 + AES-256-GCM); no separate JCS dependency unless review proves necessity; strict RFC 8785 JCS (UTF-16 ordering, reject unpaired surrogates, no float/`Decimal`/`NaN`/±Inf, integers `-(2^53 - 1)`..`+(2^53 - 1)`). |
| **D6** | Key provisioning | Production and development fail closed on missing, corrupted, or mismatched keys; automated tests use dedicated temporary key fixtures; no general-purpose bypass flag. |
| **D7** | Enrollment & lost-response recovery | `POST /api/v1/agent/enrollments` has no mandatory `Idempotency-Key`, no device HMAC auth, atomic `BEGIN IMMEDIATE` redemption, plaintext secret returned once in HTTP `201`, never cached in `idempotency_records`; lost response recovers via read-only local owner CLI `token_id` → `redeemed_device_id`, revoke, and fresh re-enrollment with `replaces_device_id`. |

## 2. Cryptographic key custody and lifecycle

### 2.1 Device HMAC secret

- Generate 32 random bytes using a cryptographically secure random generator at enrollment.
- Return the plaintext HMAC secret **only** in the initial successful HTTP `201` enrollment response; never cache enrollment responses in `idempotency_records`, never return secrets to the dashboard, and never include them in URLs or logs.
- The agent stores it using Windows DPAPI under the agent service identity.
- The backend stores AES-256-GCM authenticated ciphertext (`credential_ciphertext`) and `credential_key_id` in SQLite. The master encryption key is held outside the database in an OS-protected secret store. The backend may decrypt the secret internally in memory solely to verify authenticated agent HMAC requests and never logs it. Owner-facing APIs and CLI recovery operations never expose plaintext secrets, `credential_ciphertext`, or `credential_key_id`. A database-only backup is therefore insufficient to recover credentials.
- Credential replacement is owner-triggered revoke-and-re-enroll only (**D4**): revoked device rows are never reactivated. Every re-enrollment creates a **new** `device_id`. The owner revokes the old device, then uses a trusted local owner CLI operation to create a fresh, one-time enrollment token carrying `replaces_device_id`. The new `enforcement_devices` row and its `device_credential_audits` row record `replaced_device_id`. The token is displayed once in the trusted terminal and redeemed by the agent; the agent receives its new device secret directly over the enrollment response. The dashboard never receives either the device secret or enrollment token. There is no credential overlap window and no in-place secret rotation.
- **Enrollment lost-response recovery (D7):** If enrollment commits and the HTTP `201` response is lost: (1) the token remains permanently consumed; (2) the owner inspects token status using a trusted local read-only owner CLI command keyed by `token_id` (not a new HTTP endpoint); (3) the CLI returns non-secret metadata including `redeemed_device_id`, which is the authoritative correlation key against `GET /api/v1/devices.device_id`; (4) the owner revokes/decommissions that unusable device; (5) the owner creates a fresh token with `replaces_device_id`; and (6) re-enrollment creates a new `device_id`.
- Revocation reason is explicit. `decommission` permits only the bounded exact final-report grace in §1.5; `compromise` blocks every subsequent agent request, including final reports, and requires owner waiver for unresolved leases. Every enrollment and revocation is audited.

### 2.2 Ed25519 signing keys, domain separators, and RFC 8785 JCS (D5–D6)

- Keep the Ed25519 signing private key outside SQLite in an OS-protected secret store; never place it in the repository, environment example, dashboard, or agent.
- Add the `cryptography` package for Ed25519 signing/verification and AES-256-GCM encryption at rest; do not add a separate JCS dependency unless implementation review demonstrates necessity.
- A separately generated offline root public key is pinned in the agent. The offline root signs online signing-key certificates. The agent accepts only a valid certificate and lease signature.
- Each lease persists `signing_key_id` (`kid`) and `contract_version` in SQLite. The signed lease response embeds its root-signed online signing-key certificate; the agent does not need a separate certificate fetch before verifying that lease.
- `GET /api/v1/agent/state` returns the current root-signed key-revocation list, including monotonically increasing list version and issue/expiry timestamps. Agents cache the newest valid list and reject revoked `kid` values.
- Exact domain separators (ASCII prefix followed by a **single LF byte `0x0A`**, never the two visible characters `\` and `n`):

  | Purpose | Prefix | Length |
  | --- | --- | ---: |
  | Lease | `Tymora-Lease-v1` + LF (`0x0A`) | 16 bytes |
  | Signing certificate | `Tymora-SigningCert-v1` + LF (`0x0A`) | 22 bytes |
  | Key revocation | `Tymora-KeyRevocation-v1` + LF (`0x0A`) | 24 bytes |

  Neither certificate nor revocation payloads may reuse another payload's domain separator.
- Signed payloads must serialize with **RFC 8785 JCS** (not generic `json.dumps(sort_keys=True)`): UTF-16 code-unit property sorting, reject unpaired UTF-16 surrogates, canonical string escaping, raw unescaped UTF-8 for valid Unicode, no insignificant whitespace, do not escape `/`, reject floats/`Decimal`/`NaN`/±Infinity, and bound integers to `-(2^53 - 1)` through `+(2^53 - 1)`. Deterministic test vectors must cover ordering, escaping, numeric boundaries, and rejection cases.
- **Key provisioning (D6):** Production and development fail closed if required keys are missing, corrupted, or mismatched. Automated test environments use dedicated temporary key fixtures. There is no general-purpose security bypass flag.
- Keep old public certificates available through the maximum outstanding lease lifetime plus 10 minutes. On key compromise, stop signing, publish a root-signed revocation record, reject the compromised `kid`, rotate under the offline root, and reconcile affected leases; owner waiver is the only resolution when a valid final report cannot be obtained.
- HMAC authenticates device requests; Ed25519 authenticates backend-issued lease contracts. They are distinct keys and protocols.

## 3. Authorization matrix

All routes remain loopback-bound in local v0.1. Host validation applies to every route. The global `TYMORA_ALLOW_TRUSTED_LOCAL_SERVICES` switch must never grant access to owner routes.

| Endpoint class | Browser/owner | Active enrolled device | Revoked device | Enrollment token holder | Unauthenticated local process |
| --- | --- | --- | --- | --- | --- |
| Health | Read | Read | Read | Read | Read-only health only |
| Focus sessions | Existing browser CSRF rules | Deny | Deny | Deny | Deny |
| Reward policy | Existing browser CSRF rules | Deny | Deny | Deny | Deny |
| Extension quote/confirm | Existing browser CSRF rules | Deny | Deny | Deny | Deny |
| Debt/wallet reads | Browser read rules | Deny | Deny | Deny | Deny |
| Entertainment lifecycle/list/detail | Browser CSRF for mutations; browser-origin read policy | Deny | Deny | Deny | Deny |
| Device/target management | Browser CSRF; owner authorization | Own identity/status only where explicitly exposed by agent state | Deny | Deny | Deny |
| Agent state/command poll/ack/renew | Deny | HMAC + nonce + device/session binding | Deny | Deny | Deny |
| Agent command completion | Deny | HMAC + nonce + exact command/lease binding | Decommission only: exact pre-revocation lease/command final report; compromise: deny all | Deny | Deny |
| Enrollment redemption | Deny | Deny | Deny | One-time token only | Deny |
| Recovery/waiver | Browser CSRF + owner authorization | Deny | Deny | Deny | Deny |

### 3.1 Middleware partition

- **Owner/browser routes:** always require loopback Host plus strict browser Origin/Referer allowlist, Sec-Fetch-Site policy, and `X-Tymora-Request` on mutations. Requests classified as non-browser are rejected even when trusted local services are enabled. Agent credentials are not accepted as owner authentication.
- **Authenticated agent routes:** Agent endpoints under `/api/v1/agent/*` require HMAC device authentication, timestamp, nonce, device status, and resource binding. Browser CSRF headers are not agent authentication. These routes must not fall through to the global trusted-local-service bypass. **Initial enrollment redemption is the explicit D7 exception:** `POST /api/v1/agent/enrollments` uses only a single-use enrollment token, with atomic redemption under `BEGIN IMMEDIATE`; it does not require device HMAC authentication or a mandatory `Idempotency-Key`.
- **Enrollment redemption:** accepts only a one-time enrollment token verifier, rate-limited and consumed atomically under `BEGIN IMMEDIATE`; it is not a general agent credential.
- **Unauthenticated local processes:** may access only the explicitly public health endpoint. No agent state, lease, command, owner, wallet, debt, focus, policy, or device data is exposed.
- Owner and agent route classes are explicit route metadata/allowlists, not inferred solely from the presence/absence of Origin.

## 4. Session and command state machine

### 4.1 Session state invariant

While a Pause/Stop command is unresolved, `EntertainmentSession.status` remains `active`. The unresolved command blocks all lease issuance/renewal. Do not introduce `transition_pending` as a session status: existing `focus_service._assert_no_active_entertainment()` checks `status == 'active'`, and changing the status early could violate ADR-010 by allowing focus to start while the agent still enforces entertainment.

A paused session is only entered after the agent completion is accepted and the final lease is settled, or after an explicit owner waiver. Focus/entertainment mutual exclusion checks and the corresponding state transitions occur in the same `BEGIN IMMEDIATE` transaction in both directions.

### 4.2 Command states

Persisted states: `pending`, `acknowledged`, `recovery_required`, `completed`, `waived`, `superseded`. There is no separate `executing` state: the agent's final completion request is the only authoritative evidence that enforcement has stopped. Attempts, deliveries, timeouts, and non-authoritative progress are append-only events.

| Current state | Event | Next state | Result |
| --- | --- | --- | --- |
| none | Owner Pause/Stop, session active, no unresolved command | pending | Create command, bind device and current unsettled lease if present; keep session active; block renewal |
| pending | Agent acknowledges exact command | acknowledged | Record acknowledgement; session remains active |
| pending | Ack deadline expires | recovery_required | Record timeout event; lease/session remain unresolved/active |
| acknowledged | Completion deadline expires | recovery_required | Record timeout event; no settlement or finalization |
| pending/acknowledged/recovery_required | Valid complete request | completed | Atomically settle lease if bound, close segment, release authorization on Stop, finalize session |
| recovery_required | Owner waiver | waived | Cancel unresolved lease using §5; append immutable audit; finalize requested Pause/Stop |
| pending/acknowledged/recovery_required Pause | Owner escalates to Stop | old command superseded; new Stop pending | Same transaction; preserve old command/event history and bind same unresolved lease |
| completed/waived/superseded | Stale ack | unchanged | 409 invalid transition; never regress |
| completed | Identical completion replay | completed | Return original result |
| completed/waived | Conflicting or late report | unchanged | 409; no accounting mutation |

A same-intent owner retry with the same idempotency key and matching request hash returns the original command. Any different idempotency key while a command is unresolved returns 409 `INVALID_STATE_TRANSITION` with the existing command ID in error details, even when intent matches. A replay of the original Pause key after its command was superseded returns the original Pause command representation with status `superseded` and never recreates it. A Pause may be superseded by Stop; Stop is not superseded by Pause. A recovery-required Stop is resolved only by valid completion or owner waiver.

### 4.3 Zero-lease command

An active session can have no unsettled lease when Pause/Stop is requested (for example, the previous lease was already settled). The command still binds to the device with `lease_id = NULL`. Agent completion confirms enforcement is stopped and atomically finalizes the session without lease settlement. No synthetic report is created.

### 4.4 Stop finalization

After final lease settlement (or when no lease exists), Stop finalization calls `debt_service.release_extension_authorization_in_tx()` if an active authorization has unused exposure. This is in the same `BEGIN IMMEDIATE` transaction as command completion and session finalization. Pause does not release an otherwise valid unused extension authorization.

## 5. Waiver accounting contract

Waiver is permitted only after the lease is past its signed expiry plus a 10-second reconciliation grace, or when a valid owner-reviewed device shutdown/revocation event proves the agent cannot continue enforcement. The owner confirmation states that exact usage is unknown and the agent's bounded lease has expired; waiver is an administrative resolution, not evidence of zero usage.

### 5.1 Wallet entitlement

Within one `BEGIN IMMEDIATE` transaction:
1. Re-read and lock logically the lease, command, reservations, session, and device.
2. Require lease status `active` or `unsettled_missing`; reject settled/cancelled or mismatched device/command.
3. Resolve active reservations as `released`, `consumed_seconds = 0`, `released_seconds = reserved_seconds`, `resolved_at = resolved_now`.
4. Mark lease `cancelled`; create no `EntertainmentLeaseReport`, no `WalletTransaction`, and no `WalletAllocation`.
5. Call `wallet_service.materialize_expired_lots(session, now_utc=resolved_now)` after reservation release in the same transaction.
6. Close any open `EntertainmentSessionSegment` in the same transaction with `ended_at = resolved_now` and `duration_seconds` equal to accepted usage accumulated in that segment; never infer missing usage.
7. Append immutable recovery/waiver audit and set command `waived`; then finalize Pause/Stop.

This does not assert that actual usage was zero. It releases only the accounting reservation because the owner explicitly accepts irreducible uncertainty after bounded lease expiry.

### 5.2 Extension entitlement

Within the same transaction, mark the lease `cancelled`; do not create a `DebtLot`, `EntertainmentLeaseReport`, or change `ExtensionAuthorization.consumed_seconds`. A Pause waiver leaves unused authorization active. A Stop waiver releases remaining authorization through `debt_service.release_extension_authorization_in_tx()` after the lease is cancelled.

### 5.3 Late reports and audit

A lease cancelled by waiver cannot be revived. Late agent report or completion returns 409 `LEASE_ALREADY_RESOLVED`. `lease_recovery_audits` is append-only and stores actor, action (`evidence_reconciled` | `owner_waiver`), `target_action` (`pause` | `stop` for `owner_waiver`; `NULL` for `evidence_reconciled`, **D3**), session, lease, command, entitlement type, prior/final status, mandatory review note, resolved timestamp, and idempotency key. No audit or command history is deleted or cascaded.

## 6. Database and Migration 0007 contract

Migration `0007_stage_3_3_agent_commands_and_recovery` is a frozen online-only migration contract implemented in PR B. It must preflight historical data, preserve all existing Stage 3.1/3.2 indexes and rows, run `PRAGMA foreign_key_check`, and contain no cascade deletes on command, event, credential, nonce, or recovery-audit records.

### 6.1 Enrollment and devices

- `enforcement_enrollment_tokens`: `id` UUID PK; `token_verifier` unique 64-char hex SHA-256 verifier; nullable `replaces_device_id` FK to `enforcement_devices.id` (**D4**); `created_at`, `expires_at`, nullable `redeemed_at`, nullable `redeemed_device_id` FK; `created_by`; `CHECK(expires_at > created_at)`; one-time redemption under `BEGIN IMMEDIATE`; rate-limit failures by token verifier and local source.
- `enforcement_devices`: `id` UUID PK; `display_name` varchar(120) trimmed 1–120 chars; `status` in active/revoked; `credential_ciphertext` blob (AES-256-GCM); `credential_key_id` varchar(64); `credential_version` integer >=1; nullable `replaced_device_id` FK to `enforcement_devices.id` (**D4**); `created_at`, nullable `revoked_at`, nullable `last_seen_at`, nullable `revoke_reason` in (`decommission`, `compromise`); `target_version` integer NOT NULL >=0; `target_hash` CHAR(64) NOT NULL; status/revocation timestamp consistency CHECK. Credential ciphertext is encrypted with an OS-protected master key outside SQLite. Revoked device rows are never reactivated, and every re-enrollment creates a new `device_id`. No prior-credential grace columns or overlap window exist. Append-only `device_credential_audits` records enrollment/re-enrollment/revocation, `replaced_device_id` (**D4**), credential version, reason, actor, nullable `idempotency_key` (required on owner revocation; `NULL` on initial enrollment per **D7**), and timestamp.
- `enforcement_targets`: `id` UUID PK; `device_id` FK; `target_key` varchar(255); `display_name` varchar(120); `enabled` boolean; `force_terminate` boolean default false; `created_at`, `updated_at`; unique `(device_id, target_key)`; executable identity validation; no cascade delete.
- `enforcement_devices` stores `target_version` INTEGER NOT NULL CHECK >= 0 and current `target_hash` CHAR(64) NOT NULL (SHA-256 of RFC 8785 canonical JSON for the sorted enabled target set). A changed target PUT increments version and writes an immutable `enforcement_target_snapshots` row (`id`, device FK, version, hash, canonical JSON payload, created_at; unique `(device_id, version)` and non-unique index `(device_id, hash)`). Reverting to a prior hash at a new version is allowed; unchanged-current-hash PUT is a zero-write no-op. Each new lease stores `target_snapshot_id` FK, `target_snapshot_hash`, `signing_key_id`, and `contract_version`; the signed lease embeds the same hashes.

### 6.2 Existing entertainment tables

- Add nullable `entertainment_sessions.device_id` FK to devices and nullable `entertainment_session_leases.device_id` FK. Add nullable `entertainment_session_leases.signing_key_id` VARCHAR(64) and `contract_version` INTEGER for historical compatibility; every new lease requires both. Nullable device preserves historical rows. New Stage 3.3 session creation requires a non-null active device and all new leases must match the session device.
- Preserve existing `uq_entertainment_sessions_single_open`, `uq_entertainment_lease_single_unsettled`, lease sequence uniqueness, wallet/debt report constraints, and all ledger invariants. Do not weaken the one-unsettled-lease rule.
- Historical paused sessions with NULL device remain readable and require an explicit `device_id` on resume (**D1**); an active legacy session with NULL device at startup is an integrity error requiring owner recovery. A correctly bound revoked device remains in report-only recovery mode, never automatic reassignment.

### 6.3 Commands and event/audit tables

- `session_commands`: UUID PK; `entertainment_session_id` FK NOT NULL; `device_id` FK NOT NULL; nullable `lease_id` FK to `entertainment_session_leases`; `sequence_number` integer 1..2147483647; `command_type` pause/stop; `status` pending/acknowledged/recovery_required/completed/waived/superseded; `idempotency_key` varchar(64); `request_hash` char(64); `created_at`, nullable `acknowledged_at`, nullable `completed_at`, nullable `resolved_at`; nullable `failure_code`. Unique `(entertainment_session_id, sequence_number)` and `(entertainment_session_id, idempotency_key)`. CHECKs enforce valid enums, positive bounded sequence, non-empty key, and timestamp/status consistency. Partial unique index `uq_session_commands_single_unresolved` on `entertainment_session_id` where status in ('pending','acknowledged','recovery_required').
- `session_command_events`: UUID PK; command FK NOT NULL; event sequence >=1; event_type (created/delivered/acknowledged/retry/deadline_elapsed/completion_received/failed/superseded/waived); occurred_at; actor_class; nullable details JSON; unique `(command_id,event_sequence)`. Append-only; no update/delete API.
- `lease_recovery_audits`: UUID PK; session, lease, optional command, device FKs; `action` (`evidence_reconciled`/`owner_waiver`, `ck_lease_recovery_audits_action`); nullable `target_action` (`pause`/`stop`, `ck_lease_recovery_audits_target_action`; `ck_lease_recovery_audits_action_target_consistency` requires `target_action IN ('pause','stop')` for `owner_waiver` and `target_action IS NULL` for `evidence_reconciled`, **D3**); entitlement type; prior/final lease status; mandatory trimmed `review_note`; actor; unique idempotency key; resolved_at/created_at. Append-only; unique idempotency key and indexes by lease/session.
- `device_request_nonces`: UUID PK; device FK; nonce varchar(64); timestamp; expires_at; created_at; unique `(device_id, nonce)`; CHECK expiry > created_at; index on expires_at for pruning. Prune only expired rows in a bounded maintenance transaction after 10-minute retention; nonce rows are not removed before expiry.

All foreign keys above use RESTRICT/NO ACTION, never ON DELETE CASCADE. Audit/event tables have no update/delete application methods. Check timestamp constraints at both DB and service layers. Migration preflight rejects sequence overflow and invalid historical relationships before schema changes.

## 7. Transaction and service invariants

- Lease renewal re-reads session status, device status, unresolved command, unresolved lease, active policy, and target snapshot inside the same `BEGIN IMMEDIATE` transaction before issuing a lease. Pause/Stop creation uses the same write serialization and binds the currently unsettled lease, so no lease can be issued after the transition commits.
- Entertainment start/resume checks active focus inside the same `BEGIN IMMEDIATE` transaction as its state transition. Focus start/resume checks active entertainment; unresolved Pause/Stop leaves entertainment status active and therefore continues to block focus under ADR-010.
- Wallet lease orchestration must pass `EntertainmentPolicy.max_lease_seconds` explicitly to `wallet_service.reserve_credits_for_lease_in_tx()`; it must not silently use the primitive's 30-second default when active policy differs. Extension issuance must use the same active policy bound.
- `total_active_seconds` is the sum of accepted active seconds reported across wallet and extension leases (one shared clock, not per process). An open segment keeps `duration_seconds = NULL`; accepted report settlement updates session/segment accumulated usage, and closing a segment sets `ended_at` plus its final accepted `duration_seconds`. Waiver closes an open segment using accepted usage only, never an estimate of missing lease time. `credits_deducted_seconds` is the sum of accepted positive wallet lease spend seconds only; extension debt seconds are not wallet credits. Update both exactly once during accepted report settlement, never from agent-supplied session totals.
- Extension confirmation rejects a session with an unresolved Stop command. Stop finalization releases unused authorization in the same transaction after final lease settlement.
- No transaction waits for agent network I/O. All cross-row invariants use `BEGIN IMMEDIATE`.

## 8. Startup and reconnect recovery

On FastAPI `_lifespan` startup, run a read-only integrity scan before accepting agent lease operations:
1. Verify each active entertainment session has a non-null existing device binding; a missing binding raises `EntertainmentRecoveryIntegrityError`. A revoked bound device is a valid recovery condition: for decommission permit only the exact pre-revocation final report; for compromise deny all post-revocation requests. Deny renewals/ordinary operations in either case.
2. Verify no session has more than one unresolved command and no device/session has more than one unsettled lease.
3. Verify every command's session/device/lease bindings agree and any bound lease belongs to the same session/device.
4. Verify command status/timestamp combinations and that completed/waived commands have no unresolved bound lease.
5. Verify active extension authorization exposure reconciles with debt lots and no completed Stop retains unused exposure.
6. Verify target snapshots and signing-key identifiers referenced by outstanding leases remain resolvable.
7. Verify SQLite foreign keys and critical partial unique indexes are present.

Startup must not settle, cancel, expire, waive, synthesize reports, or finalize sessions. If integrity checks fail, agent lease/command routes remain unavailable and the error is surfaced for owner recovery. Pending commands and leases remain durable. Agent reconnect follows ordinary HMAC and idempotent completion/reconciliation; it does not bypass startup checks.

Before accepting agent lease operations, `_lifespan` validates that the OS-protected HMAC master key and active Ed25519 private signing key can be loaded and that the active signing key matches its configured public certificate. Windows uses DPAPI/service-identity protected key material; Linux Lovshik Hub uses a root-owned systemd credential or equivalent OS secret store, never a repository or unprotected `.env` file. Production and development fail closed on missing, corrupted, or mismatched key material; automated test environments use dedicated temporary key fixtures with no general-purpose bypass flag (**D6**).

After the read-only startup scan succeeds, a bounded command-deadline reconciler runs every 5 seconds. Each tick first performs a short read-only SELECT for overdue work and opens `BEGIN IMMEDIATE` only when work is present, reducing idle multi-process write-lock contention. `_lifespan` finally cancels and awaits/joins the reconciler task before calling `engine.dispose()`. It marks a lease `unsettled_missing` only after the persisted lease expiry plus the 10-second reconciliation grace, using the existing lease service primitive. It never cancels a lease, creates a report, or finalizes a session. Multiple backend processes are safe because state predicates and event sequence allocation are serialized in SQLite. Every agent retry uses a fresh HMAC nonce and timestamp but reuses the same Idempotency-Key for the same operation.

## 9. API contract reconciliation

The Stage 3.3 API surface is reconciled with existing `docs/api/API_SPEC.md` names:

### Owner/browser
- `POST /api/v1/entertainment-sessions` — create session bound to one active device; 201.
- `GET /api/v1/entertainment-sessions`, `/current`, `/{session_id}` — read-only list/current/detail.
- `POST /api/v1/entertainment-sessions/{session_id}/pause` and `/stop` — required Idempotency-Key; 202 when an agent command is pending, 200 for already-paused clean Stop.
- `POST /api/v1/entertainment-sessions/{session_id}/resume` — 200; optional `device_id` (mandatory when resuming a historical paused session with `device_id IS NULL`; mismatch returns `409 INVALID_STATE_TRANSITION`; atomic bind + resume + ADR-010 check inside `BEGIN IMMEDIATE`, **D1**); requires no unresolved lease/command and no active focus.
- `GET /api/v1/devices` (read-only, ordered `created_at DESC, id DESC`, non-secret fields only; see [API addendum](../api/STAGE_3_3_API_ADDENDUM.md)); `POST /api/v1/devices/{device_id}/revoke`; `GET/PUT /api/v1/devices/{device_id}/targets`. Credential re-enrollment token creation (with `replaces_device_id`, **D4**) and lost-response `token_id` status inspection (returning `redeemed_device_id`, **D7**) are local owner CLI operations, not browser HTTP endpoints.
- `POST /api/v1/entertainment-sessions/{session_id}/recovery/waive` — required Idempotency-Key and mandatory review_note/confirmation; command-less waiver requires explicit `target_action: "pause" | "stop"` (**D3**).

### Agent
- `POST /api/v1/agent/enrollments` — one-time token redemption under `BEGIN IMMEDIATE` (**D7**); no mandatory `Idempotency-Key`, no device HMAC auth; returns plaintext HMAC secret only in initial HTTP `201`; never cached in `idempotency_records`.
- `GET /api/v1/agent/state`; `GET /api/v1/agent/commands/next`.
- `POST /api/v1/agent/leases/renew` — check unresolved command before prior-lease settlement (**D2**). If an eligible naturally expired prior lease is settled but the next lease cannot be issued, commit the settlement and return HTTP `200` with `prior_settlement`, `next_lease: null`, `cutoff_required: true`, and `denial_reason` (`"INSUFFICIENT_CREDITS"` for wallet exhaustion; `"EXTENSION_NOT_AVAILABLE"` for exhausted, unavailable, released, or revoked extension). Never roll back a valid previous settlement. A pending command returns `409` before settlement; its bound lease remains for command completion/recovery.
- `POST /api/v1/agent/leases/{lease_id}/report` — natural-expiry/ordinary standalone report only, not command-bound final settlement.
- `POST /api/v1/agent/commands/{command_id}/ack`.
- `POST /api/v1/agent/commands/{command_id}/complete` — one atomic request containing enforcement-stopped confirmation and final report if command has a lease. A command with NULL lease_id completes without a report.

All agent GET and POST routes require HMAC + freshness + device authorization. Owner routes require browser CSRF and owner authorization. Device revoke/rotate, target, list/current/detail, and recovery routes are explicit contracts; no agent credential can call them.

## 10. Independent-review finding closure map

| Finding | Resolution location |
| --- | --- |
| ARCH-001 — API contract drift and split completion | §9; API addendum; command completion is one atomic endpoint; API_SPEC-compatible owner routes and missing list/current/device/target/recovery routes are defined. |
| ARCH-002 — route isolation and cryptographic gaps | §§1–3; security addendum; proposed ADR-018. All agent GET/POST routes authenticate; owner routes remain browser-only. |
| ARCH-003 — waiver accounting and late-report race | §5; database addendum; waiver, reservation release, overdue-lot materialization, extension exposure and append-only audit are transactional. |
| ARCH-004 — ADR-010, policy lease limit and counters | §§4 and 7; session remains active during pending command; policy max lease is passed to wallet primitive; Stop releases unused extension exposure. |
| ARCH-005 — command state machine and escalation | §4; command states, deadlines, retries, idempotency, Pause-to-Stop supersession and zero-lease completion are explicit. |
| ARCH-006 — persistence/migration gaps | §6; database addendum specifies enrollment/device/target/snapshot/command/event/nonce/recovery tables, FKs, indexes and historical NULL compatibility. |
| ARCH-007 — startup recovery | §8; read-only startup integrity scan and non-destructive failure behavior are defined. |
| ARCH-008 — documentation drift | README, docs hub, ADR index, roadmap, feature backlog and current handoff are synchronized; PR description updated. |

## 11. NEW-001–NEW-008 closure map

| Finding | Resolution |
| --- | --- |
| NEW-001 — credential replacement delivery | Owner-triggered revocation followed by local CLI one-time re-enrollment token with `replaces_device_id` (**D4**); new `device_id` created on every re-enrollment; no browser secret delivery or prior-credential grace columns. §§2.1, 9; API and database addenda. |
| NEW-002 — target snapshot uniqueness | Unique `(device_id, version)` only; non-unique `(device_id, hash)` lookup index; reverting to an earlier hash is valid and unchanged PUT is a no-op. §6.1; database addendum. |
| NEW-003 — signing key persistence and distribution | New leases persist `signing_key_id` and `contract_version`; root-signed certificate is embedded in lease response; root-signed revocation list is delivered by authenticated agent state; exact LF-terminated domain separators (16/22/24 bytes) and startup key-custody validation (**D5**, **D6**). §§2.2, 8; API/database/security addenda; ADR-018. |
| NEW-004 — renewal partial-success rollback | Check pending command before settlement; commit eligible prior settlement and return explicit HTTP `200` cutoff response with `INSUFFICIENT_CREDITS` or `EXTENSION_NOT_AVAILABLE` (**D2**). §9; API addendum. |
| NEW-005 — waiver and command idempotency | Waiver closes any open segment using accepted usage only; command-less waiver requires explicit `target_action` (**D3**); terminal timestamp CHECKs are exact; distinct-key unresolved-command requests return 409; superseded-key replay is defined. §§1.7, 4.2, 5; database/API addenda. |
| NEW-006 — compromise revocation loophole | Decommission permits exact same-key final-report replay; compromise hard-blocks every post-revocation request and requires owner waiver. §§1.5, 2.1; security/API addenda; ADR-018. |
| NEW-007 — middleware, nonce and reconciler lifecycle | Explicit route-class dispatch and preflight handling; constant-time HMAC verification before nonce insertion; byte-exact raw path/query and nonce encoding; nonce committed before handler; startup key checks and reconciler cancellation/join. §§1, 8; security addendum. |
| NEW-008 — schema/document sync | Device target version/hash columns and `GET /api/v1/devices` contract are explicit; command request hash uses the repository idempotency helper contract; docs hub status reflects Stage 3.3 PR A contract freeze. Database/API addenda and docs hub. |

## 12. PR delivery plan and gate

| PR | Scope | Status |
| --- | --- | --- |
| **PR A** | T0 — Documentation contract freeze | Merged (`PR #21`, `e7026ddd`) |
| **PR B** | T1 — Database foundation and migration 0007 | Merged (`PR #22`, `a230614`) |
| **PR C** | T2 + T3 — Enrollment and cryptographic security | Merged (`PR #23`, `b0cb31d`) |
| **PR D** | T4 — Targets and session lifecycle | Merged (`PR #24`, `0e96818`) |
| **PR E** | T5 — Sequential lease engine | Merged (`PR #25`, `09c2c85`) |
| **PR F** | T6 — Durable Pause/Stop commands | In progress (authorized; branch `feat/m3-stage-3-3-pr-f-durable-pause-stop`) |
| **PR G** | T7 — Recovery and reconciler | Not started (not authorized) |
| **PR H** | T8 — Integration and release gate | Not started (not authorized) |

Architecture baseline (`PR #20`) is merged at `11798bcb86a41d01ef74d6aa660f93eba13e86b64ae5f6ac51da51a563c291a5`; PR A (`#21`, `e7026ddd`), PR B (`#22`, `a230614`), PR C (`#23`, `b0cb31d`), PR D (`#24`, `0e96818`), and PR E (`#25`, `09c2c85`) are merged. The owner separately authorized PR F (T6) only. PR G–H, Stage 3.4, and Stage 3.5 remain blocked until separately authorized.
