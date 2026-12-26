# Milestone 3 Stage 3.4 — Windows Enforcement Agent Architecture

- **Feature:** FEAT-103
- **Stage:** Milestone 3 — Stage 3.4
- **Date:** 2026-12-26
- **Status:** Accepted architecture baseline; implementation authorized 2026-12-26 (current slice is defined in CURRENT_HANDOFF.md)
- **Baseline:** `main` after Stage 3.3 PR #28 merge, commit `948e5dd691fa11202454e819cbc4930105c6e87e4fcaac02557a9554991d9151`
- **Governance:** Documentation-only architecture record. This document does not authorize implementation.
- **Normative predecessors:** ADR-010 through ADR-019, [Stage 3.3 Architecture Resolution](MILESTONE_3_STAGE_3_3_ARCHITECTURE_RESOLUTION.md), [Stage 3.3 API Addendum](../api/STAGE_3_3_API_ADDENDUM.md), and [Stage 3.3 Security Addendum](../architecture/STAGE_3_3_SECURITY_ADDENDUM.md).

> **Repository baseline:** Stage 3.3 PRs #21–#28 are merged. PR #28's merge commit is `948e5dd691fa11202454e819cbc4930105c6e87e4fcaac02557a9554991d9151`. It completed T8 integration/release-gate work with four end-to-end tests and a reported 502 passing local backend tests. No GitHub Actions CI is configured. Stage 3.4 must branch from the actual current `main` and verify its HEAD before implementation.

---

## 1. Purpose and outcome

Stage 3.4 delivers the Windows user-session enforcement agent that consumes the already implemented Stage 3.3 enrollment, device, target, session, lease, command, and recovery contracts.

The agent must:
- Start automatically for the signed-in Windows user and operate independently of the foreground Tymora interface.
- Discover and monitor only explicitly selected, supported Windows desktop applications.
- Enforce only backend-issued, bounded, signed leases.
- Account for simultaneous configured apps as one shared entertainment clock.
- Persist local state and unacknowledged reports safely across crashes and restarts.
- Fail closed when authorization is absent, expired, invalid, revoked, or cannot be reconciled.
- Expose a narrow local Named Pipe interface for a future foreground UI without exposing device credentials.
- Provide the device status and health information needed by the later dashboard.

The foreground dashboard itself remains Stage 3.5. Stage 3.4 defines and implements the agent-side IPC and required backend support; it does not build the Stage 3.5 React dashboard.

## 2. Governing invariants

The following are non-negotiable:
1. The backend is authoritative for sessions, wallet credits, lot expiry, extension authorization, debt, device revocation, target versions, and lease issuance.
2. The agent cannot mint credit, extend a lease, authorize debt, change backend policy, or infer missing usage.
3. A lease is valid only for its exact device, session, sequence, target snapshot, entitlement, and signed time window.
4. No offline extension. Offline operation may consume only the remaining portion of an already valid lease; after expiry, configured entertainment apps are blocked.
5. On agent startup/restart, reconcile with the backend before permitting configured entertainment use. If the backend is unavailable, do not treat cached state as permission to start or resume a session.
6. Every accepted report is bounded by the exact lease's authorized seconds and accepted once. Persist the report before attempting network delivery; retry the identical report idempotently until acknowledged.
7. Missing, uncertain, or lost usage is not converted to wallet spend or debt. It remains an unresolved recovery condition under ADR-017.
8. A user-space agent is best-effort enforcement, not tamper-proof. Do not hide it, make it unkillable, install a kernel driver, or silently elevate privileges.
9. Preserve ADR-010 mutual exclusion between active focus and entertainment sessions.
10. Preserve all Stage 3.3 D1–D7 contracts, HMAC request authentication, Ed25519/JCS lease verification, key revocation, command semantics, and audited recovery.

## 3. Stage boundaries and deferred capabilities

### Included
- Windows desktop-app discovery, target selection support, process identity validation, monitoring, and best-effort cutoff.
- Background agent lifecycle, local persistence, recovery, secure IPC, installer/update/uninstall behavior.
- Required Stage 3.4 backend extensions for device cap, friendly-name changes, health/status reporting, and synchronized enforcement preferences/temporary exclusions.
- A testable agent/backend integration and release gate.

