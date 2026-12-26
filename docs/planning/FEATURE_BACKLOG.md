# Tymora Feature Backlog & Lifecycle Tracker

All features follow Tymora's permanent documentation rules.  
**Allowed Statuses:** `Proposed` · `Under Architecture Review` · `Approved` · `In Progress` · `Under Testing` · `Completed` · `Deferred` · `Rejected`  
**Priorities:** `P0` (Critical v0.1 foundation) · `P1` (Core v0.1 user workflow) · `P2` (Post-v0.1 roadmap)

---

## v0.1 Features (Approved)

### `FEAT-001`: Database Foundation, SQLite WAL & Alembic Setup
- **Priority:** `P0`
- **Problem:** Need persistent, transactional SQLite storage compatible with future PostgreSQL migration.
- **Functional Requirements:** Synchronous SQLAlchemy 2.x engine on Python `3.12`; `WAL`, `foreign_keys=ON`, `busy_timeout`; Alembic migrations for all v0.1 tables; `requirements.txt` & `requirements-dev.txt` pinned after Python 3.12 validation.
- **Technical Design:** [DATABASE.md](../database/DATABASE.md), [ADR-002](../adr/ADR-002-synchronous-sqlalchemy-sqlite-wal.md), [ADR-009](../adr/ADR-009-dependency-management-and-lockfiles.md).
- **Dependencies:** Python `3.12` virtual environment.
- **Implementation Tasks:** Configure `database/` engine/session/`BEGIN IMMEDIATE` helpers; author ORM models; create initial Alembic migration.
- **API & Database Changes:** Creates all v0.1 schema tables.
- **Testing Requirements:** Migration upgrade/downgrade; `WAL`/`foreign_keys`/`busy_timeout` pragma assertions; constraint tests.
- **Acceptance Criteria:** `alembic upgrade head` builds schema cleanly; pragmas verified on every connection.
- **Implementation Status:** `Completed` *(Milestone 1 — implemented & verified)*
- **Known Limitations:** Single-writer SQLite throughput (sufficient for v0.1).

### `FEAT-002`: Localhost Security & CSRF Protection Middleware
- **Priority:** `P0`
- **Problem:** Protect `127.0.0.1:8000` endpoints from DNS rebinding and browser-based CSRF without embedding secrets in frontend bundles.
- **Functional Requirements:** `127.0.0.1` binding; `Host`, `Origin`, `Sec-Fetch-Site` validation; required `X-Tymora-Request` header on state-changing browser requests; strict CORS allowlist; `403` CSRF rejections.
- **Technical Design:** [SECURITY.md](../architecture/SECURITY.md), [ADR-006](../adr/ADR-006-localhost-security-and-csrf-protection.md).
- **Dependencies:** FastAPI app core.
- **Implementation Tasks:** Security middleware in `core/`, config settings, API security tests.
- **API & Database Changes:** Enforces `403 Forbidden` on invalid Host/Origin/Sec-Fetch-Site/missing `X-Tymora-Request`.
- **Testing Requirements:** Reject spoofed `Host`, disallowed `Origin`, `cross-site` `Sec-Fetch-Site`, and missing `X-Tymora-Request`.
- **Acceptance Criteria:** All state-changing browser protections verified; zero permanent secrets in frontend bundles.
- **Implementation Status:** `Completed` *(Milestone 1 — implemented & verified)*
- **Known Limitations:** Assumes loopback-only v0.1 deployment; `TYMORA_ALLOW_TRUSTED_LOCAL_SERVICES` defaults to `false`.

