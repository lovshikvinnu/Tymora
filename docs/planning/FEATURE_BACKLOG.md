# Tymora Feature Backlog & Lifecycle Tracker

All features follow the standardized lifecycle defined by Tymora's Documentation-First directive.  
**Allowed Statuses:** `Proposed` · `Under Architecture Review` · `Approved` · `In Progress` · `Under Testing` · `Completed` · `Deferred` · `Rejected`

---

## v0.1 Features

### `FEAT-001`: Database Foundation, SQLite WAL & Alembic Setup
- **Problem:** Need persistent, transactional SQLite storage compatible with future PostgreSQL migration.
- **Functional Requirements:** Synchronous SQLAlchemy 2.x engine; `WAL`, `foreign_keys=ON`, `busy_timeout`; Alembic migrations for all v0.1 tables.
- **Technical Design:** [DATABASE.md](../database/DATABASE.md), [ADR-002](../decisions/ADR/ADR-002-synchronous-sqlalchemy-sqlite-wal.md).
- **Dependencies:** Python `3.12` venv, approved schema.
- **Implementation Tasks:** Configure `database/` engine/session/transaction helpers; author ORM models; generate initial Alembic migration.
- **API & Database Changes:** Creates all v0.1 schema tables.
- **Testing Requirements:** Migration upgrade/downgrade test; FK & WAL pragma verification; concurrent write locking test.
- **Acceptance Criteria:** `alembic upgrade head` creates schema cleanly; `PRAGMA foreign_keys` and `journal_mode=wal` verified.
- **Implementation Status:** `Approved` *(not started)*
- **Known Limitations:** Single-writer SQLite throughput (acceptable for v0.1).

### `FEAT-002`: Localhost Security & CSRF Protection Middleware
- **Problem:** Protect `127.0.0.1:8000` endpoints from DNS rebinding and browser-based CSRF without embedding secrets in frontend bundles.
- **Functional Requirements:** `127.0.0.1` binding; `Host`/`Origin` validation; restricted CORS; CSRF enforcement on mutating routes.
- **Technical Design:** [SECURITY.md](../architecture/SECURITY.md), [ADR-006](../decisions/ADR/ADR-006-localhost-security-and-csrf-protection.md).
- **Dependencies:** Resolution of `PD-004` (exact CSRF mechanism).
- **Implementation Tasks:** Middleware implementation in `core/`; configuration in `.env`; FastAPI integration tests.
- **API & Database Changes:** `403 Forbidden` responses on invalid Host/Origin/CSRF.
- **Testing Requirements:** Invalid `Host`, disallowed `Origin`, missing CSRF rejection tests.
- **Acceptance Criteria:** All state-changing requests reject cross-origin/rebinding attempts; no secrets in `dashboard/`.
- **Implementation Status:** `Under Architecture Review` *(awaiting `PD-004`)*
- **Known Limitations:** Assumes loopback-only deployment in v0.1.

### `FEAT-003`: Manual Focus Sessions, Segments & Recovery Review
- **Problem:** Track productive sessions accurately across pauses while preventing silent credit grants on interrupted sessions.
- **Functional Requirements:** `start`, `pause`, `resume`, `complete`, `cancel`; single non-terminal session; `focus_session_segments`; `needs_review` recovery flow; manual sessions tagged `self_reported`.
- **Technical Design:** [API_SPEC.md](../api/API_SPEC.md), [DATABASE.md](../database/DATABASE.md), [ADR-004](../decisions/ADR/ADR-004-focus-session-segments-and-recovery-review.md).
- **Dependencies:** `FEAT-001`, resolution of `PD-003`.
- **Implementation Tasks:** Models, repositories, session state-machine service, `/api/v1/sessions` routes, idempotency integration.
- **API & Database Changes:** `focus_sessions`, `focus_session_segments`, `/api/v1/sessions/*`.
- **Testing Requirements:** State transition matrix, single-open constraint (`409`), pause exclusion, recovery review flow.
- **Acceptance Criteria:** Paused intervals never earn; interrupted sessions enter `needs_review`; `complete` is idempotent.
- **Implementation Status:** `Under Architecture Review` *(awaiting `PD-003`)*
- **Known Limitations:** Manual sessions are self-reported only.

### `FEAT-004`: Reward Calculation Engine & Policy Configuration
- **Problem:** Convert verified/completed focus time into entertainment credits according to configurable rules.
- **Functional Requirements:** `1:2` default ratio; `60s` cumulative minimum threshold; exact integer seconds above threshold; `10,800s` max cap with excess forfeited at grant time; `GET`/`PUT /api/v1/policy`.
- **Technical Design:** [DATABASE.md](../database/DATABASE.md), [API_SPEC.md](../api/API_SPEC.md), [ADR-003](../decisions/ADR/ADR-003-ledger-credit-lots-and-fifo-expiry.md).
- **Dependencies:** `FEAT-001`, `FEAT-003`.
- **Implementation Tasks:** Policy model/repo/service, reward calculator service, `/api/v1/policy` routes.
- **API & Database Changes:** `reward_policies`, `/api/v1/policy`.
- **Testing Requirements:** Boundary tests at `59s`, `60s`, `61s`, `90s`, and cap clamping around `10,800s`.
- **Acceptance Criteria:** Zero float arithmetic; policy updates preserve historical session/lot provenance.
- **Implementation Status:** `Approved` *(not started)*
- **Known Limitations:** None identified.

