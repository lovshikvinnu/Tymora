# Tymora Core Architecture

> **Status:** Approved Architecture (v0.1 Design Stage — Not Yet Implemented)  
> **Sources of Truth:** [ADR Index](../decisions/ADR/README.md) · [Pending Decisions](../decisions/PENDING_DECISIONS.md)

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
2. **Integer Seconds:** All durations, balances, caps (`10,800`s), thresholds (`60`s), and expiry windows (`172,800`s) use integer seconds.
3. **UUIDv4 Identifiers:** Primary keys and `Idempotency-Key` headers use UUIDs.
4. **Transactional Integrity:** Database operations and wallet mutations execute atomically (`BEGIN IMMEDIATE` on SQLite write transactions, `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout`).
5. **Non-Mutating `GET` Endpoints:** `GET` queries never modify database state or materialize `expire` ledger entries.
6. **Ledger-Derived Balance:** Wallet balance is always derived from `credit_lots` and reconciled `wallet_transactions` ([DATABASE.md](../database/DATABASE.md)).
7. **Server Authority & Self-Reported Provenance:** The server computes all durations, rewards, and balances. Manual v0.1 focus sessions are always recorded as `self_reported` and never represented as independently verified.
8. **Minimal Dependencies:** Avoid unnecessary packages in both backend and frontend.

---

## 4. Governance & Decisions

- **Approved Decisions:** Documented in [docs/decisions/ADR/](../decisions/ADR/README.md) (`ADR-001` through `ADR-006`).
- **Unresolved Edge Decisions:** Tracked separately in [docs/decisions/PENDING_DECISIONS.md](../decisions/PENDING_DECISIONS.md).