### Explicitly excluded
- Stage 3.5 React dashboard implementation. Stage 3.4 supplies its backend and Named Pipe contracts only.
- Website/domain blocking, browser extensions, browser process classification, Android enforcement, kernel drivers, and administrator-level tamper resistance.
- Remote Lovshik Hub deployment/TLS rollout. The agent must not expose the existing loopback backend publicly. Multi-PC use against one shared remote authority requires the separately planned secure Hub deployment.
- Simultaneous entertainment sessions across multiple devices. See §4.1.
- Any change that weakens Stage 3.3 lease, accounting, authentication, or recovery contracts.

### 3.1 Frozen Stage 3.3 integration boundary

Stage 3.3 supports one non-terminal entertainment session and binds that session to one enrolled device. D1 explicitly defers device switching within a session. This remains the Stage 3.4 integration contract.

Although multi-device enrollment and management are supported, Stage 3.4 must not implement simultaneous active entertainment sessions on multiple devices or sum/union their intervals. That requires a separately reviewed backend architecture change covering session cardinality, cross-device lease reservation, global accounting serialization, and recovery. The current implementation must reject or safely prevent a second active/non-terminal session as the backend contract dictates.

## 4. Agent runtime and lifecycle

### 4.1 Execution model

- Run as a per-user Windows background process, not a Windows Service.
- Install in current-user scope where possible; no machine-wide service and no unnecessary administrator elevation.
- Register automatic launch at the signed-in user's logon.
- Run quietly without a persistent window or floating overlay. It remains alive while the user session is active, even when no entertainment session exists; idle monitoring should be low-cost.
- The foreground UI is optional and separate. Closing or crashing the UI must not stop, pause, reset, or weaken enforcement.
- Use a single-instance lock so duplicate launches cannot run two monitors or submit overlapping reports.

### 4.2 Crash supervision and deliberate termination

Use a visible, current-user Windows startup/supervision mechanism (Task Scheduler or an equivalent supported mechanism) configured to restart after unexpected process failure with bounded backoff. Repeated crash loops move health to `needs_attention` and produce a notification/log entry.

Do not claim that a user-space process can resist a sufficiently privileged user. Do not use stealth, process-name obfuscation, hidden watchdogs, or self-protection tricks. An explicit owner-authorized shutdown/uninstall must be possible. Any supported agent shutdown path must first stop/resolve the active session using the existing backend command/report protocol; if offline, warn that pending local reports may remain unresolved and do not pretend the backend session has stopped.

### 4.3 Startup and recovery sequence

1. Acquire the single-instance lock.
2. Load and validate local configuration/database; verify DPAPI credential availability.
3. Run local schema/integrity checks and recover the durable outbox/journal.
4. Enumerate currently running processes and resolve configured app identities.
5. Authenticate to the backend using the Stage 3.3 HMAC contract.
6. Fetch authoritative agent state, current target snapshot, session/lease/command state, and root-signed key-revocation list.
7. Verify Ed25519 certificates, lease signature/JCS, device/session/target bindings, time bounds, and revocation-list freshness.
8. Reconcile every pending report and command using exact idempotent payloads.
9. Only after successful reconciliation may the agent continue a valid already-authorized session or request a new lease through the existing API.
10. If any critical state cannot be verified, enter `recovering` or `needs_attention`, block configured apps, and do not create usage/debt estimates.

A missing/corrupt local database may be recreated and reconstructed from backend-authoritative state when sufficient information exists. If local-only unacknowledged reports were lost and the backend cannot establish usage, retain the unresolved recovery condition and use ADR-017's owner-audited recovery. Never label an incomplete reconstruction as fully recovered.

## 5. Application discovery and process monitoring

### 5.1 Selection flow

- Primary flow: installed-application picker populated from supported Windows installed-app sources (Start Menu shortcuts and registered installed desktop applications).
- Advanced fallback: manually select an executable path.
- Show unsupported/ambiguous applications as unavailable rather than silently accepting them.
- Browser/domain blocking is not part of this stage.

### 5.2 Application identity

Do not identify an app by display name alone. Persist and validate:
- Canonical executable path and filename.
- Publisher/signature identity when available.
- Stable installation/package identity when Windows exposes one.
- File identity/version metadata needed to detect replacement or path substitution.
- The configured target ID and backend target-snapshot version/hash.

A changed path, unexpected signer, replaced executable, or unverifiable identity requires revalidation/reselection. Never silently fall back to filename-only matching.