### `FEAT-003`: Manual Focus Sessions, Segments & Audited Recovery Review
- **Priority:** `P0`
- **Problem:** Track productive sessions accurately across pauses while preventing silent credit grants on interrupted sessions.
- **Functional Requirements:** `start`, `pause`, `resume`, `complete`, `cancel`; single non-terminal session (`active`, `paused`, `needs_review`); mutual exclusion blocking `start`/`resume` if an entertainment session is `active` (`HTTP 409`); `focus_session_segments`; `needs_review` on server restart with open segment or open segment `> 4h` (`14,400`s); `paused` remains `paused` on restart; `adjust_and_complete` (explicit duration + mandatory review note) & `discard_session`; `focus_session_review_audits`; manual sessions tagged `self_reported`.
- **Technical Design:** [API_SPEC.md](../api/API_SPEC.md), [DATABASE.md](../database/DATABASE.md), [ADR-004](../adr/ADR-004-focus-session-segments-and-recovery-review.md), [ADR-008](../adr/ADR-008-interrupted-focus-recovery-and-audit.md), [ADR-010](../adr/ADR-010-focus-entertainment-mutual-exclusion.md).
- **Dependencies:** `FEAT-001`, `FEAT-002`.
- **Implementation Tasks:** ORM duration bounds + `Migration 0004_focus_persisted_duration_bounds`, `schemas/focus.py`, `focus_repository.py`, `focus_service.py` (lifecycle, Commit-Before-409 4h guard, startup recovery + `FocusRecoveryIntegrityError`, `ADR-010` mutual exclusion, 7d idempotency + `reward_service`/`wallet_service` settlement), `/api/v1/sessions*` routes, `_lifespan` recovery integration.
- **API & Database Changes:** `focus_sessions`, `focus_session_segments`, `focus_session_review_audits` (`<= 2,147,483,647` constraints preserving `NULL` on open segments via `Migration 0004`), `/api/v1/sessions/*`.
- **Testing Requirements:** State transitions, single-open `409`, restart & >4h `needs_review` across `pause`/`complete`/`cancel`, startup integrity validation, `paused` restart preservation, mandatory note & audit record checks, valid-segment overflow rollback, zero-credit post-7d protection, `ADR-010` mutual exclusion, concurrency, and `Migration 0004` upgrade/downgrade tests.
- **Acceptance Criteria:** Paused intervals never earn; interrupted sessions commit `needs_review` before 409; zero-credit completion cannot re-earn after 7d cache expiry; `complete` and `review` are idempotent.
- **Implementation Status:** `Completed` *(Milestone 2 Stage 5 merged in PR `#8`; Milestone 2 Stage 6 cross-stage integration verified)*
- **Known Limitations:** Manual sessions are self-reported only; `session_mode` supports `"manual_online" | "manual_offline"` as a label without offline sync (`FEAT-105`).

### `FEAT-004`: Reward Calculation Engine & Policy Configuration
- **Priority:** `P0`
- **Problem:** Convert completed active focus seconds into entertainment credits using configurable rules.
- **Functional Requirements:** `1:2` default ratio; `60s` cumulative minimum threshold; exact integer seconds above threshold; `10,800s` max wallet cap with excess forfeited at grant time; `GET`/`PUT /api/v1/policy`.
- **Technical Design:** [DATABASE.md](../database/DATABASE.md), [API_SPEC.md](../api/API_SPEC.md), [ADR-003](../adr/ADR-003-ledger-credit-lots-and-fifo-expiry.md).
- **Dependencies:** `FEAT-001`, `FEAT-003`.
- **Implementation Tasks:** `core/constants.py` (`POSTGRES_INT32_MAX`), `RewardPolicy` upper-bound `CheckConstraint`s + `FocusSessionPolicyAudit` model (`Migration 0003`), `reward_service.py` pure integer calculator, `policy_repository`/`policy_service` versioned replacement + immediate non-terminal reassignment (`focus_session_policy_audits`), `/api/v1/policy` (`GET`/`PUT`) routes.
- **API & Database Changes:** `reward_policies` (`<= 2,147,483,647` constraints), `focus_session_policy_audits` (`Migration 0003`), `GET`/`PUT /api/v1/policy`.
- **Testing Requirements:** Boundary tests (`59s`→`0`, `60s`→`120s`, `90s`→`180s`), floor division, large Python ints, strict non-boolean validation, `2,147,483,647` bounds, policy versioning, identical no-op, immediate non-terminal reassignment with monotonic `sequence_number` audit, rollback, concurrency, and Migration `0003` upgrade/downgrade tests.
- **Acceptance Criteria:** Exact integer arithmetic; updating policy creates a new active policy row, immediately reassigns non-terminal focus sessions with monotonic audit sequence, and leaves terminal sessions, wallet transactions, balances, and existing credit-lot expiries unchanged.
- **Implementation Status:** `Completed` *(Milestone 2 Stage 4 merged in PR `#6`; Milestone 2 Stage 6 cross-stage integration verified)*
- **Known Limitations:** `reward_policies.min_earning_interval_seconds` retains its v0.1 column name for schema continuity while acting as the cumulative minimum active focus duration threshold; see [MILESTONE_2_STAGE_4_ARCHITECTURE.md](MILESTONE_2_STAGE_4_ARCHITECTURE.md).