### `FEAT-005`: Ledger Wallet, Credit Lots, Expiry & Transaction History
- **Problem:** Store, expire, and audit entertainment credits reliably with earliest-expiring-first consumption.
- **Functional Requirements:** `wallet_transactions`, `credit_lots` (`48h` expiry), `wallet_allocations`, FIFO expiry spending, read-only `GET /api/v1/wallet`, paginated `/api/v1/wallet/transactions`, `409` on insufficient balance or idempotency mismatch.
- **Technical Design:** [DATABASE.md](../database/DATABASE.md), [ADR-003](../decisions/ADR/ADR-003-ledger-credit-lots-and-fifo-expiry.md).
- **Dependencies:** `FEAT-001`, `FEAT-004`.
- **Implementation Tasks:** Ledger/lot/allocation models & repos, atomic expiry materialization on write paths, read-only wallet query service.
- **API & Database Changes:** `wallet_transactions`, `credit_lots`, `wallet_allocations`, `idempotency_records`, `/api/v1/wallet*`.
- **Testing Requirements:** Multi-lot FIFO deduction, 48h boundary expiry, read-only `GET` verification, `409` idempotency conflict.
- **Acceptance Criteria:** Ledger invariants hold across all earn/spend/expire sequences; `GET` never writes to DB.
- **Implementation Status:** `Approved` *(not started)*
- **Known Limitations:** None identified.

### `FEAT-006`: Timed Entertainment Sessions
- **Problem:** Allow users to manually spend wallet credits in real time via timed entertainment sessions.
- **Functional Requirements:** Start and stop manually controlled entertainment sessions; record actual elapsed duration; deduct credits FIFO from wallet.
- **Technical Design:** [API_SPEC.md](../api/API_SPEC.md), [DATABASE.md](../database/DATABASE.md), [ADR-005](../decisions/ADR/ADR-005-timed-entertainment-sessions.md).
- **Dependencies:** `FEAT-005`, resolution of `PD-001` and `PD-002`.
- **Implementation Tasks:** `entertainment_sessions` model/repo/service, `/api/v1/entertainment-sessions*` routes.
- **API & Database Changes:** `entertainment_sessions`, `/api/v1/entertainment-sessions/*`.
- **Testing Requirements:** Start with 0 balance (`409`), stop deduction, idempotent stop, overdraft rule once `PD-001` finalized.
- **Acceptance Criteria:** Elapsed seconds match server UTC timestamps and deduct earliest-expiring lots atomically.
- **Implementation Status:** `Under Architecture Review` *(awaiting `PD-001`, `PD-002`)*
- **Known Limitations:** Manual start/stop only in v0.1; no app/site enforcement.

### `FEAT-007`: Basic Web Dashboard UI
- **Problem:** Provide a clean browser UI for managing focus sessions, entertainment sessions, wallet status, history, and policy config.
- **Functional Requirements:** Vite + React + TypeScript + Tailwind CSS; Vite `/api` proxy; live timer display; recovery review prompt; wallet/lot expiry view; transaction history; policy editor.
- **Technical Design:** [COMPONENTS.md](../architecture/COMPONENTS.md), [API_SPEC.md](../api/API_SPEC.md).
- **Dependencies:** `FEAT-002` through `FEAT-006`, resolution of `PD-005`.
- **Implementation Tasks:** Scaffold Vite/React/TS/Tailwind app in `dashboard/`, build API client, pages/components, basic UI tests/build check.
- **API & Database Changes:** None (consumes `/api/v1`).
- **Testing Requirements:** TypeScript build (`tsc`), production Vite build (`npm run build`), end-to-end smoke verification against local backend.
- **Acceptance Criteria:** All v0.1 workflows operable from dashboard with zero embedded secrets.
- **Implementation Status:** `Approved` *(not started)*
- **Known Limitations:** Desktop/browser auto-tracking not included.

---

## Deferred Post-v0.1 Features

| ID | Feature | Status | Notes |
| --- | --- | --- | --- |
| `FEAT-101` | Windows Activity Monitoring Agent (Python) | `Deferred` | Post-v0.1 |
| `FEAT-102` | Chrome/Edge Activity Tracking & Site Blocking (MV3) | `Deferred` | Post-v0.1 |
| `FEAT-103` | Windows Application Blocking | `Deferred` | Post-v0.1 |
| `FEAT-104` | Android Companion Application (Kotlin) | `Deferred` | Post-v0.1 |
| `FEAT-105` | Cross-Device & Full Offline Synchronization | `Deferred` | Post-v0.1 |
| `FEAT-106` | Automatic Activity Classification & Advanced Analytics | `Deferred` | Post-v0.1 |