### 5.3 Process grouping

- A selected application is active when at least one verified process belonging to its configured identity is running in the user's interactive session.
- Verified helper/child processes may be included only when the parent/child relationship and application identity can be established (for example, matching trusted publisher and installation identity).
- Do not classify unrelated external applications merely because they were launched by a selected app.
- Unknown or unverifiable processes do not inherit the selected app's classification.
- Multiple processes belonging to one selected app count once. Multiple selected apps running simultaneously still consume one shared entertainment clock.

### 5.4 Detection strategy

Use Windows process start/exit notifications where reliably available, with an initial full process scan at startup/recovery and a low-frequency periodic reconciliation scan as a safety net. Select the concrete Windows event mechanism after a prototype demonstrates compatibility with standard-user permissions, supported Windows versions, and acceptable idle CPU/RAM use. Avoid high-frequency polling.

Use process creation/exit timestamps and a monotonic clock for elapsed active time. A 60-second process-transition grace is used only to detect rapid app restarts and avoid prematurely closing/reconciling the app-active state. It is not an extra allowance: periods with no verified target process are not automatically charged.

### 5.5 Privacy

Collect only configured executable/process identities, process running state, and the minimum timestamps/health data needed for enforcement and accounting. Never collect or transmit window titles, page contents, URLs/domains, screenshots, keystrokes, messages, documents, clipboard contents, or general browsing activity.

## 6. Entertainment accounting and enforcement

### 6.1 Shared clock

If one or more configured entertainment apps are verified active, the session's single entertainment clock runs once. Two or more selected apps do not multiply consumption. Productive applications running at the same time do not cancel entertainment usage. When no selected entertainment app is active, no entertainment usage is added.

The agent reports bounded active seconds for the lease. It does not send per-process usage totals as a substitute for the backend's authoritative session/lease accounting.

### 6.2 Graceful exhaustion flow

The exhaustion UX is:
1. At the authorized lease/allowance cutoff, show a save-work warning for 30 seconds.
2. Then request graceful application closure (normal close request) and allow another 30 seconds for the app to close or present a save prompt.
3. Do not force-kill by default. If a save prompt is visible or the application is awaiting user confirmation, leave it open and notify the user. Force termination remains an explicit per-app opt-in under ADR-013, but must never override an active save prompt.
4. After the close window, keep relaunch prevention active and show an enforcement warning if the process remains open. The agent may retry graceful close and report `needs_attention`; it must not claim that user-space enforcement can guarantee closure.

The 30+30-second window is a shutdown UX grace, not a lease extension or extra credit. It does not permit additional wallet spend or debt. If an app remains open because the user must save work or the close request fails, do not fabricate active seconds beyond the valid lease and do not create debt. Debt requires an explicit ADR-012 extension authorization and accepted usage on a valid extension lease. A standing preference, timeout, lack of response, or application refusing to close is not consent.

### 6.3 Enforcement modes and extension consent

Expose the three requested exhaustion preferences as UX behavior only:
- **Close and lock (default):** graceful close flow, then block relaunch until backend-authorized time is available.
- **Close without persistent lock:** close after the grace and block while the current session has no valid authorization; the block is released only when the backend authorizes a new session/lease. “No persistent lock” never means free use at zero balance.
- **Keep open during the grace:** allow the save/extension prompt window before requesting close. Continued use beyond the lease is never automatically authorized.

Modes 2 and 3 cannot bypass ADR-012. The preconfigured overdraft duration is only a suggested amount/default for the explicit extension quote flow; it does not create a standing debt authorization. The user must see and explicitly confirm the exact extension through the existing quote/confirm flow. Only actual use reported against a valid extension lease creates debt. No valid extension lease means no debt and no new authorization.

### 6.4 Force termination

Force termination remains off by default and is an explicit per-app setting. It may be used only where the user opted in and no save prompt/unsaved-work confirmation is active. Do not force-kill an app displaying a save dialog. The UI must explain the risk of data loss before enabling this option.

### 6.5 Offline behavior

A network outage does not pause lease expiry. Continue only the remaining time on the current valid lease; do not renew or extend offline. At lease expiry, block configured apps. A restart while offline cannot use cached state to begin/resume entertainment; startup reconciliation is mandatory.

### 6.6 Sleep, hibernation, and clock safety