### `FEAT-005`: Ledger Wallet, Credit Lots, Expiry & Transaction History
- **Priority:** `P0`
- **Problem:** Store, expire, and audit entertainment credits reliably with earliest-expiring-first consumption.
- **Functional Requirements:** `wallet_transactions`, `credit_lots` (`48h` / `172,800s` expiry), `wallet_allocations`, FIFO expiry spending, non-mutating `GET /api/v1/wallet`, paginated `/api/v1/wallet/transactions`, `409` on insufficient balance or idempotency payload mismatch. **Transaction Sign Invariant:** `earn` must have positive `amount_seconds` (`> 0`), while `spend` and `expire` must have negative `amount_seconds` (`< 0`).
- **Technical Design:** [DATABASE.md](../database/DATABASE.md), [ADR-003](../adr/ADR-003-ledger-credit-lots-and-fifo-expiry.md).
- **Dependencies:** `FEAT-001`, `FEAT-004`.
- **Implementation Tasks:** Ledger/lot/allocation models & repos, atomic write-path expiry materialization, read-only wallet queries; enforce sign invariant via both a database `CHECK` constraint (`(transaction_type = 'earn' AND amount_seconds > 0) OR (transaction_type IN ('spend', 'expire') AND amount_seconds < 0)`) and service-level validation (with an Alembic migration during `FEAT-005`).
- **API & Database Changes:** `wallet_transactions` (`ck_wallet_transactions_sign` added in Migration `0002`; nullable `entertainment_lease_id` + partial `uq_wallet_tx_entertainment_lease` added in Migration `0005`), `credit_lots`, `wallet_allocations`, `idempotency_records`, `entertainment_session_leases`, `credit_lot_reservations`, `entertainment_lease_reports`; Stage 3 implemented `earn_credits` / `materialize_expired_lots` and read-only `/api/v1/wallet` + `/api/v1/wallet/transactions`; Stage 3.1 added internal lease reservations, accepted usage settlement with private FIFO `_allocate_and_consume_reserved_lots`, durable `0s` settlement reports, fail-closed `unsettled_missing`, `S + A + O_unreserved` cap headroom, and `reserved_balance_seconds` + per-lot `reserved_seconds`/`spendable_seconds` on `GET /api/v1/wallet`.
- **Testing Requirements:** Multi-lot FIFO deduction & deterministic tie-breaking, exact `expires_at == now_utc` & reject-no-clamp expiry boundaries, trusted issuance timestamp enforcement rejecting backdated leases, zero DB writes/pruning on `GET`, permanent ledger vs 7-day cache idempotency & `409` conflicts, durable `0s` settlement replay, `S + A + O_unreserved` cap headroom & overdue partial-reservation reconciliation, `threading.Barrier(4)` concurrency, Migration `0005` upgrade/downgrade safety guards, mismatched partial-index rejection, & FK checks (`24` DB + `32` wallet + `12` FIFO/reservation tests).
- **Acceptance Criteria:** `S + A + O_unreserved == ledger_balance_seconds == total_lot_remaining_seconds` in every state; wallet balance never negative; `earn` always positive and `spend`/`expire` always negative.
- **Implementation Status:** `Completed` *(Stage 3 merged via PR `#4`; Stage 3.1 merged into `main` via PR `#12` at `ebeda64`, verified locally with `262` passing backend tests; no GitHub Actions CI configured)*
- **Known Limitations:** None.

