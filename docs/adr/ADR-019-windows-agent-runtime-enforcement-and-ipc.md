# ADR-019: Windows Agent Runtime, Enforcement UX, Device Status, and Local IPC

- **Decision ID:** ADR-019
- **Title:** Windows Agent Runtime, Enforcement UX, Device Status, and Local IPC
- **Date:** 2026-12-26
- **Status:** accepted (Stage 3.4 architecture baseline; implementation authorized 2026-12-26; execution is tracked by the current engineering handoff)
- **Related:** ADR-010 through ADR-018; [Stage 3.4 Architecture](../planning/MILESTONE_3_STAGE_3_4_ARCHITECTURE.md)

## Context and Problem

Stage 3.3 establishes the backend contracts for enrolled devices, target snapshots, signed bounded leases, durable session commands, usage reports, and audited recovery. Stage 3.4 must define how a Windows user-session process consumes those contracts, observes selected desktop applications, enforces cutoff, survives ordinary failures, and exposes safe status/control to a future foreground UI.

The agent must remain independent of the foreground UI without becoming a privileged Windows service or pretending to be tamper-proof. The design must also support privacy-friendly device management, settings synchronization, and recoverable local state.

## Options Considered

1. **Dashboard-only process monitoring:** Rejected because closing the UI would stop enforcement.
2. **Windows Service / kernel driver:** Rejected for the first Windows release because it requires broader privilege, complicates installation/recovery, and exceeds the best-effort user-space threat model.
3. **Per-user background process with visible startup supervision, local persistence, and Named Pipe IPC:** Selected.
4. **Local HTTP agent API:** Rejected for the desktop IPC boundary; a restrictive Windows Named Pipe provides a narrower local interface and avoids adding a local network listener.

## Decision Taken

### Runtime and lifecycle

1. The agent runs as a per-user Windows background process, not a Windows Service, starts at user logon, and remains independent of the optional foreground interface.
2. A visible current-user startup/supervision mechanism restarts unexpected crashes with bounded backoff. The agent is not hidden or made unkillable; sufficiently privileged users can stop or bypass it.
3. Startup/restart requires local integrity checks, process discovery, credential availability, and backend reconciliation before configured entertainment is permitted.
4. The agent uses a single-instance guard and a private per-user data directory with SQLite WAL, a durable usage-report outbox, and a recovery journal.
5. The device credential is protected with Windows DPAPI. The foreground interface never receives it.

### Process identity and monitoring

1. The primary app-selection flow is an installed-application picker; an advanced executable-path picker is a fallback.
2. A target identity includes canonical executable path and filename plus publisher/signature and stable installation identity where available. Display name alone or filename-only matching is insufficient.
3. Process grouping includes only verified processes belonging to a configured app. Unrelated child/helper processes do not inherit classification.
4. Use Windows process start/exit notifications, an initial startup/recovery scan, and low-frequency periodic reconciliation. The concrete event mechanism must be validated for standard-user operation and resource use.
5. If one or more configured entertainment apps are active, count one shared entertainment clock. Concurrent configured apps never multiply usage; productive apps do not cancel entertainment usage.
6. A 60-second process-transition grace is for detecting app restarts only. It does not create extra allowance or charge periods without a verified active target process.

### Exhaustion, grace, and debt

1. At exhaustion, show a 30-second save-work warning, then request graceful close and allow another 30 seconds for closure/save interaction.
2. Force termination is off by default and opt-in per app under ADR-013. Never force-kill an app while a save prompt is active.
3. The grace window is not an entitlement or lease extension. If the app remains open, the agent may continue best-effort close/relaunch prevention and mark enforcement as needing attention.
4. A timeout, no response, late close, agent delay, or enforcement failure never creates debt. Debt requires the exact explicit extension confirmation and accepted actual usage on a valid backend-issued extension lease under ADR-012.
5. The three user-facing exhaustion modes (Close and Lock, Close without persistent lock, Keep Open During Grace) are UX preferences only; none can bypass backend authorization or ADR-012.

### Local IPC and UI boundary

