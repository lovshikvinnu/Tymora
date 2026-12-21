# Tymora Core Architecture

> **Status:** Approved Architecture (Milestone 1 & Milestone 2 Stages 1–6 Implemented & Verified; Milestone 3 Stage 0 Accepted 2026-12-20, Stage 3.1 Authorized 2026-12-21 Post-PR `#11` Merge, No M3 Code Implemented Yet)  
> **Sources of Truth:** [ADR Index](../adr/README.md) (`ADR-001` through `ADR-013`; `ADR-005` & `ADR-007` superseded by `ADR-011`/`ADR-012`)

---

## 1. Architectural Style

Tymora uses a **modular monolith** architecture:
- **Backend (`backend/`):** Python `3.12`, FastAPI, synchronous SQLAlchemy 2.x, Alembic, SQLite (`WAL` mode).
- **Frontend (`dashboard/`):** Vite, React, TypeScript, Tailwind CSS communicating via Vite's dev API proxy in development and REST `/api/v1` JSON over HTTP.

See [COMPONENTS.md](COMPONENTS.md) for per-module responsibilities, [DATA_FLOW.md](DATA_FLOW.md) for runtime flows, and [SECURITY.md](SECURITY.md) for security controls.

---

## 2. Dependency Direction & Layering

Dependencies flow strictly downward inside `backend/app/`:

```text
api/v1/ + schemas/  →  services/  →  repositories/  →  models/ + database/
                                  ↘
                                   core/ (cross-cutting settings, security, exceptions, UTC/UUID helpers)
```

- **No business logic in API routes.**
- **No HTTP concepts in services or repositories.**
- **No raw unparameterized SQL or direct ORM mutations outside repository/transaction boundaries.**

---

## 3. Core Engineering Principles

1. **UTC Timestamps:** All persisted and serialized timestamps use timezone-aware UTC.
2. **Integer Seconds:** All durations, balances, caps (`10,800`s), thresholds (`60`s), recovery thresholds (`14,400`s), and expiry windows (`172,800`s) use integer seconds.
3. **UUIDv4 Identifiers:** Primary keys and `Idempotency-Key` headers use UUIDs.
4. **Transactional Integrity & Synchronous SQLite Enforcement:** `Settings` and `build_engine()` accept only synchronous SQLite drivers (`sqlite`, `sqlite+pysqlite`). Database operations and wallet mutations execute atomically (`BEGIN IMMEDIATE` on SQLite write transactions, `PRAGMA foreign_keys = ON` on every runtime connection, `PRAGMA busy_timeout`). During Alembic schema migrations only, `migrations/env.py` disables `PRAGMA foreign_keys` outside the migration transaction for SQLite `batch_alter_table` rebuilds, verifies `PRAGMA foreign_key_check` returns zero rows before commit, and restores/verifies `PRAGMA foreign_keys = ON` before releasing or closing resources.
5. **Non-Mutating `GET` Endpoints:** `GET` queries never modify database state or materialize `expire` ledger entries.
6. **Ledger-Derived Balance & Separate Debt Domain:** Wallet balance is always derived from `credit_lots` (and, in Milestone 3, active `credit_lot_reservations`) reconciled against `wallet_transactions` ([DATABASE.md](../database/DATABASE.md)), never negative (`>= 0`). Explicit extension debt under [ADR-012](../adr/ADR-012-explicit-extension-debt-accounting.md) is tracked in a separate non-expiring debt ledger repaid FIFO by future gross focus rewards before wallet cap clamping.
7. **Server Authority & Self-Reported Provenance:** The server computes all durations, rewards, and balances. Manual v0.1 focus sessions are always recorded as `self_reported` and never represented as independently verified.
8. **Session Mutual Exclusion & Concurrency Safety:** An `active` focus session and an `active` entertainment session can never overlap; enforced atomically in the backend service layer (`HTTP 409` on conflict), while `paused` sessions may coexist until resumed ([ADR-010](../adr/ADR-010-focus-entertainment-mutual-exclusion.md)). Both `start` and `resume` operations must execute the cross-session conflict check and session/segment state change inside the same `BEGIN IMMEDIATE` transaction boundary (`immediate_transaction`) to prevent check-then-act (TOCTOU) races between concurrent requests.
9. **Minimal Dependencies & Reproducibility:** Separate runtime (`requirements.txt`) from dev/test (`requirements-dev.txt`), pin exact versions after Python `3.12` validation, and commit the frontend `package-lock.json` ([ADR-009](../adr/ADR-009-dependency-management-and-lockfiles.md)).

10. **Server-Authoritative Entertainment Leases & Agent Boundary (Milestone 3 Accepted):** Entertainment consumption uses sequential, backend-issued bounded leases (`<= 30s` initially) backed by FIFO lot reservations (`ADR-011`) and enforced on configured Windows desktop apps by a separate least-privilege user-space agent with per-device credentials (`ADR-013`).

---

## 4. Governance & Decisions

All core architectural decisions are documented and accepted in [docs/adr/](../adr/README.md) (`ADR-001` through `ADR-013`; `ADR-005` and `ADR-007` are superseded by `ADR-011`/`ADR-012`). Any future changes require a new ADR.