Persist the last verified state before sleep when Windows provides a reliable notification. Do not charge sleep/hibernation time. On resume, detect wake, reconcile local process state and backend state, and resume only with valid authorization. Use monotonic time for active elapsed intervals; UTC is used for signed lease validity and backend timestamps. On clock discontinuity or uncertain process timing, fail closed and do not invent usage or debt.

## 7. Local persistence and credential custody

### 7.1 Paths and storage

Use a private per-user data directory:
- Database: `%LOCALAPPDATA%\\Tymora\\agent\\agent.db`
- SQLite WAL/SHM files adjacent to the database.
- DPAPI-protected device credential in a separate protected file/store.
- Logs and crash diagnostics in a separate bounded directory.

Apply restrictive current-user ACLs. The local database stores device/app configuration cache, active session/lease/command projection, last verified process state, exclusion timers, activity journal, recovery journal, and durable report outbox. Backend remains authoritative for financial and account state.

### 7.2 Durable report outbox

Write accepted usage reports and their exact idempotency identity to the local DB transactionally before network send. Retry the same body and key after timeouts/restarts. Mark acknowledged only after the backend confirms the exact report. Never silently discard pending reports. Do not create a second report for a lease.

### 7.3 Credentials and logs

Use Windows DPAPI under the current user's security context. Never place credentials in plaintext config, logs, command-line arguments, crash reports, IPC responses, UI state, or environment variables. The UI never receives the HMAC secret. Backend storage/authentication remains exactly as frozen by ADR-018.

### 7.4 Local database recovery

If the local database is missing or corrupt, create a fresh validated database and reconcile with the backend. This is acceptable without a manual audit only when backend-authoritative data is sufficient to reconstruct the required state. If an unacknowledged local report was lost and no authoritative report exists, use the existing unresolved lease/owner waiver path. Never infer zero usage or debt.

## 8. Configuration, temporary exclusions, and settings ownership

### 8.1 Ownership

- **Device-scoped:** selected apps, executable identities, per-app force-termination opt-in, per-app temporary exclusions, device-local process state, local health, and local activity journal. Device target configuration is stored/synchronized per device through the backend's existing target contract and cached locally; one device's app selection must not overwrite another's.
- **Account/global preferences:** exhaustion UX mode, save/close grace values, notification preferences, and default suggested extension duration. Synchronize through the backend. These preferences cannot change server policy caps, issue leases, or authorize debt.
- **Backend-only authority:** wallet, lot expiry, sessions, lease validity, extension authorization, debt, device revocation, and target snapshot versions.

### 8.2 Temporary app exclusion

- A user may temporarily exclude an individual configured app for exactly 30 minutes.
- Multiple apps may be excluded simultaneously; each has an independent server-timestamped expiry.
- The UI displays each exclusion's remaining time. Re-enabling early restores monitoring immediately.
- The timer survives interface/agent restarts and cannot be reset by restarting either process.
- Exclusion changes are owner-authorized, device-scoped, auditable configuration changes. They never erase prior usage or debt.
- Do not mutate the target set inside an already-issued signed lease. Apply a changed target snapshot only at a safe lease/session boundary after the current usage has been reconciled. If the current session cannot safely adopt the new snapshot, queue the change until the session is paused/stopped and reconciled; show the user that it is pending. Start the 30-minute countdown when the exclusion becomes effective, not while it is waiting.
- An excluded app is not counted as an active configured entertainment target during the exclusion. The UI must make this explicit; this feature is a deliberate temporary change to the monitored target set, not an accounting correction.

### 8.3 Installed-app list and identity changes

App add/remove and identity changes use the existing per-device target management contract, with immutable target snapshots/hashes. The agent must never locally rewrite a signed snapshot or silently apply a new target list without backend acknowledgement.

## 9. Device management and health

### 9.1 Device cap and names

- Maximum **5 active enrolled Windows devices per account** initially.
- The limit is server-configurable; changing it must not require an agent update.
- Revoked historical device rows do not count toward the active-device cap.
- Enrollment checks the cap atomically before redeeming/consuming the one-time token. If the cap is reached, return a clear limit error and leave the token unconsumed so the owner can revoke an existing device and retry.
- Users may rename a device using a friendly display name (1–120 trimmed characters, consistent with existing `display_name` bounds). The immutable backend `device_id` remains the identity for authentication, authorization, revocation, and reports.
- Never automatically revoke another device to make room.

