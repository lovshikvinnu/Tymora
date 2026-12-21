# ADR-011: Server-Authoritative Entertainment Entitlements and Automatic Cutoff

- **Decision ID:** ADR-011
- **Title:** Server-Authoritative Entertainment Entitlements and Automatic Cutoff
- **Date:** 2026-12-20
- **Status:** accepted
- **Supersedes:** ADR-005 (manual timed-entertainment spending model)

## Context and Problem

ADR-005 established manually controlled timed entertainment sessions, with wallet settlement at `stop`. That model is insufficient for automatic cutoff: the backend must know how much entertainment time is authorized while the session is running, and a local component must enforce the limit even when the dashboard is closed.

Milestone 3 also preserves 48-hour credit-lot expiry. A credit lot can expire while a session is active or paused, so an agent cannot receive an unlimited local countdown that silently extends the validity of a credit.

## Options Considered

1. **Stop-only settlement:** Deduct all elapsed time when the user presses `stop`. This cannot enforce exhaustion in real time.
2. **Backend-only enforcement:** Ask the backend to close Windows processes. The backend may run on a different machine and cannot reliably control the user's desktop.
3. **Backend-authoritative, bounded leases enforced by a separate Windows agent:** The backend issues a short authorization; the local agent enforces it and reports bounded usage for settlement.

## Decision Taken

Adopt option 3.

### Entertainment lifecycle and entitlement

1. Only one non-terminal entertainment session (`active` or `paused`) may exist at a time. ADR-010 mutual exclusion with actively running focus sessions remains in force.
2. A session may start only when the backend confirms positive spendable, unexpired wallet credit.
3. Active entertainment consumes wallet credit continuously through sequential, backend-authorized leases. Credit lots are consumed FIFO by earliest expiry, then deterministic creation/ID ordering.
4. Paused entertainment consumes no credit. Pausing closes/finalizes the current lease; resuming requires a new backend authorization.
5. The backend is the authority for session state, UTC time, wallet balance, lot expiry, and entitlement. The local agent never creates wallet credit, debt, or an extension.
6. When no ordinary wallet credit remains, the backend issues no further normal-entitlement lease. The configured apps are blocked unless a separately confirmed extension is available under ADR-012.
7. A late stop, agent delay, missing report, or enforcement failure does not create debt. Debt is permitted only by ADR-012.

### Bounded lease and credit-expiry contract

1. There is at most one unsettled lease per device and entertainment session.
2. Each lease authorizes a bounded number of active seconds and is valid for no more than **30 seconds** in the initial Windows release. A lease must also end no later than the earliest credit-lot expiry boundary that constrains the reserved entitlement.
3. Before issuing a normal lease, the backend reserves the corresponding seconds from eligible FIFO credit lots. Reservations do not extend a lot's original `expires_at`. The available wallet response must distinguish spendable/unreserved seconds from seconds reserved by the active lease.
4. The agent measures only the configured target-process runtime using a monotonic clock. Multiple configured processes running at once count as one shared entertainment clock, not multiple simultaneous debits. It does not inspect window titles, document contents, page contents, keystrokes, screenshots, or messages.
5. The agent reports usage for the exact lease, bounded by the authorized seconds and the lease's allowed time window. The backend validates the device, lease identity, monotonic sequence, and idempotency, then atomically consumes the reported reserved credit FIFO and releases unused reservation.
6. Expiry continues on wall-clock time, including during pauses. A paused session has no active lease; any lot that expires while paused is unavailable on resume.
7. Lease reports must be reconciled before remaining reserved amounts are materialized as expired. A report may settle only its own lease window and can never make a lot spendable after its original expiry.
8. A missing lease report is an unresolved accounting state. The backend issues no new entertainment lease/session until the report is recovered or the owner completes an audited recovery action. Missing usage is never converted into debt automatically.

### Incremental wallet-ledger settlement

1. Each accepted normal-credit lease usage report with `reported_active_seconds > 0` creates exactly one negative `spend` row in `wallet_transactions`, linked to both the entertainment session and that exact lease.
2. The spend transaction is allocated FIFO across the specific `credit_lot_reservations` for that lease using `wallet_allocations`. The lot balances and wallet ledger are updated in the same `BEGIN IMMEDIATE` transaction as the accepted lease report.
3. A report with zero active seconds creates no zero-value wallet transaction or allocation; it releases its unused reservation.
4. This is an explicit Milestone 3 refinement to the v0.1 database index `uq_wallet_tx_entertainment_session`: a session may now have multiple spend rows, but each lease can have at most one spend row via a new unique `entertainment_lease_id` link/index. The existing earning uniqueness by focus session and the wallet transaction sign invariant remain unchanged.
5. This makes wallet balance and FIFO lot balances reflect every accepted lease report while the entertainment session is still open; settlement is not postponed until `stop`. Stop only reconciles the final lease and closes the session.

### Cutoff behavior

1. When the current authorization is exhausted or expires, the agent requests a graceful close of configured apps and prevents relaunch/continued interaction using its configured blocked state.
2. Force-termination is disabled by default and may be enabled explicitly per app because it can lose unsaved work.
3. The user-space agent runs with least privilege and is best-effort, not tamper-proof. An administrator may be able to stop or bypass it; this limitation must be stated clearly.

## Reasoning

- Stop-only accounting cannot provide automatic cutoff or timely credit-lot expiry handling.
- A separate agent can enforce the policy on the laptop without coupling the backend to the monitored machine.
- Short sequential leases cap offline allowance and prevent the agent from minting time.
- Reserving lots for an outstanding lease prevents other wallet writes from expiring or double-spending seconds before the lease report is reconciled.
- A missing report is treated as an integrity/recovery problem rather than silently charging debt or fabricating usage.
- Process-level observation of an explicit allowlist is enough for the first release and avoids private-content surveillance.

## Consequences and Trade-Offs

- **Positive:** Backend authority, real cutoff, deterministic FIFO settlement, preserved 48-hour expiry, and separation between backend and Windows enforcement.
- **Trade-off:** Requires lease, reservation, report, device-authentication, and recovery state. The user-space agent is not resistant to a privileged user deliberately disabling it.
- **Scope:** Milestone 3 covers configured Windows desktop apps only. Website/browser blocking is deferred to a later milestone; this ADR does not authorize page-content tracking.