### `FEAT-006`: Controlled Entertainment Sessions, Live Entitlements & Explicit Extensions
- **Priority:** `P1`
- **Problem:** Deliver timed entertainment that stops at authorized credit exhaustion and permits additional time only through deliberate user confirmation.
- **Functional Requirements:** Single non-terminal entertainment session; ADR-010 mutual exclusion; active use of configured Windows desktop apps consumes normal wallet credit FIFO; paused time consumes none; backend issues sequential leases (maximum 30 seconds initially) and reserves specific credit lots; leases cannot cross lot expiry; stop/pause/report reconcile reserved usage; normal credit exhaustion blocks configured apps; explicit two-step extension quote/confirm only when ordinary spendable credit is zero; maximum 900 seconds per extension and 3,600 seconds outstanding debt; unused extension time creates no debt; late stop, missing report, or enforcement failure creates no debt.
- **Technical Design:** [API_SPEC.md](../api/API_SPEC.md), [DATABASE.md](../database/DATABASE.md), [ADR-011](../adr/ADR-011-server-authoritative-entertainment-entitlements.md), [ADR-012](../adr/ADR-012-explicit-extension-debt-accounting.md), [ADR-013](../adr/ADR-013-windows-enforcement-agent.md), [ADR-010](../adr/ADR-010-focus-entertainment-mutual-exclusion.md).
- **Dependencies:** `FEAT-005`; accepted lease/device API contract in `ADR-011` and `ADR-013`. The Windows agent implementation (`FEAT-103`) consumes these backend APIs and is integrated in Stage 3.4; backend service tests do not depend on a running agent binary.
- **Implementation Tasks:** Entertainment session and segment lifecycle; reservation-aware FIFO wallet consumption; sequential lease/report API; extension quote/confirm and idempotency; stop/pause reconciliation; unresolved lease recovery; strict read-only wallet/debt GETs.
- **API & Database Changes:** Entertainment sessions/segments; extension requests/authorizations; lease/report/reservation records; `GET /api/v1/debt`, `GET /api/v1/debt/transactions`; agent lease routes.
- **Testing Requirements:** FIFO with multiple lots; exact expiry boundaries; lease never crosses a lot expiry; reservations cannot exceed unreserved lot seconds; each positive lease report creates one per-lease spend transaction with FIFO allocations and idempotent retries; multiple spends per session; pause consumes zero; out-of-order/duplicate/missing lease reports; backend outage and agent restart; zero-credit cutoff; no debt on late stop or missing report; explicit extension consent; per-extension/debt/exposure caps; unused extension no debt; atomic wallet/debt settlement; read-only GET snapshots; concurrency under `BEGIN IMMEDIATE`.
- **Acceptance Criteria:** The backend is authoritative for time entitlement and accounting; the agent blocks configured applications at exhaustion; only actual use under a confirmed extension creates debt; future focus rewards repay FIFO debt before wallet credits; wallet never becomes negative.
- **Implementation Status:** `Implemented` *(Milestone 3 Stage 0 architecture accepted 2026-12-20 in PR `#11`; Stage 3.2 subset merged in PRs `#14`–`#19` @ `be07da5`; Stage 3.3 architecture baseline merged in `PR #20` @ `11798bc` and **Stage 3.3 PR A–G (`#21`–`#27`, latest `f91ec9f`) merged**; **PR H T8 integration & release gate pending review (`502` local backend tests)**; Stages 3.4–3.5 remain unimplemented and separately gated)*
- **Known Limitations:** Windows user-space enforcement is best-effort and can be bypassed by a sufficiently privileged user. Website/browser enforcement is deferred.
 
### `FEAT-007`: Basic Web Dashboard UI (`dashboard/`)
- **Priority:** `P1`
- **Problem:** Provide a responsive local UI for all v0.1 workflows.
- **Functional Requirements:** Vite + React + TypeScript + Tailwind CSS; Vite `/api` proxy; `package-lock.json` committed; attach `X-Tymora-Request` on mutations; focus & entertainment timers; recovery review modal/form with mandatory note; wallet/lots/history/policy views.
- **Technical Design:** [COMPONENTS.md](../architecture/COMPONENTS.md), [API_SPEC.md](../api/API_SPEC.md), [ADR-009](../adr/ADR-009-dependency-management-and-lockfiles.md).
- **Dependencies:** `FEAT-002` through `FEAT-006`, plus the Windows enforcement agent `FEAT-103` for controlled entertainment in Milestone 3.
- **Implementation Tasks:** Scaffold Vite/React/TS/Tailwind app, API client, UI components, build verification.
- **API & Database Changes:** None (consumes `/api/v1`).
- **Testing Requirements:** `tsc --noEmit`, `npm run build`, E2E smoke test against local backend.
- **Acceptance Criteria:** All v0.1 flows operable from UI; no unnecessary dependencies; zero embedded secrets.
- **Implementation Status:** `Approved` *(not started)*
- **Known Limitations:** Manual browser UI only.