### 9.2 Device status and health

The device list displays friendly name, active/revoked status, online/offline state, health, last successful synchronization, pending report count, and last known active configured app names where available. Do not display agent version/update availability.

Health states:
- `healthy`: recent authenticated heartbeat and no unresolved local enforcement/reconciliation error.
- `recovering`: agent has restarted and is reconciling.
- `needs_attention`: unresolved report, failed identity validation, enforcement failure, or other actionable problem.
- `offline`: no fresh authenticated heartbeat within the offline threshold.

Use a signed HMAC-authenticated heartbeat/status report approximately every 60 seconds while the agent is running. Derive online status from heartbeat freshness (initial offline threshold: 120 seconds). If a device is offline, display its last known state and timestamp with a clear **stale** indicator. Never represent stale data as current.

Heartbeat/status data is privacy-minimal: health state, last sync timestamp, pending report count, and configured target IDs currently active (the UI may resolve these to configured app display names). No window titles, URLs, document/message content, or arbitrary process inventory.

### 9.3 Required backend support

Stage 3.4 backend work must extend the existing Stage 3.3 API safely:
- Enforce the configurable active-device cap atomically during enrollment-token redemption.
- Add owner-authorized friendly-name update with validation and audit.
- Add a device-authenticated, HMAC/replay-protected heartbeat/status operation and persist the latest health snapshot/last-seen time.
- Expose last known health/status, pending report count, and last sync metadata in owner device reads without exposing credentials.
- Add backend-synchronized enforcement preferences with schema/version validation.
- Add auditable, expiring per-device temporary target exclusions, included in the effective target snapshot/hash.
- Preserve browser-only owner authorization/CSRF for owner operations and device HMAC authentication for agent operations. Never reuse `X-Tymora-Request` as agent authentication.
- All mutations remain transactional and idempotent where appropriate. New database changes require reviewed Alembic migrations and migration lifecycle tests.

Exact route/schema names are to be finalized in the implementation task breakdown without weakening the above contracts.

## 10. Foreground interface boundary (Stage 3.5 consumer)

Stage 3.4 implements a local Named Pipe server; the foreground interface is a separate optional client and may be closed at any time.

Named Pipe requirements:
- Restrict access with an explicit ACL to the intended interactive user/logon identity.
- Verify the connecting client process token/SID; validate protocol version, message schema, request IDs, payload sizes, and allowed operations.
- Use bounded messages, timeouts, and rate limits.
- The agent independently authorizes every sensitive operation. IPC is not a path to mint leases, approve extensions, change backend wallet/debt, bypass a lock, revoke devices, or read credentials.
- The interface may request read-only status, list configured apps, request a backend-authorized settings/target refresh, and submit owner-intent actions that are independently validated by the backend/agent.
- The interface never receives the HMAC secret or private signing material.
- Closing the interface does not affect agent lifetime or enforcement.

The Stage 3.5 UI may manage configured apps and normal preferences, show active app names/status, allowance/debt, device health and stale timestamps, recent activity, temporary exclusion countdowns, and device rename/revocation. Enforcement decisions remain in the agent/backend.

## 11. Notifications and activity history

### 11.1 Notifications

Use native Windows notifications with Tymora branding where the Windows toast surface supports it (app identity/icon, concise text, supported actions). Do not promise arbitrary custom typography/colors that native toasts cannot guarantee. No floating overlays or persistent windows.

Notification categories:
- Low balance and exhaustion.
- Save-work and graceful-close warnings.
- Extension/debt status (only after backend authorization).
- Agent crash/recovery and needs-attention state.
- Connectivity and device synchronization problems.
- Temporary exclusion started/expired/restored.

Respect Windows notification settings, avoid duplicates, and never include private app content. Actions may open the foreground interface/status view; they cannot directly bypass enforcement.

### 11.2 Activity history

- Maintain a privacy-friendly local activity timeline for the most recent 30 days.
- Record timestamps and bounded event types: monitoring started/stopped, app target added/removed, temporary exclusion started/expired/restored, allowance exhausted, graceful-close warning, agent recovery, connectivity change, report acknowledged, and enforcement needs-attention.
- Backend accounting/device audit events remain authoritative for wallet, debt, lease, enrollment, and revocation history.
- Clearing the local activity display must not delete backend financial, lease, debt, enrollment, or revocation records.
- Never log window titles, URLs, screenshots, keystrokes, messages, documents, or general process inventory.

