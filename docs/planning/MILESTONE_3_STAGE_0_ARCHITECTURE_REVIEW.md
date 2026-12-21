# Milestone 3 — Stage 0 Architecture Review

> **Status:** Accepted Milestone 3 Stage 0 Architecture Record — Stage 0 architecture accepted 2026-12-20; owner implementation authorization given 2026-12-21 (Stage 3.1 begins after PR #11 merges; no Milestone 3 code implemented yet).  
> **Baseline:** main at 26d3c332c91103ffa7adf79b2726203ff6e7ac654f5b2198b68e00b1f279eaf1 (2026-12-20).  
> **Scope:** Product rules, backend accounting, entertainment-session contract, Windows enforcement boundary, security, and Milestone 3 sequencing.  
> **Governance:** M3-Q1 through M3-Q8 were approved by the repository owner on 2026-12-20. On 2026-12-21, the owner authorized Milestone 3 implementation: PR #11 remains documentation-only and must merge first, Stage 3.1 is authorized to begin post-merge, and Stages 3.2 onwards remain subject to stage-by-stage review and authorization.

---

## 1. Executive summary

Tymora's next milestone changes the entertainment model from **manual time accounting** to **controlled, explicitly authorized entertainment**.

The intended product behavior is:

1. Normal entertainment consumes available, unexpired wallet credits.
2. When authorized entertainment time reaches zero, configured entertainment apps must be blocked by a local Windows enforcement agent.
3. A user may deliberately request an extension. The extension must show the additional time and resulting debt before the user confirms it.
4. Debt is created only for extension time actually used after ordinary wallet credits are exhausted. A late stop, agent delay, or enforcement failure must not silently create debt.
5. Future productive rewards repay existing debt before any remainder is credited to the wallet.
6. Debt and wallet credits remain separate accounting domains. The wallet never becomes negative.

This architecture was approved by the repository owner on 2026-12-20. The accepted decisions are recorded in §10 and formalized in ADR-011 through ADR-013. Owner implementation authorization was subsequently given on 2026-12-21 for Stage 3.1 to begin once PR #11 merges, with Stages 3.2 onwards subject to stage-by-stage review and authorization. No Milestone 3 code or migration has been implemented yet.

## 2. Existing contracts to preserve

Unless explicitly changed by the owner, Milestone 3 preserves:

- **Work → Earn → Enjoy** as the product rule.
- Default reward ratio: 1 productive minute earns 2 entertainment minutes.
- Minimum cumulative productive duration: 60 active seconds.
- Maximum wallet balance: 10,800 seconds (180 minutes).
- Credit-lot expiry: 172,800 seconds (48 hours).
- Integer seconds, UTC timestamps, UUIDv4 identifiers.
- Non-negative wallet balance and the existing wallet transaction sign invariant.
- FIFO consumption of credit lots, which is still pending under FEAT-005.
- GET routes remain strictly read-only; expiry materialization remains on write paths.
- SQLite write operations remain atomic under BEGIN IMMEDIATE; repositories flush but do not commit.
- Focus and entertainment sessions remain mutually exclusive while both are active, enforced by the backend as specified in ADR-010.
- The backend remains independent of the monitored Windows laptop. The enforcement agent is a separate client, not backend business logic running inside the server process.
- No screenshots, keylogging, message inspection, page-content inspection, or other private-content surveillance.

## 3. Current documentation conflict and implementation gap

The current accepted contracts describe a different behavior:

- Before Milestone 3 acceptance, FR-08 and ADR-007 settled at stop by deducting the lesser of elapsed time and available balance, recording the remainder as `overdraft_seconds`. This is retained only as a historical description; the accepted M3 contract supersedes it.
- The superseded ADR-007 said that a user who stopped late could accumulate overdraft; that behavior is no longer part of the accepted contract.
- FEAT-006 currently describes manual start/pause/resume/stop and overdraft settlement.
- The prior backlog deferred FEAT-103 to v0.4; the Windows desktop-app scope is now approved for M3.4, while website/browser blocking remains deferred as FEAT-106.
- API_SPEC.md describes entertainment spending as a single settlement at stop; there is no enforcement lease or explicit extension endpoint.
- DATABASE.md records overdraft_seconds on entertainment_sessions, but has no extension authorization, debt, or debt-repayment records.
- SECURITY.md anticipates trusted local agents but says dedicated per-client credentials are still future work. X-Tymora-Request alone is not an agent authentication scheme.

**Important accounting gap:** The present wallet is debited when the entertainment session is stopped. That is sufficient for manual tracking, but it does not tell an enforcement agent how much entertainment time is still authorized while a session is running. Automatic cutoff requires a server-authoritative, renewable entitlement/lease and clearly defined credit-expiry behavior during an active or paused session.

The review therefore proposes a new contract rather than treating automatic app closure as a small addition to the existing stop endpoint.

## 4. Approved product lifecycle

### 4.1 Normal entertainment

- A session can start only when the backend confirms positive spendable credit and no active focus session.
- The backend provides the enforcement agent with a bounded authorization for the configured apps.
- Active entertainment consumes authorized credit time; paused entertainment consumes none. Each accepted positive normal-credit lease report produces one FIFO spend transaction tied to that lease and session; multiple spend transactions per session are allowed, while each lease can settle only once.
- The backend remains authoritative for balances, lot expiry, session state, and time. The agent enforces the authorization locally.
- When no ordinary credit remains, the agent blocks configured entertainment apps unless a confirmed extension is active.

### 4.2 Explicit extension

Approved extension flow:

1. The user reaches the ordinary credit limit and the configured app is blocked.
2. The user opens the Tymora dashboard and requests a specific extension duration.
3. The dashboard presents the exact added time, maximum resulting debt, and the productive time required to repay it.
4. The user deliberately confirms. No extension is created by timeout, delayed stop, or an agent retry.
5. The backend records an immutable extension authorization and issues a bounded agent authorization.
6. Debt is incurred only for the actual active entertainment seconds used beyond ordinary wallet credit, up to the confirmed extension allowance.
7. Unused authorized extension time creates no debt.
8. Any time beyond the explicit extension allowance is an enforcement overrun, not automatic debt. It should be recorded separately for diagnosis and must not silently become a debt obligation.

Example at the default 2:1 reward rate: using 10 minutes of explicitly approved extension creates 600 seconds of entertainment debt, requiring 300 seconds of eligible productive focus time to repay.

### 4.3 Debt repayment

Approved settlement when a focus session earns a gross reward:

1. Calculate the gross reward using the focus session's assigned reward policy, exactly as today.
2. Apply the gross reward to outstanding debt, oldest debt first.
3. Credit only the remaining reward to the wallet, subject to the existing wallet cap.
4. Record gross reward, debt repaid, wallet amount requested, and wallet amount actually granted distinctly.
5. Preserve focus_sessions.reward_seconds_granted as the number actually credited to the wallet. Do not silently redefine this existing field.

Debt is measured in entertainment seconds. The 2:1 policy converts productive time into entertainment-seconds of reward before debt repayment; it does not change the unit or sign rules in the wallet ledger.

## 5. Approved accounting model

Keep the existing wallet ledger separate from debt.

### 5.1 Extension and debt records

Accepted conceptual records:

- **Extension authorization:** immutable record of session, requested/approved seconds, confirmation timestamp, expiry, and idempotency identity.
- **Debt grant:** one immutable debt lot per accepted extension-lease usage report, created for the actual authorized extension time used in that report. No grant is created for unused authorization.
- **Debt repayment allocation:** immutable allocation from a completed focus reward to a specific debt grant, including the focus session and seconds repaid.

Outstanding debt is derived from grants minus repayment allocations. It is not stored as a negative wallet balance and does not produce a wallet_transactions row.

This supports an auditable history: which extension created a debt, how much was actually used, and which productive sessions repaid it.

### 5.2 Focus reward settlement

The accounting should distinguish:

| Quantity | Meaning |
|---|---|
| gross_reward_seconds | Reward calculator output before debt or wallet-cap handling |
| debt_repaid_seconds | Portion applied to oldest outstanding debt |
| wallet_requested_seconds | Gross reward minus debt repayment |
| reward_seconds_granted | Actual wallet credit after the existing cap is applied |
| forfeited_seconds | Wallet-requested amount not granted because of the cap |

A dedicated append-only settlement/allocation record is defined in DATABASE.md §5.6. The wallet ledger remains reserved for wallet balance events.

### 5.3 Approved debt rules

- Debt is created only from an explicitly confirmed extension actually used.
- Repayment is oldest-first (FIFO).
- Debt does not expire. Normal wallet credit lots continue to expire after 48 hours.
- Debt repayments are not reversed by wallet expiry and do not count toward the wallet cap.
- If gross reward is smaller than outstanding debt, all gross reward repays debt and no wallet lot is created.
- If debt is cleared partway through a focus reward, the remainder can be granted to the wallet and is subject to the usual cap.

## 6. Windows enforcement architecture

### 6.1 Responsibilities

**Backend**
- Owns wallet balances, lot expiry, session state, extension approval, debt creation, debt repayment, and audit history.
- Issues short-lived, bounded authorizations to the agent.
- Does not attempt to enumerate or terminate Windows processes itself.

**Windows enforcement agent**
- Runs on the laptop whose apps are controlled, independently of where the backend is hosted.
- Enforces only apps explicitly configured by the user.
- Receives server-authorized time allowances and reports session/enforcement state.
- Blocks configured apps when the current authorization is exhausted or expires.
- Does not collect app content, screenshots, keystrokes, messages, or browsing content.

**Dashboard**
- Starts and manages focus/entertainment sessions.
- Shows wallet, expiring lots, debt, repayment history, configured apps, and extension confirmation.
- Does not itself provide enforcement; closing the browser or dashboard must not disable the agent.

### 6.2 Authorization lease contract

The agent should not infer entitlement from its own local countdown or a browser timer.

Accepted lease model:

- The backend issues a short-lived authorization lease containing the authorized session/device, allowed app policy, remaining ordinary credit or confirmed extension allowance, server issue time, and hard expiry.
- The lease is bounded by the current entitlement and a short renewal interval; it cannot create additional credit or approve an extension.
- The agent renews while connected. The backend validates session state and recalculates the remaining entitlement on every renewal.
- If the backend cannot be reached, the agent may honor only the remaining portion of the last valid lease. When that lease expires, configured apps are blocked.
- An extension cannot be approved offline. It must be committed by the backend before a new lease includes extension time.
- On agent startup/restart, the agent must reconcile with the backend before allowing configured entertainment apps.
- Exact lease duration, signing/authentication mechanism, heartbeat cadence, and clock-skew tolerance require implementation-level design and security review.

### 6.3 Agent security boundary

- Do not enable trusted local service writes merely by setting X-Tymora-Request.
- Give each installed agent a distinct credential with an explicit enrollment, storage, revocation, and rotation lifecycle.
- Keep credentials out of frontend assets and logs. The local credential is stored using Windows-protected storage such as DPAPI or an equivalent protected facility.
- For a future remote Lovshik Hub server, use an authenticated encrypted private-network/TLS connection and device-specific credentials.
- Run with the least privileges needed. Administrative or kernel-level enforcement is not assumed by this proposal.

### 6.4 Enforcement action and honest limitations

The agent must act only on the user's configured entertainment targets. The required behavior is a graceful close request followed by a lock/blocked state. Force-termination should be opt-in per application because it can cause loss of unsaved work.

A user-space agent is not equivalent to tamper-proof operating-system policy. A user with sufficient privileges may stop or bypass it. Milestone 3 accepts this best-effort limitation; stronger OS policy enforcement is out of scope unless separately approved in a later milestone.

## 7. Credit expiry during an entertainment session — accepted lease/reservation rule

The existing 48-hour rule says expired lots cannot be consumed, while the current entertainment contract calculates the spend at stop. Automatic cutoff introduces a timing issue: a credit lot could expire while a session is active or paused.

Accepted direction:

- Active seconds consume the oldest eligible, unexpired credit lots.
- Paused seconds consume nothing.
- Lot expiry continues on wall-clock time; a lot that expires while the session is paused is unavailable when the session resumes.
- The backend recalculates entitlement at start, resume, and lease renewal. The agent may enforce only the lease it has received.
- Session stop performs final reconciliation; it must not retroactively make expired credits spendable.

Milestone 3 uses bounded sequential leases with explicit credit-lot reservations. A lease may not cross the next relevant lot-expiry boundary. A lease report consumes only reserved seconds used within that lease window; unused reservations are released before expiry materialization. If a report is missing, the state remains unresolved and the backend issues no further lease/session until audited recovery. The existing stop-only settlement is superseded by ADR-011.

## 8. Accepted API surface

Existing focus/wallet routes remain. The following Milestone 3 route families are accepted:

- `POST /api/v1/extension-requests` — create a non-binding quote.
- `POST /api/v1/extension-requests/{request_id}/confirm` — separately confirm the exact extension.
- `GET /api/v1/debt` and `GET /api/v1/debt/transactions` — read-only debt balance and audit history.
- `POST /api/v1/agent/enrollments` — redeem one-time device enrollment.
- `POST /api/v1/agent/leases/renew` and `POST /api/v1/agent/leases/{lease_id}/report` — report usage and renew/finalize bounded leases.
- `POST /api/v1/devices/{device_id}/revoke` — revoke a device (owner-authorized dashboard route).

Accepted route families: `POST /api/v1/extension-requests` (quote), `POST /api/v1/extension-requests/{request_id}/confirm`, `GET /api/v1/debt`, `GET /api/v1/debt/transactions`, `POST /api/v1/agent/enrollments`, `POST /api/v1/agent/leases/renew`, `POST /api/v1/agent/leases/{lease_id}/report`, and owner-authorized `POST /api/v1/devices/{device_id}/revoke`. Mutations require idempotency and atomic persistence; GET routes remain strictly read-only. Request/response schemas and detailed error payloads are implementation specifications, not permission to change these route semantics.

## 9. Accepted Milestone 3 sequencing

| Stage | Scope | Exit condition |
|---|---|---|
| **3.0 Architecture** | Owner decisions; revised requirements; ADR-011–013; schema/API/security plan | Accepted architecture and synchronized normative docs (complete in PR #11) |
| **3.1 Wallet FIFO** | Complete FEAT-005 lot allocation and expiry boundaries | Deterministic, tested FIFO spending and read-only balance |
| **3.2 Debt accounting** | Extension authorization records, debt grants, repayment allocations, debt read APIs, focus reward integration | Explicit extension is auditable; rewards repay debt atomically before wallet grants |
| **3.3 Entertainment backend** | FEAT-006 lifecycle, active entitlement, lease API, stop reconciliation and enforcement event handling | Backend is authoritative for available time, extension use, and cutoff |
| **3.4 Windows agent** | Bring the Windows-app subset of FEAT-103 forward; enrollment, leases, app allowlist, lock behavior, recovery | Configured apps block at exhaustion; no extension without server approval |
| **3.5 Dashboard** | FEAT-007 focus/entertainment UX, app configuration, wallet/debt and extension UX | User can see and operate the complete Work → Earn → Enjoy loop |

Website/browser blocking is explicitly deferred to FEAT-106 after Milestone 3; it is not part of the accepted Windows desktop-app enforcement scope.

## 10. Owner-approved decision register

The repository owner approved the recommended defaults in this register on **2026-12-20** ("ok looks good" in the Stage 0 architecture review). These decisions are formalized by accepted ADR-011, ADR-012, and ADR-013.

| ID | Approved decision | Binding rule |
|---|---|---|
| **M3-Q1** | Explicit extension only | Extensions are available only after ordinary spendable wallet credit reaches zero. Debt arises only from actual active seconds used within a separately confirmed extension authorization. Unused extension time creates no debt. Late stops, missing reports, agent delay, and enforcement failure never create debt. |
| **M3-Q2** | FIFO repayment; debt never expires | Apply gross focus reward to oldest debt first. Only the remainder is eligible for wallet credit and the existing wallet cap. Debt is separate from wallet transactions and never expires. |
| **M3-Q3** | Automatic app cutoff | At entitlement exhaustion, gracefully request app close, then enforce the configured blocked state. Force termination is off by default and opt-in per app. |
| **M3-Q4** | Fail closed on outage | Honor only the remaining portion of the last valid bounded lease (maximum 30 seconds initially). Block configured apps when it expires. No offline extension. Restart requires backend reconciliation. An unreconciled report prevents further leases/sessions until audited recovery. |
| **M3-Q5** | Windows desktop apps first | Milestone 3 covers explicitly configured Windows desktop applications only. Website/browser blocking is deferred. No private-content monitoring. |
| **M3-Q6** | Configurable limits with approved defaults | Maximum 900 seconds per extension; maximum 3,600 seconds of outstanding debt. Both are versioned policy values. At most one extension authorization with unused approved seconds may exist for the single open entertainment session. Once fully consumed, another authorization may be confirmed if outstanding debt plus unused exposure plus the new request remains within the debt cap; exposure reserves capacity but is not debt. Requests over a limit are rejected, not silently shortened. |
| **M3-Q7** | Preserve 48-hour lot expiry | Active use consumes credit FIFO from specific reserved lots. Paused time consumes none; expiry continues on wall-clock time. A lease cannot cross the relevant expiry boundary, and reports/reservations are reconciled before expiry materialization. |
| **M3-Q8** | Least-privilege user-space enforcement | First Windows agent is a user-space, least-privilege, best-effort process. It is not tamper-proof; a sufficiently privileged user can disable it. No kernel driver or silent elevation. |

### Technical guardrails

- Initial maximum lease duration: `30` seconds.
- At most one unsettled lease per device/session.
- At most one extension authorization with unused approved seconds per single open entertainment session. A fully consumed authorization may be followed by another confirmation if outstanding debt plus unused exposure plus the new authorization does not exceed 3,600 seconds; exposure is capacity reserved, not debt.
- A normal-credit lease reserves its seconds against specific FIFO credit lots and cannot extend any lot's original expiry.
- Agent reports are lease-bound, ordered, bounded, and idempotent. Each positive normal-credit report creates one wallet spend transaction and FIFO lot allocations atomically; stop reconciles the final lease without aggregate duplicate spending.
- Milestone 3 replaces the v0.1 unique-per-entertainment-session spend index with unique-per-lease spend identity, preserving historical rows and wallet sign/earning invariants.
- A missing/unreconciled report is not estimated as debt and blocks new authorization until recovery.
- The existing `focus_sessions.reward_seconds_granted` field continues to mean actual wallet credit, not gross focus reward.

## 11. Documentation integration record

The owner-approved architecture has been synchronized across the following normative documents in this PR:

1. `docs/planning/REQUIREMENTS.md` — FR-08 and FR-11 through FR-14; agent security NFR.
2. `docs/adr/ADR-005` and `ADR-007` — marked superseded with historical notes; new accepted `ADR-011`, `ADR-012`, and `ADR-013` added and indexed.
3. `docs/api/API_SPEC.md` — accepted Milestone 3 route families, leases, extension confirmation, debt reads, and agent authentication.
4. `docs/database/DATABASE.md` — planned target records for reservations, leases, reports, extension authorizations, debt lots, and reward settlements.
5. `docs/architecture/SECURITY.md`, `SYSTEM_OVERVIEW.md`, `ARCHITECTURE.md`, `COMPONENTS.md`, and `DATA_FLOW.md` — device identity, per-device credentials, privacy boundary, fail-closed agent behavior, and controlled lease/extension flows.
6. `README.md`, `docs/README.md`, `docs/planning/PRODUCT_VISION.md`, `ROADMAP.md`, `RELEASE_PLAN.md`, `FEATURE_BACKLOG.md`, `docs/engineering/DEVELOPMENT_SETUP.md`, `DEPLOYMENT.md`, `TESTING_STRATEGY.md`, `docs/implementation/IMPLEMENTATION_STATUS.md`, `FEATURE_LOG.md`, `CHANGELOG.md`, `docs/testing/TEST_PLAN.md`, `KNOWN_ISSUES.md`, and `docs/handoffs/CURRENT_HANDOFF.md` — synchronized roadmap, engineering guides, and authorization status.

**Implementation gate:** Stage 0 architecture was accepted on 2026-12-20, and owner implementation authorization was given on 2026-12-21. PR #11 is documentation-only (no application code, Alembic migration, dashboard, Windows agent, or Milestone 3 test suite is included) and still must be merged into `main`. Stage 3.1 is authorized to begin after PR #11 merges; Stages 3.2 onwards remain subject to stage-by-stage review and authorization.

---

**Decision status:** Milestone 3 Stage 0 architecture is accepted (2026-12-20), and Milestone 3 implementation was authorized by the owner (2026-12-21). ADR-011, ADR-012, and ADR-013 are the normative decisions; requirements, API/database/security contracts, backlog, and handoff are synchronized in this PR. No Milestone 3 application code, migration, runtime behavior, or test result has been implemented yet; Stage 3.1 begins after PR #11 merges, with Stages 3.2+ gated per stage.