---

## Milestone 3 Planned & Staged Features (`Stage 3.1` & `Stage 3.2 T1–T6` Merged; `PR #20` Architecture Baseline Merged; Stage `3.3` PR A Contract Freeze Active; `PR B–H` & Stages `3.4+` Unimplemented)

| ID | Feature | Priority | Stage | Status |
| --- | --- | --- | --- | --- |
| `FEAT-005` | Wallet FIFO Spending & Reservation-Aware Credit Expiry | `P0` | `3.1` | `Completed (Merged PR #12 @ ebeda64)` |
| `FEAT-006` | Debt Accounting, Explicit Extensions & Focus Reward Settlement (Stage 3.2 Subset) | `P1` | `3.2` | `Implemented & Verified (T1–T6 Merged PRs #14–#19 @ be07da5)` |
| `FEAT-006` | Controlled Entertainment Lifecycle & Leases | `P1` | `3.3` | `Approved (PR #20 merged @ 11798bc; PR A freezes D1–D7; PRs B–H merged (latest `948e5dd`))` |
| `FEAT-103` | Windows Desktop App Enforcement Agent | `P1` | `3.4` | `Architecture accepted (ADR-019); PR A (#30 @ e016e4d), PR B (#31 @ a7627d1), PR C (#32 @ bfcd979), PR D (#33 @ 53e1a8a4a01a47341db02727dc7cf73a46148329f6e6bc6a64da70b69b95ea2b) merged; PR E implemented & open for review (temporary app exclusions, Migration 0011_temporary_target_exclusions; 572 local tests passed); Windows runtime gated` |
| `FEAT-007` | Dashboard with Wallet, Debt, App Configuration & Timers | `P1` | `3.5` | `Approved (Per-Stage Gate — Unimplemented)` |

### Stage 3.4 Architecture Record

- **Architecture:** [Milestone 3 Stage 3.4 Windows Enforcement Agent](MILESTONE_3_STAGE_3_4_ARCHITECTURE.md) and [ADR-019](../adr/ADR-019-windows-agent-runtime-enforcement-and-ipc.md).
- **Antigravity handoff:** [STAGE_3_4_ANTIGRAVITY_HANDOFF.md](../handoffs/STAGE_3_4_ANTIGRAVITY_HANDOFF.md).
- **Implementation status:** Authorized 2026-12-26. PR A — configurable active-device cap — merged in PR #30 (`e016e4d`). PR B — audited `PATCH /api/v1/devices/{device_id}/display-name` and Migration `0008_device_management_audits` — merged in PR #31 (`a7627d1`). PR C — `POST /api/v1/agent/heartbeat`, extended `GET /api/v1/devices` health metadata, and Migration `0009_device_heartbeat_health` — merged in PR #32 (`bfcd979`). PR D — backend-synchronized enforcement preferences (`GET`/`PUT /api/v1/enforcement-preferences`, `GET /api/v1/agent/enforcement-preferences`, Migration `0010_enforcement_preferences`) — merged in PR #33 (`53e1a8a4a01a47341db02727dc7cf73a46148329f6e6bc6a64da70b69b95ea2b`). PR E — auditable fixed 30-minute temporary app exclusions (`GET`/`POST /api/v1/devices/{device_id}/target-exclusions`, `POST .../restore`, extended `GET /api/v1/agent/state`, Migration `0011_temporary_target_exclusions`) — is implemented and open for independent review (not merged). Windows runtime and subsequent slices remain governed by the Stage 3.4 architecture and PR review gates.

## Deferred Post-v0.1 Features

| ID | Feature | Priority | Release Target | Status |
| --- | --- | --- | --- | --- |
| `FEAT-101` | Windows Activity Monitoring Agent (Python) | `P2` | `v0.2` | `Deferred` |
| `FEAT-102` | Chrome/Edge Activity Tracking Extension (MV3) | `P2` | `v0.3` | `Deferred` |
| `FEAT-106` | Website/Browser Blocking Enforcement | `P2` | `Post-Milestone 3` | `Deferred` |
| `FEAT-104` | Android Companion App (Kotlin) & Offline Sync | `P2` | `v0.5` | `Deferred` |
| `FEAT-105` | Lovshik Hub Server Migration, Auto-Classification & Analytics | `P2` | `v1.0` | `Deferred` |
