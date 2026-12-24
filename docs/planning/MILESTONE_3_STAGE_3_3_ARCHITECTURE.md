# Milestone 3 Stage 3.3 — Controlled Entertainment Lifecycle & Agent Lease API Architecture

- **Status:** Accepted architecture baseline (`PR #20` merged); implementation contracts frozen in PR A (PR B–H unimplemented and separately gated)
- **Baseline:** `main` at `11798bcb86a41d01ef74d6aa660f93eba13e86b64ae5f6ac51da51a563c291a5` (Stage 3.3 architecture baseline merge; prior Stage 3.2 T6 closeout was `be07da535c1bbc86fed33269e0a13da887d94818367cc078676145546a7170ff`, PR #19)
- **Scope:** Documentation and contract freeze only. No runtime implementation is authorized by this document.
- **Related decisions:** ADR-010, ADR-011, ADR-012, ADR-013; accepted Stage 3.3 contract ADRs ADR-014 through ADR-018.

> **Binding resolution:** The original proposal's provisional/open sections are superseded by [MILESTONE_3_STAGE_3_3_ARCHITECTURE_RESOLUTION.md](MILESTONE_3_STAGE_3_3_ARCHITECTURE_RESOLUTION.md). Supporting contracts: [API addendum](../api/STAGE_3_3_API_ADDENDUM.md), [Migration 0007 database addendum](../database/STAGE_3_3_DATABASE_ADDENDUM.md), [security addendum](../architecture/STAGE_3_3_SECURITY_ADDENDUM.md), and accepted [ADR-018](../adr/ADR-018-device-hmac-and-ed25519-lease-signing.md). The original proposal remains historical context; the resolution addendum is normative where they differ.

## 1. Purpose and Stage Boundary

Stage 3.3 connects the existing wallet/debt lease primitives to a controlled entertainment session lifecycle and an authenticated Windows agent API. It must not implement the Windows process-enforcement agent itself (Stage 3.4) or the dashboard UI (Stage 3.5).

Stage 3.3 is expected to deliver backend-owned session state, agent/device enrollment and authentication, lease issuance/report orchestration, durable pause/stop commands, and audited recovery. The Windows agent is a client of these contracts, not an alternate accounting authority.

## 2. Verified Baseline

The current repository already contains:
- Wallet lease reservation and settlement primitives in `wallet_service`.
- Extension lease issuance and settlement primitives in `debt_service`.
- FIFO wallet lot reservations, durable lease reports, and the `unsettled_missing` state.
- Extension authorization exposure and debt-lot accounting.
- Focus lifecycle and focus-side checks preventing start/resume while an entertainment session is active.
- ADR-010, which requires both directions of active focus/entertainment mutual exclusion to be checked in the same `BEGIN IMMEDIATE` transaction as the transition.

The current repository does not yet contain:
- Public entertainment-session lifecycle routes.
- Agent routes, device enrollment records, or device-auth dependencies.
- Durable owner-to-agent session transition commands.
- A reverse-direction entertainment start/resume conflict check.
- Complete startup/reconnect reconciliation for entertainment leases and commands.
- An owner-facing recovery operation for unresolved agent reports.

These are Stage 3.3 architecture and implementation concerns. Existing internal services remain the sole accounting implementation.

## 3. Architectural Principles

1. **SQLite/backend is authoritative.** Session state, policy, entitlement, lease validity, and accounting are decided by the backend.
2. **The agent enforces; it does not account.** It reports bounded observed usage. It cannot mint credit, extend a lease, approve an extension, or create debt directly.
3. **Reuse existing accounting services.** Wallet and extension settlement remain separate and are selected by persisted lease entitlement type.
4. **Fail closed on uncertainty.** An unresolved lease or transition prevents new lease issuance and prevents the backend from claiming a session is safely paused/completed.
5. **No fabricated usage.** Missing reports are not zero-second reports and never automatically become debt.
6. **Durable, idempotent orchestration.** Delivery may repeat. Commands and settlement outcomes must remain stable under retries.
7. **Atomic state changes.** Cross-session exclusion, lease issuance, transition creation, report settlement, and finalization use the established `BEGIN IMMEDIATE` discipline where their invariants require serialization.

## 4. Component Responsibilities

| Component | Responsibility | Must not do |
| --- | --- | --- |
| Entertainment lifecycle service | Start, pause, resume, stop, segment transitions, mutual exclusion | Directly duplicate wallet/debt accounting |
| Agent orchestration service | Device-bound state, lease requests, report routing, command delivery | Invent usage or entitlement |
| Device service | Enrollment redemption, credential verification, rotation/revocation | Expose reusable credentials to dashboard |
| Recovery service | Detect and reconcile unresolved leases/commands; audited owner resolution | Silently clear uncertainty |
| Wallet service | Wallet reservation and wallet lease settlement | Settle extension debt |
| Debt service | Extension lease settlement and debt accounting | Settle wallet lease |

The first four are proposed service boundaries; exact module names may change during implementation planning.

## 5. Session Lifecycle and Mutual Exclusion

The public lifecycle is expected to expose start, pause, resume, and stop operations. The precise response schemas and route naming remain subject to API review.

- Start and resume require the other session type not to be active.
- Both directions of the ADR-010 conflict check and the state transition must occur in one `BEGIN IMMEDIATE` transaction.
- Paused focus and paused entertainment sessions may coexist.
- At most one active entertainment session and one active focus session may exist.
- A session with an unresolved lease or transition cannot be treated as cleanly terminal or resumed.
- A stop is terminal; a later entertainment period starts a new session.

The reverse-direction check (entertainment start/resume against active focus) is missing from the current implementation and must be added before lifecycle routes can satisfy ADR-010.

## 6. Lease Issuance and Settlement

The agent requests a bounded next lease for the active session. The backend:
1. Authenticates the enrolled device and binds the request to its authorized session/device.
2. Checks the session is active and has no unresolved lease or transition.
3. Checks current policy and available entitlement.
4. Calls the existing wallet or extension lease issuance primitive.
5. Returns only the persisted lease contract and its bounded expiry.

For reports, the backend loads the persisted lease and dispatches by its stored entitlement type:
- `wallet` → `wallet_service.settle_lease_reservation_in_tx()`
- `extension` → `debt_service.settle_extension_lease_report_in_tx()`

Do not combine these settlement services or reimplement FIFO/debt logic in an API route. A report must not exceed the lease authorization. Duplicate identical reports replay the original result; a conflicting report for a settled lease returns a conflict. Server timestamps remain authoritative for issuance and expiry; agent timestamps are supporting evidence only.

## 7. Dashboard-Initiated Pause and Stop

**Owner-approved direction:** The future dashboard may initiate Pause and Stop. The Windows agent must acknowledge and execute the command, then submit the final usage report. A dashboard click is a request, not proof that enforcement has stopped.

Proposed protocol:
1. Owner request is authenticated and creates a durable command with a unique ID and monotonically increasing session sequence.
2. In the same transaction, the backend marks the session transition as pending and blocks new lease issuance/renewal.
3. The agent polls and receives the command. Delivery is at-least-once; redelivery returns the same command identity.
4. The agent acknowledges acceptance. Acknowledgement alone does not prove enforcement stopped.
5. The agent signals execution progress, stops enforcement, captures the final usage boundary, and submits the final report tied to the command and outstanding lease.
6. The backend settles the lease using the correct existing service.
7. Only after settlement succeeds does the backend atomically close the active segment and finalize the session as paused or completed.
8. The dashboard displays pending until the backend confirms finalization.

If the session is already paused and has no unresolved lease, Stop may be finalized immediately in a backend transaction because enforcement is already stopped. This is a proposed optimization, not a required API contract.

## 8. Command State and Failure Semantics

Proposed command states:
- `pending`: durable command created; awaiting agent delivery/acknowledgement.
- `acknowledged`: agent accepted the command.
- `executing`: agent reports that it is carrying out the enforcement transition.
- `completed`: final report accepted, lease settled, and session transition committed.
- `failed`: agent reported an execution failure.
- `timed_out`: a deadline elapsed without the expected progress.
- `recovery_required`: normal completion cannot be established and owner/reconciliation action is needed.

`failed`, `timed_out`, and `recovery_required` are not successful session transitions. They do not release the unresolved lease, permit a new lease, or silently mark the session paused/completed. Exact deadline durations and whether failure states are terminal command records or retryable attempts remain open decisions.

## 9. Persistence Proposal

A durable `session_commands` table is proposed with:
- UUID primary key, session/device foreign keys.
- Per-session sequence number and command type (`pause` / `stop`).
- Status and created/acknowledged/executing/completed/expiry timestamps.
- Optional failure code/reason.
- Unique `(session_id, sequence_number)`.

Constraints/invariants:
- At most one unresolved transition command per session.
- No command completion while its referenced lease remains unsettled.
- No session finalization while a lease is unresolved.
- Completed command history is retained.
- State/timestamp combinations are validated.
- A separate append-only command-attempt/event table is recommended to preserve redelivery, acknowledgement, execution, and failure history without overwriting evidence.

A command should bind to the device authorized for that session. Device replacement/revocation behavior for already-issued leases requires a narrowly scoped recovery rule (see §11).

## 10. API Surface (Provisional)

Candidate routes, subject to API naming/schema review:

| Operation | Candidate route | Auth |
| --- | --- | --- |
| Start session | `POST /api/v1/entertainment-sessions` | Owner/browser |
| Pause session | `POST /api/v1/entertainment-sessions/{id}/commands/pause` | Owner/browser |
| Stop session | `POST /api/v1/entertainment-sessions/{id}/commands/stop` | Owner/browser |
| Resume session | `POST /api/v1/entertainment-sessions/{id}/resume` | Owner/browser |
| Read session | `GET /api/v1/entertainment-sessions/{id}` | Owner/browser |
| Agent state/reconcile | `GET /api/v1/agent/state` | Device |
| Request next lease | `POST /api/v1/agent/leases/renew` | Device |
| Submit lease report | `POST /api/v1/agent/leases/{lease_id}/report` | Device |
| Poll commands | `GET /api/v1/agent/commands/next` | Device |
| Acknowledge command | `POST /api/v1/agent/commands/{id}/ack` | Device |
| Report command execution | `POST /api/v1/agent/commands/{id}/executing` | Device |
| Complete command/report | `POST /api/v1/agent/commands/{id}/complete` | Device |
| Redeem enrollment token | `POST /api/v1/agent/enrollments/redeem` | Enrollment token |

The exact contract must prevent a device from reporting for another device's lease or command. Owner-only recovery routes must be designed separately and must not be available to an agent credential.

## 11. Device Security and Recovery

ADR-013 established per-device credentials, one-time short-lived enrollment tokens generated through trusted local administrative bootstrap, credential protection on Windows, revocation/rotation, and the distinction between CSRF and agent authentication. Its earlier verifier-only device-credential storage statement is narrowly superseded by accepted ADR-018 because backend HMAC verification requires the device secret; enrollment-token verifiers remain one-way SHA-256.

Stage 3.3 must refine, not weaken, those boundaries:
- Device authentication is separate from browser CSRF protection.
- Request replay protection (timestamp/nonce) and operation idempotency keys solve different problems and should remain distinct.
- Credential rotation/revocation is owner-controlled.
- A revoked device cannot obtain new leases or issue new owner commands.
- A recovery path may accept a final report for a lease issued before revocation only if device identity, lease binding, report integrity, and replay checks still validate. Exact grace policy is open.
- Remote deployment requires authenticated encrypted transport under the approved private-network boundary.

Recovery cases:
- Command not retrieved: keep pending and redeliver.
- Acknowledgement response lost: redeliver same command ID.
- Agent stopped enforcement but report response was lost: retry the same report.
- Backend settled report but response was lost: replay returns the original settlement.
- Agent disappears after acknowledgement/execution: keep transition pending and move to recovery; do not finalize.
- Agent never reconnects: owner may perform an explicit audited waiver after reviewing the uncertainty.

Two owner recovery paths are proposed:
1. **Evidence-backed reconciliation:** agent reconnects and submits the original report; normal settlement runs.
2. **Administrative waiver:** owner explicitly accepts uncertain usage and resolves the lease through a dedicated audited operation. Preserve original lease/command/report history, record actor, reason, and timestamp, release wallet reservation or extension exposure through a purpose-built service operation, and do not fabricate usage or debt.

No timeout may synthesize a zero-second report. Missing usage never automatically becomes debt. Extension authorization release/revocation remains blocked until the associated unresolved lease is explicitly resolved.

## 12. Concurrency and Transaction Rules

The implementation plan must test and preserve:
- Pause/stop request racing with lease renewal: exactly one transaction wins; no lease is issued after transition-pending commits.
- Two conflicting pause/stop commands: only one unresolved transition exists; duplicate same-intent request returns the existing command; conflicting intent returns a conflict.
- Report settlement racing with timeout/recovery: settlement and resolution serialize; stale responses cannot overwrite newer state.
- Entertainment start/resume racing with focus start/resume: ADR-010 mutual exclusion remains atomic in both directions.
- Device revocation racing with lease issuance: no lease may be issued after revocation commits.
- Concurrent duplicate report/command delivery: idempotent stable outcome.
- Server restart: pending commands and unsettled leases persist and are reconciled before enforcement resumes.

Use `BEGIN IMMEDIATE` for the cross-row invariants and keep external agent communication outside long-running database transactions.

## 13. Proposed Stage 3.3 Work Breakdown

1. **Architecture approval:** close the open decisions in §14; accept/revise proposed ADRs.
2. **Schema and repository design:** session command, command attempt, device/enrollment, and recovery/audit records; constraints and migration plan.
3. **Security contract:** enrollment redemption, device authentication, replay protection, owner/device authorization matrix.
4. **Entertainment lifecycle:** service and routes with bidirectional ADR-010 atomic mutual exclusion.
5. **Agent lease API:** lease issuance, state reconciliation, entitlement-type settlement dispatch, idempotency.
6. **Command orchestration:** durable pause/stop command creation, delivery, acknowledgement, execution, report settlement, and finalization.
7. **Recovery:** startup/reconnect detection, evidence-backed reconciliation, owner waiver, and audit trail.
8. **Verification:** transaction/concurrency, auth/replay, crash/retry, migration, and full regression suites.

This is a planning proposal. It does not authorize any implementation task.

## 14. Open Decisions Requiring Owner Review

1. **Command expiry/retry policy:** choose acknowledgement and execution deadlines, retry/backoff, and whether timed-out commands remain the same command or create a new attempt.
2. **Agent request authentication:** choose a concrete nonce/timestamp or challenge-response protocol, clock-skew bounds, nonce retention, and canonical request signing format consistent with ADR-013.
3. **Lease integrity:** ADR-011/013 refer to a server-signed/bound lease contract; specify signing algorithm, key custody/rotation, key identifier, signature verification, and compromise recovery.
4. **Device revocation:** decide whether an already-issued lease may be reported by a revoked device during a limited reconciliation window, and define exact limits.
5. **Owner waiver semantics:** decide the exact wallet reservation and extension exposure resolution accounting, audit fields, and whether waiver requires a typed confirmation.
6. **Agent disappearance:** choose when to mark recovery required; never auto-finalize or invent a report.
7. **API contract:** approve route names, response codes, request schemas, and whether command completion/report are one atomic endpoint or separate endpoints.
8. **Session start/device binding:** decide whether one session binds to exactly one enforcement device in Stage 3.3, and whether multiple enrolled devices are deferred.
9. **Already-paused stop:** decide whether backend may complete a paused session without an agent round-trip when no lease/command remains unresolved.

## 15. Explicit Non-Goals

- Windows process monitoring/blocking implementation (Stage 3.4).
- Dashboard UI implementation (Stage 3.5).
- Browser extension/website blocking.
- Android app.
- Automatic zero-reporting, inferred usage, or automatic debt on missing reports.
- Kernel drivers or elevated tamper-resistant enforcement.
- Replacing SQLite or the existing wallet/debt ledger services.

## 16. Acceptance Criteria for Architecture Approval

- Every proposed state transition and failure path has an unambiguous owner.
- Device/browser/owner authorization matrix is complete.
- Lease/report/command identity and idempotency rules are explicit.
- Transaction boundaries preserve ADR-010 and wallet/debt invariants.
- Recovery never fabricates usage or debt and is fully auditable.
- ADR-011/013 signing and key-management references are made implementable.
- Open decisions in §14 are resolved or explicitly deferred with safe defaults.
- Stage 3.3 remains documentation-only until the owner separately authorizes implementation.


## Stage 3.3 Architecture Resolution & Contract Freeze (PR #20 Baseline; PR A Freeze)

The binding owner decisions (**D1–D7**) and technical contracts are consolidated in [Stage 3.3 Architecture Resolution Addendum](../planning/MILESTONE_3_STAGE_3_3_ARCHITECTURE_RESOLUTION.md). It supersedes provisional/open portions of the original proposal, including the provisional API/state/security/persistence sections. Supporting contracts: [API addendum](../api/STAGE_3_3_API_ADDENDUM.md), [Migration 0007 schema addendum](../database/STAGE_3_3_DATABASE_ADDENDUM.md), and [security addendum](../architecture/STAGE_3_3_SECURITY_ADDENDUM.md). [ADR-014](../adr/ADR-014-dashboard-controlled-session-transitions.md)–[ADR-018](../adr/ADR-018-device-hmac-and-ed25519-lease-signing.md) are accepted as frozen Stage 3.3 implementation contracts (not yet implemented). PR A freezes documentation contracts only and does not authorize PR B or any subsequent implementation stage.