1. The agent exposes a local Windows Named Pipe, not an HTTP server.
2. The pipe uses restrictive ACLs, verifies the connecting user's security identity, validates versioned bounded messages, and rate-limits requests.
3. The UI may read status/app state and submit authorized settings/target/session intent. The agent and backend independently authorize sensitive operations.
4. The UI cannot read credentials, mint leases, authorize extensions/debt, bypass locks, or impersonate the agent.
5. Stage 3.4 implements the IPC contract and backend support only; the React dashboard remains Stage 3.5.

### Device management and settings

1. The initial server-configurable cap is five active enrolled Windows devices per account. Revoked historical devices do not count. Enrollment checks the cap atomically before consuming the one-time token; the system never auto-revokes another device.
2. Users may edit a friendly display name; the immutable device ID remains the security and accounting identity.
3. Device health is reported through an HMAC-authenticated heartbeat approximately every 60 seconds. A device is considered offline after 120 seconds without a fresh heartbeat; the UI displays last-known state and timestamp as stale.
4. Device-scoped app targets and temporary exclusions are isolated per device. General enforcement preferences synchronize through the backend. Wallet, debt, sessions, leases, and revocation remain backend-authoritative.
5. A temporary app exclusion lasts 30 minutes, with an independent expiry per app; multiple apps may be excluded simultaneously. The timer survives restarts, early re-enable restores monitoring, and the exclusion is applied only at a safe target-snapshot/lease boundary. It cannot mutate an already-issued signed lease or erase prior usage.
6. Local activity history is privacy-friendly and retained for 30 days. Clearing its display does not delete financial or security records.

### Installation and updates

1. Prefer a signed current-user installer, no Windows Service, and no unnecessary administrator elevation. Signing does not guarantee the absence of SmartScreen/UAC prompts.
2. Security-critical updates may install automatically after signature verification and safe transition. Ordinary bug-fix and feature updates require user approval and wait until the active entertainment session ends.
3. Uninstall is owner-authorized, attempts normal session stop/report and backend decommission when online, warns about unresolved offline reports, and removes local credentials/data according to the user's data-retention choice.
4. Reinstall is a fresh enrollment with a new device ID and credential; revoked identities are never reactivated.

### Stage and backend compatibility boundary

1. Stage 3.3 D1–D7, ADR-010 through ADR-018, and the existing one-non-terminal-session/one-device-binding model remain authoritative.
2. Simultaneous entertainment sessions across multiple devices and device switching within a session are deferred. They require a separately reviewed backend redesign; Stage 3.4 must not simulate this behavior locally.
3. Remote multi-PC operation requires the separately planned secure Lovshik Hub/TLS deployment and is not enabled by exposing the current loopback backend.

## Reasoning

- A per-user process meets dashboard-independent enforcement while preserving least privilege and straightforward installation.
- DPAPI, HMAC, signed leases, and durable local state protect the boundary without placing credentials in the UI.
- Event-driven monitoring plus reconciliation balances responsiveness and resource use.
- Explicit extension consent preserves the wallet/debt invariants and prevents enforcement failures from creating financial obligations.
- Immutable target snapshots prevent local target changes from silently altering an already-authorized lease.
- A Named Pipe provides a narrower local interface than an HTTP listener.
- Device health and stale timestamps give the user useful visibility without collecting private app content.

## Consequences and Trade-Offs

- The agent remains best-effort user-space enforcement; a sufficiently privileged user can stop or bypass it.
- A process that refuses to close may remain open when force termination is not authorized; the agent must report the failure honestly and cannot fabricate debt.
- Target changes may remain pending until a safe lease/session boundary.
- The five-device cap and device-management UI require backend API/database extensions; the dashboard remains a later stage.
- Cross-device simultaneous sessions and remote Hub deployment remain deferred until their backend/security contracts are separately approved.
- Following PR #34's merge, the owner authorized the Windows runtime work to proceed in batches of two slices. The current engineering handoff records the implementation sequence and preflight; Stage 3.5 remains separately gated.