## 12. Installation, update, and uninstall

### 12.1 Install and enrollment

- Use a signed current-user Windows installer where possible; avoid machine-wide service registration and unnecessary elevation.
- Install binaries in a protected per-user application directory; create the private data directory and startup task.
- Enroll through the existing one-time token flow. Redeem the token once, receive the HMAC secret once, immediately protect it with DPAPI, and never pass it through the UI.
- Discover supported installed apps and guide the user through explicit target selection.
- Do not promise that signing eliminates all SmartScreen/UAC warnings; signing improves publisher verification and reputation but cannot guarantee zero warnings.

### 12.2 Updates

- Security-critical updates may install automatically after signature/integrity verification and a safe transition.
- Normal feature updates and ordinary bug fixes download in the background but require user approval.
- Ordinary updates wait until the active entertainment session ends.
- For a critical update during an active session, stop new lease renewals, finish/expire the current bounded lease safely, reconcile reports/commands, then install. Do not silently extend the lease or discard reports.
- Preserve local DB, DPAPI credential, outbox, and recovery journal. Verify package signatures, use a safe rollback strategy, restart the agent, and reconcile before allowing entertainment.
- No update mechanism may bypass Windows trust checks or hide prompts.

### 12.3 Uninstall and reinstall

- Uninstall is owner-authorized and never traps the user. Warn if offline or reports are pending.
- If online, request normal Stop/final report and revoke the device through the backend's owner-authorized decommission flow.
- Remove startup registration, stop the agent, remove binaries and local credentials, and delete local data according to the user's explicit data-retention choice.
- If offline, warn that pending reports may be lost and backend revocation remains incomplete; provide an owner device-management path to revoke later. Do not claim the device is revoked until the backend confirms.
- Reinstall is a fresh enrollment with a new device ID and credential. Never reactivate a revoked identity. Restore account-level preferences from the backend and rediscover local app targets; reconcile before entertainment.

## 13. Temporary exclusion, session and settings state machine

The implementation must explicitly model:
- Per-target exclusion: `active` → `pending_effective` (if current lease/session must reconcile) → `active_excluded` until server UTC expiry → `expired`/monitored.
- Agent lifecycle: `starting` → `recovering` → `idle` or `active`; any unverifiable critical state → `needs_attention`; network loss → `offline_lease_remaining` then `blocked`.
- Entertainment enforcement: `authorized` → `save_warning` (30s) → `graceful_close_requested` (30s) → `blocked` or `needs_attention`. A valid explicit extension lease may transition back to `authorized`; no local preference may do so.
- Device health: `healthy`, `recovering`, `needs_attention`, `offline`, with stale state/time retained.

Persist all transitions that affect usage, authorization, temporary exclusion expiry, or recovery.

## 14. Required test and release gates

### Unit and component tests
- App discovery, path normalization, publisher/signature changes, process replacement, PID reuse, process-tree validation, unknown process exclusion, and duplicate-process grouping.
- Event-driven process start/exit plus periodic reconciliation; no high-frequency polling; bounded idle CPU/RAM.
- Multiple configured apps active concurrently count once; productive apps do not cancel entertainment; 60-second transition grace does not fabricate charge.
- Monotonic clock, sleep/hibernate, wall-clock jumps, process start/exit boundary, and lease expiry tests.
- Graceful close warning 30s + close wait 30s; save prompt never force-killed; force termination only with per-app opt-in and no save prompt; no usage/debt beyond valid lease.
- Offline lease expiry, agent crash, restart, duplicate launch, startup reconciliation, corrupt/missing DB, and lost outbox report.
- HMAC canonical request vectors, nonce replay, ±60s skew, DPAPI protection, Ed25519/JCS verification, signing certificate/KRL expiry and rollback.
- Named Pipe ACL, caller identity, malformed/oversized payload, unauthorized operation, UI disconnect, and credential non-disclosure.
- 30-minute exclusion exact expiry, multiple independent exclusions, restart persistence, early re-enable, pending-effective state, and cross-device isolation.
- Enrollment cap concurrency, revoked-device count behavior, device rename validation, heartbeat freshness, stale display, and pending report status.
- Installer/update rollback/uninstall/reinstall, offline uninstall warning, and new device identity on reinstall.

