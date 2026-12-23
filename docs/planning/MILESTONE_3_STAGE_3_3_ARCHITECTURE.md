# Milestone 3 Stage 3.3 — Controlled Entertainment Lifecycle & Agent Lease Architecture

> **Status:** Architecture proposal for owner review. No Stage 3.3 implementation is authorized by this document.
> **Baseline:** `main` at `be07da535c1bbc86fed33269e0a13da887d94818367cc078676145546a7170ff` (PR #19 merged).
> **Scope:** Backend entertainment-session lifecycle, sequential agent leases, durable owner-initiated Pause/Stop commands, device binding, reconciliation and recovery.
> **Explicitly out of scope:** Windows process enforcement implementation (Stage 3.4), dashboard UI implementation (Stage 3.5), browser/website blocking, Android, and production deployment.

---

## 1. Purpose and architecture status

Stage 3.3 connects the Stage 3.1 wallet lease primitives and Stage 3.2 extension/debt primitives to a controlled entertainment-session lifecycle and an authenticated agent API. It must not duplicate accounting logic already implemented in the wallet and debt services.

This document separates:
- **Accepted owner direction:** An owner/dashboard may initiate Pause and Stop. The backend durably records the request, the Windows agent acknowledges and executes it, and the agent submits the final usage report. A command being delivered or acknowledged is not proof that the session has paused/stopped.
- **Proposed protocol details:** Command states, schema, endpoint shapes, timeout/retry behavior, reconciliation and administrative recovery described below. These details require architecture review before being treated as accepted implementation requirements.

No code, migration, API, or Windows agent work is authorized by this proposal.

## 2. Verified baseline and gaps

The following are present on the reviewed Stage 3.2 baseline:
- Wallet lease reservation and settlement primitives in `wallet_service`, including FIFO credit-lot reservations, durable reports, idempotent settlement, and `unsettled_missing` handling.
- Extension lease issuance and settlement primitives in `debt_service`, including extension exposure accounting, durable reports, and debt-lot creation only for accepted positive usage.
- Existing `EntertainmentSession` and `EntertainmentSessionSegment` models.
- Focus start/resume checks for active entertainment inside the same `BEGIN IMMEDIATE` transaction boundary.

The following are not implemented:
- Entertainment start/pause/resume/stop orchestration or HTTP routes.
- Public agent lease routes and device enrollment/authentication.
- Device-to-lease binding, durable session commands, command delivery/acknowledgement, or owner recovery.
- Startup reconciliation for entertainment leases and pending transitions.
- The reverse ADR-010 guard: entertainment start/resume must reject an active focus session in the same transaction that performs the transition.

`X-Tymora-Request` is a browser CSRF marker, not agent authentication. It must not be reused as an agent credential.

## 3. Architectural responsibilities

### 3.1 Backend control plane

The backend remains authoritative for:
- Session state and segment boundaries.
- Wallet and extension entitlement selection.
- Lease issuance, limits, expiry and settlement.
- Device enrollment status and revocation.
- Durable command state and recovery audit history.

Recommended service boundaries:
- **Entertainment lifecycle service:** start, pause, resume, stop, session segment transitions and ADR-010 checks.
- **Agent lease orchestration service:** device-bound renewal, report validation, entitlement dispatch and command coordination.
- **Device service:** enrollment redemption, credential verification, rotation and revocation.
- **Recovery service:** stale lease/command reconciliation and audited owner recovery.

These are logical responsibilities; implementation may reuse existing service modules where that avoids unnecessary abstractions.

### 3.2 Existing accounting services remain authoritative

The orchestration layer must inspect the persisted lease `entitlement_type` and dispatch to the existing service:
- `wallet_service.settle_lease_reservation_in_tx()` for wallet leases.
- `debt_service.settle_extension_lease_report_in_tx()` for extension leases.

Do not merge these accounting domains or recreate FIFO allocation/debt logic in the agent router. A single orchestration transaction may call the appropriate existing in-transaction primitive, but each primitive remains the accounting authority.

Missing or uncertain usage must never be converted automatically into debt, and no timeout may synthesize a zero-second report.

## 4. Session lifecycle and mutual exclusion

Proposed public lifecycle:
- `POST /api/v1/entertainment-sessions` — start.
- `POST /api/v1/entertainment-sessions/{session_id}/resume` — resume.
- `POST /api/v1/entertainment-sessions/{session_id}/commands/pause` — request pause.
- `POST /api/v1/entertainment-sessions/{session_id}/commands/stop` — request stop.
- Read-only current/detail endpoints may be added to support dashboard state.

Start and resume must check for an active focus session and perform the conflict check plus state transition inside the same `BEGIN IMMEDIATE` transaction. Focus start/resume already checks for active entertainment; the reverse check is required to complete ADR-010. Paused focus and paused entertainment sessions may coexist. Conflicts return the established HTTP 409 conflict envelope.

Only one non-terminal entertainment session should exist according to the existing partial-unique-index model. A session with an unresolved lease or transition must not be bypassed by starting another session.

## 5. Sequential lease lifecycle

1. Start/resume verifies an enrolled, non-revoked device and eligible wallet/extension entitlement.
2. Backend issues a bounded lease bound to the session and device. It uses the existing wallet or extension service to reserve/authorize the exact seconds.
3. Agent enforces only the received server-authorized lease. It cannot extend a lease or approve an extension locally.
4. Agent submits a final usage report for the lease. The backend validates device, lease, report bounds and idempotency, then dispatches settlement by persisted entitlement type.
5. Only after successful settlement may the backend issue the next sequential lease or finalize a session transition.

An unresolved active or `unsettled_missing` lease blocks subsequent lease issuance. A lease report cannot exceed its authorized seconds. A duplicate identical report returns the original durable result; a conflicting report for an already-settled lease returns 409.

Lease signing/binding must continue to satisfy ADR-011 and ADR-013. The exact cryptographic envelope, key rotation, clock-skew tolerance, and canonical serialization must be confirmed against ADR-011 before implementation; this proposal does not replace that contract.

## 6. Owner-initiated Pause/Stop command protocol

### 6.1 Accepted interaction

The owner/dashboard may initiate Pause or Stop. The backend creates a durable command and immediately prevents further lease renewal for that session. The agent retrieves and acknowledges the command, stops enforcement, and submits the final usage report. The backend settles that report and only then finalizes the session as `paused` or `completed`.

The initial dashboard response should indicate that the transition is pending (for example, HTTP 202). It must not display a confirmed paused/stopped state until the backend has settled the final lease and committed the final session transition.

If the session is already paused and has no unresolved lease, Stop may be finalized immediately because enforcement is already stopped; this shortcut must still be atomic and audited.

### 6.2 Proposed command states

| State | Meaning |
| --- | --- |
| `pending` | Persisted and available for agent delivery. |
| `acknowledged` | Agent accepted the command; execution is not yet proven. |
| `executing` | Agent reports it has stopped the controlled enforcement path and is preparing the final report. |
| `completed` | Final report settled and session transition committed. |
| `failed` | Agent reported an execution failure. Session remains transition-pending/recoverable. |
| `timed_out` | A delivery/execution deadline elapsed. This is not successful completion. |
| `recovery_required` | Automatic completion cannot be established; owner recovery is required. |

A failed, timed-out or recovery-required command remains unresolved for session-control purposes. These labels must not release a lease, clear reservations, or mark the session paused/completed.

### 6.3 Proposed flow

1. Owner requests Pause/Stop.
2. Inside `BEGIN IMMEDIATE`, backend validates owner authority and session state, inserts a command with a unique sequence, and blocks further renewals.
3. Agent polls for the next command using device authentication.
4. Agent acknowledges the same command ID. Re-delivery returns the same command; acknowledgement is not proof of execution.
5. Agent reports execution started/completed and submits the final usage report referencing the command and outstanding lease.
6. Backend validates the report and dispatches settlement to the correct accounting service.
7. In the same transaction boundary, backend closes the active segment and changes the session to `paused` or `completed`, then marks the command completed.
8. Dashboard reads the committed state.

At most one unresolved transition command may exist per session. Repeating the same request returns the existing command; a conflicting Pause/Stop request returns 409 until the first transition is reconciled.

## 7. Proposed durable data model

### 7.1 `session_commands`

Proposed fields:
- `id` UUID primary key.
- `session_id` FK to entertainment session.
- `device_id` FK to enrolled device.
- `sequence_number` integer, unique per session.
- `command_type` (`pause` or `stop`).
- `status` from the state set above.
- `created_at`, `expires_at`, nullable `acknowledged_at`, `execution_started_at`, `completed_at`.
- Nullable bounded `failure_code` / `failure_reason` fields; do not store secrets or private process content.

Constraints:
- Unique `(session_id, sequence_number)`.
- At most one unresolved transition command per session (SQLite partial unique index or equivalent transaction-enforced invariant).
- Valid status/timestamp combinations.
- Completed command history is append-preserved; do not delete it as routine cleanup.

### 7.2 Attempt/audit history

A separate append-only `session_command_attempts` table is recommended to preserve delivery, acknowledgement, execution, failure and retry evidence without overwriting prior attempts. Include command FK, device FK, attempt sequence, event type, server receipt time, and a bounded diagnostic code. Agent-provided timestamps are evidence only; server timestamps remain authoritative for deadlines.

### 7.3 Device and lease binding

A lease must be bound to the enrolled device that received it. Reuse the accepted ADR-013 per-device credential lifecycle. Do not persist plaintext enrollment tokens or device credentials. Device revocation blocks new leases and commands; a narrow authenticated reconciliation path may remain available for already-issued leases, with its scope explicitly specified and audited.

Whether device identity is stored directly on the lease or enforced through an immutable lease-to-device association must be decided before the migration. It must be impossible for another device to submit a valid report for the lease.

## 8. Proposed API surface

Agent endpoints (all require device authentication and replay protection):
- `GET /api/v1/agent/state` — authoritative device/session/lease/command state.
- `GET /api/v1/agent/commands/next` — retrieve pending command.
- `POST /api/v1/agent/commands/{command_id}/ack` — acknowledge receipt.
- `POST /api/v1/agent/commands/{command_id}/executing` — report execution start.
- `POST /api/v1/agent/commands/{command_id}/complete` — submit final usage report and complete the transition atomically.
- `POST /api/v1/agent/leases/renew` — request next bounded lease.
- `POST /api/v1/agent/leases/{lease_id}/report` — submit ordinary lease report when no transition command is pending.
- `POST /api/v1/agent/enrollments/redeem` — redeem one-time enrollment token.

Owner/control-plane endpoints:
- Start/resume session routes above.
- Pause/Stop command creation routes above.
- Owner-authorized device list/revoke/rotate routes, with exact paths to be aligned with ADR-013 and the eventual dashboard auth contract.
- Read-only command/session status endpoints.

The exact request/response schemas, idempotency-key scope, status codes and error codes are implementation contracts to be finalized before coding. Agent command/report endpoints must not accept browser CSRF headers as a substitute for device authentication.

## 9. Failure, retry and recovery

Delivery is at-least-once, not exactly-once. Durable IDs and idempotent processing provide safe retries.

| Failure | Required behavior |
| --- | --- |
| Agent does not poll | Keep command pending; redeliver same command ID. |
| ACK response is lost | Agent retries same ACK; backend returns original result. |
| Agent disappears after ACK | Do not finalize; transition remains pending and eventually requires reconciliation. |
| Enforcement stopped, report response lost | Agent retries the same final report. |
| Report committed, response lost | Replay returns original settlement; do not settle twice. |
| Different report for settled lease | Reject with 409. |
| Agent/device revoked | Reject new leases/commands; preserve narrowly scoped reconciliation for an already-issued lease if approved. |
| Server restarts | Restore pending commands and leases from DB; do not auto-finalize or synthesize usage. |
| Lease/command deadline passes | Mark for recovery; do not assume zero usage or create debt. |

Owner recovery options proposed:
1. **Evidence-backed reconciliation:** Reconnected agent submits the original final usage report, which is settled normally.
2. **Administrative waiver:** Owner explicitly acknowledges uncertainty and resolves the outstanding lease without claiming verified usage. Preserve the original lease/report history and append owner identity, reason, server timestamp and exact affected reservation/exposure. Release wallet reservation or extension exposure only through a dedicated audited operation. Never fabricate usage, create debt, or silently delete the lease.

Extension authorization release/revocation must continue to reject unresolved extension leases until a valid report or explicit audited recovery resolves them.

## 10. Transaction and concurrency rules

All transitions that can race must use the repository's `BEGIN IMMEDIATE` discipline:
- Start/resume conflict check plus session transition.
- Lease renewal and outstanding-lease check.
- Command creation and renewal freeze.
- Command completion, final report settlement, segment close and session finalization.
- Owner recovery and release of reservation/exposure.

Required invariants:
- A Pause/Stop request prevents any later lease from being issued for that session.
- No session finalizes while its lease is unresolved.
- No second transition command is created while one is unresolved.
- Stale or duplicate agent messages cannot override a newer state.
- One unresolved lease per session remains enforced by existing lease constraints.
- Wallet and extension settlement remain separate.
- Server time controls issuance, expiry and deadlines.

## 11. Security and privacy

- Device credentials are unique, high entropy, verifier-hashed server-side, protected locally using Windows DPAPI or equivalent, revocable and rotatable per ADR-013.
- Enrollment token generation remains a trusted local administrative bootstrap operation; do not add a browser endpoint that returns reusable enrollment secrets.
- Every agent write is authenticated to one device and bound to the relevant lease/session/command.
- Add request replay protection (timestamp + nonce or an equally strong reviewed mechanism) separately from idempotency keys.
- The owner/control plane must authenticate owner actions. The current browser CSRF marker is not owner authentication; dashboard identity/session authorization remains an explicit integration dependency.
- Do not collect process titles, screenshots, keystrokes, page contents, messages or documents. Agent diagnostics must be bounded and avoid private content.
- Fail closed when the agent cannot establish a valid server-authorized state.

## 12. Required test plan before implementation approval

Architecture-level test requirements:
- ADR-010 mutual exclusion in both directions under concurrent start/resume races.
- Session lifecycle state/segment invariants and single non-terminal session.
- Device enrollment one-time redemption, expiry, wrong-device, revoked-device, credential rotation and secret non-disclosure.
- Lease-to-device binding, request replay protection, idempotent renewal/report and wrong-device rejection.
- Wallet and extension lease dispatch to the correct settlement service.
- Report bounds, duplicate identical report replay, conflicting replay 409, and durable zero-second report behavior.
- Command delivery redelivery, duplicate ACK, execution failure, timeout, reconnect, server restart and stale-message handling.
- Pause/Stop renewal freeze and atomic final settlement + segment/session/command finalization.
- No auto-zero/no automatic debt on missing reports.
- Owner waiver audit, reservation/exposure release, and extension authorization reconciliation.
- Full SQLite concurrency tests using independent sessions/engines and barriers where appropriate; migration upgrade/downgrade and schema parity.

## 13. Open decisions before implementation

1. Exact owner authentication/authorization contract for dashboard-initiated session commands.
2. Device binding representation on leases and migration constraints.
3. Lease signature/envelope and key-management alignment with ADR-011.
4. Replay-protection wire format, nonce storage/retention and clock-skew limits.
5. Command polling cadence, delivery/execution deadlines and retry/backoff policy.
6. Whether command completion and final lease report are one endpoint (preferred for atomicity) or two linked operations.
7. Exact semantics and authorization scope of post-revocation reconciliation.
8. Administrative waiver policy: who may invoke it, required reason/evidence, and whether a second confirmation is required.
9. Startup reconciliation behavior and whether any command state can be safely auto-advanced based on persisted evidence.

These are review items, not silently accepted defaults.

## 14. Stage boundary and implementation gate

Stage 3.3 may implement only after the owner approves this architecture and explicitly authorizes implementation. Stage 3.4 remains the Windows enforcement agent; Stage 3.5 remains the dashboard UI. This documentation PR must not contain backend code, migrations, runtime configuration, or tests.

Related records: [ADR-010](../adr/ADR-010-focus-entertainment-mutual-exclusion.md), [ADR-011](../adr/ADR-011-server-authoritative-entertainment-entitlements.md), [ADR-012](../adr/ADR-012-explicit-extension-debt-accounting.md), [ADR-013](../adr/ADR-013-windows-enforcement-agent.md), [ADR-014](../adr/ADR-014-owner-initiated-session-transitions.md).
