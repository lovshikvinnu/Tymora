# Tymora Component Responsibilities

> **Related:** [ARCHITECTURE.md](ARCHITECTURE.md) · [SYSTEM_OVERVIEW.md](SYSTEM_OVERVIEW.md)

---

## 1. Backend Components (`backend/app/`)

| Component | Responsibility | Must NOT Do |
| --- | --- | --- |
| `api/v1/` | FastAPI routers for `/api/v1` endpoints, dependency wiring, mapping service results/domain exceptions to HTTP status codes (`200`, `201`, `400`, `403`, `404`, `409`, `422`). | Implement reward math, mutate wallet balances, issue direct ORM queries. |
| `schemas/` | Pydantic v2 request/response models and structural input validation (positive integers, mandatory review notes, string bounds, UUIDs). | Access the database or enforce cross-entity state transitions. |
| `services/` | Domain orchestration: single-open focus session state machine (`active`, `paused`, `needs_review`, `completed`, `cancelled`), `focus_session_segments`, recovery detection (restart / >4h) & audited review, reward calculation (`>= 60s` threshold, `1:2` exact active seconds, `10,800s` cap clamping), single-open timed entertainment sessions (`start`, `pause`, `resume`, `stop` without `cancel`), `entertainment_session_segments`, non-negative overdraft settlement (`overdraft_seconds`), ledger-derived balance, FIFO expiry allocation, write-path expiry materialization, idempotency, policy versioning. | Inspect FastAPI `Request`/`Response` internals; mutate DB state during `GET` operations. |
| `repositories/` | Synchronous SQLAlchemy 2.x data-access queries for focus/entertainment sessions, segments, review audits, transactions, credit lots, allocations, policies, and idempotency records. | Decide business rules or manage independent commits outside the service unit-of-work transaction. |
| `models/` | SQLAlchemy 2.x declarative ORM models, `CHECK` constraints, foreign keys, partial unique indexes, and indexes ([DATABASE.md](../database/DATABASE.md)). | Contain domain logic or HTTP serialization. |
| `database/` | Synchronous SQLAlchemy `Engine` (`sqlite3`), `sessionmaker`, connection event hooks (`WAL`, `foreign_keys=ON`, `busy_timeout`), and `BEGIN IMMEDIATE` write transaction context helpers. | Contain domain rules. |
| `core/` | Environment settings (`pydantic-settings`), Host/Origin/Sec-Fetch-Site/CSRF (`X-Tymora-Request`)/CORS security middleware, structured logging, UTC clock & UUID utilities, domain exception hierarchy. | Execute SQL queries or register domain routes. |

---

## 2. Frontend Component (`dashboard/`)

- **Stack:** Vite, React, TypeScript, Tailwind CSS (minimal dependencies; `package-lock.json` committed).
- **Responsibilities:**
  - Start, pause, resume, complete, and cancel the active manual focus session.
  - Surface recovery review UI (`adjust_and_complete` with mandatory review note, or `discard_session`) when a session is in `needs_review`.
  - Start, pause, resume, and stop the active timed entertainment session (displaying overdraft notice if elapsed exceeds balance on stop).
  - Attach `X-Tymora-Request` header on state-changing requests and route `/api` traffic through Vite's dev proxy during local development.
  - Display live read-only wallet balance, cap status, expiring credit lots, ledger transaction history, and reward policy configuration.
- **Must NOT Do:** Compute authoritative balances/rewards, store permanent API secrets in bundles, or bypass server UTC timestamps.

---

## 3. Future Components (Post-v0.1 — Deferred)

Explicitly out of v0.1 scope; documented in [ROADMAP.md](../planning/ROADMAP.md):
- **Windows Activity Monitoring Agent (Python):** Automated app/idle tracking and desktop blocking (trusted local/device client).
- **Chrome/Edge Browser Extension (TypeScript MV3):** Browser domain tracking and site blocking.
- **Android Companion Application (Kotlin):** Mobile usage tracking and cross-device sync.