### Backend integration tests
- Exact Stage 3.3 route compatibility and D1–D7 regression.
- No new lease after unresolved command/recovery or revoked device.
- Sequential lease reports and atomic wallet/debt settlement unchanged.
- No automatic debt from late stop, grace, missing report, enforcement failure, or agent outage.
- Extension debt only from actual accepted seconds under valid extension leases.
- Device cap checked before token redemption and inside the write transaction.
- Target exclusions included in immutable signed target snapshots and applied only at safe boundaries.
- Heartbeat never exposes secrets and stale status never masquerades as online.
- Alembic upgrade/downgrade/re-upgrade, SQLite WAL/FK pragmas, full existing backend regression, and local Windows agent integration suite.

### Release gate
No release until:
- Independent architecture/security review is complete.
- All required tests pass on supported Windows versions and Python/runtime versions.
- Backend full suite and migration lifecycle pass.
- Installer signature/package verification and update rollback are tested.
- Crash, restart, sleep/wake, offline expiry, report recovery, and save-prompt scenarios are demonstrated.
- Privacy audit confirms only allowed process metadata is collected.
- Documentation, release notes, known limitations, and recovery instructions are complete.
- User-space enforcement limitations are disclosed.

## 15. Open implementation constraints (not permission to expand scope)

1. **Cross-device simultaneous sessions:** deferred. Current backend D1/single-session model is authoritative until a separate backend redesign is reviewed.
2. **Remote multi-PC authority:** deferred until secure Lovshik Hub deployment/TLS is separately implemented and approved.
3. **Debt modes:** automatic debt from a timeout or app refusal is prohibited. Exact-duration explicit extension confirmation remains mandatory.
4. **Target changes during a lease:** current signed target snapshot remains authoritative until a safe boundary. Changes are queued or applied only after exact usage reconciliation.
5. **Windows process event mechanism:** select after a standard-user prototype and resource benchmark; architecture requires event-driven detection plus periodic reconciliation, not a specific unvalidated library.
6. **Native toast styling:** use only capabilities supported by Windows notifications; do not invent unsupported custom rendering.

---

## 16. Owner-approved product decisions and adopted engineering defaults

The following were explicitly approved during Stage 3.4 architecture planning:
- Background per-user agent, not a Windows Service; automatic logon start; UI-independent lifetime; crash recovery.
- Installed-app picker as primary target selection; app identity beyond display name; verified process grouping; initial scan plus event-driven monitoring and periodic reconciliation.
- Shared entertainment clock across configured apps; 60-second process-transition grace.
- Three exhaustion UX preferences; 30-second save warning plus 30-second graceful-close wait; no force-kill for a save prompt; explicit extension/debt authorization remains governed by ADR-012.
- Local SQLite/WAL persistence, DPAPI credential custody, durable report outbox, backend reconciliation on restart, safe reconstruction only from authoritative backend data.
- Device-scoped app targets; backend-synchronized general preferences; Named Pipe IPC.
- Signed installer/current-user install, hybrid update policy, owner-controlled uninstall, fresh identity on reinstall.
- Tymora-branded native notifications; 30-day local privacy-friendly activity history.
- Device dashboard: active app names only; editable app/settings controls; 30-minute independent temporary exclusions for multiple apps; up to five active enrolled devices; friendly renaming; health/stale status; owner-authorized revocation; no agent version display.
- Temporary exclusions must not rewrite an active signed lease or reset usage; timer starts when the exclusion becomes effective.

Engineering defaults adopted under the owner's delegated architecture authority:
- 60-second heartbeat cadence and 120-second offline threshold.
- Five active devices (revoked historical devices excluded) and server-configurable cap.
- Default exhaustion mode is Close and Lock.
- Default low-balance notification threshold is five minutes, shown once per session unless the user changes notification preferences.
- Local detailed activity history retention is 30 days.
- Ordinary feature/bug-fix updates require approval; only security-critical updates may auto-install.
- Temporary exclusions use backend UTC expiry and immutable target snapshot/versioning.
- No new background service, floating overlay, or agent-version display.

These decisions freeze the Stage 3.4 architecture boundary. Following PR #34's merge, the owner has authorized proceeding with Windows runtime implementation in batches of two slices, beginning with the source-tree/ADR preflight and first-pair scope recorded in the current engineering handoff. Stage 3.5 remains separately gated.
