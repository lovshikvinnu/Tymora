# Tymora Component Responsibilities

> **Related:** [ARCHITECTURE.md](ARCHITECTURE.md) · [SYSTEM_OVERVIEW.md](SYSTEM_OVERVIEW.md)

---

## 1. Backend Components (`backend/app/`)

| Component | Responsibility | Must NOT Do |
| --- | --- | --- |
| `api/v1/` | FastAPI routers for `/api/v1` endpoints (`health`, `policy`, `sessions`, `wallet`, `extensions`, `debt`), dependency wiring, mapping service results/domain exceptions to HTTP status codes (`200`, `201`, `400`, `403`, `404`, `409`, `422`). | Implement reward/debt math, mutate balances directly, issue direct ORM queries. |
| `schemas/` | Pydantic v2 request/response models and structural input validation (`StrictInt`, `extra="forbid"`, UUIDv4 validation, `FocusSessionRewardOutcomeResponse` `Q5` debt fields, extension/debt schemas). | Access the database or enforce cross-entity state transitions. |
| `services/` | Domain orchestration: startup default `RewardPolicy` (`policy_service`) & `EntertainmentPolicy` (`entertainment_policy_service`), reusable transaction-scoped 7-day idempotency (`idempotency_service`), pure reward calculation (`reward_service`), wallet earn/expiry/FIFO reservation/read services (`wallet_service`), extension quote/confirm/internal lease accounting/FIFO repayment planning/read services (`debt_service`), focus session lifecycle/recovery/atomic settlement (`focus_service`), plus (planned Stage 3.3) controlled entertainment HTTP lifecycle & device auth. | Inspect FastAPI `Request`/`Response` internals; mutate DB state during `GET` operations; independently commit caller-owned write transactions. |
| `repositories/` | Synchronous SQLAlchemy 2.x flush-only data-access queries (`policy_repository`, `idempotency_repository`, `wallet_repository`, `focus_repository`, `debt_repository`, and planned Stage 3.3 repositories). | Decide business rules or manage independent commits outside the service unit-of-work transaction. |
| `models/` | SQLAlchemy 2.x declarative ORM models, `CHECK` constraints, foreign keys, partial unique indexes, and indexes ([DATABASE.md](../database/DATABASE.md)). | Contain domain logic or HTTP serialization. |
| `database/` | Synchronous SQLAlchemy `Engine` (`sqlite3`), `sessionmaker`, connection hooks (`WAL`, `foreign_keys=ON`, `busy_timeout`), `BEGIN IMMEDIATE` helpers (`session.py`), and FastAPI `app.state` dependencies (`dependencies.py`). | Contain domain rules or auto-commit sessions on request teardown. |
| `core/` | Environment settings (`pydantic-settings`), Host/Origin/Sec-Fetch-Site/CSRF (`X-Tymora-Request`)/CORS security middleware, structured logging, UTC clock & UUID utilities, domain exception hierarchy. | Execute SQL queries or register domain routes. |

---

## 2. Frontend Component (`dashboard/`)

- **Stack:** Vite, React, TypeScript, Tailwind CSS (minimal dependencies; `package-lock.json` committed).
- **Responsibilities:**
  - Start, pause, resume, complete, and cancel the active manual focus session.
  - Surface recovery review UI (`adjust_and_complete` with mandatory review note, or `discard_session`) when a session is in `needs_review`.
  - Start, pause, resume, and stop the active controlled entertainment session (showing bounded lease status, explicit extension quote/confirmation flow when normal credit reaches zero, and configured desktop app targets per `ADR-011`–`ADR-013`).
  - Attach `X-Tymora-Request` header on state-changing requests and route `/api` traffic through Vite's dev proxy during local development.
  - Display live read-only wallet balance (spendable vs reserved), cap status, expiring credit lots, ledger transaction history, outstanding debt/repayment history, and reward policy configuration.
- **Must NOT Do:** Compute authoritative balances/rewards, store permanent API secrets or agent device credentials in bundles, or bypass server UTC timestamps.

---

## 3. Windows Enforcement Agent & Future Deferred Components

- **Milestone 3 Stage 3.4 (Accepted `ADR-013`, Planned — Not Implemented):**
  - **Windows Enforcement Agent (`FEAT-103`):** Separate least-privilege user-space Windows process enforcing only user-configured desktop applications via per-device credentials and short-lived server-authoritative leases (`ADR-011`, `ADR-013`). Does not collect private content.
- **Post-Milestone 3 Deferred Components (`v0.2`–`v1.0`):**
  - Documented in [ROADMAP.md](../planning/ROADMAP.md): read-only Windows activity telemetry (`FEAT-101`), Chrome/Edge MV3 browser telemetry (`FEAT-102`), website/browser blocking (`FEAT-106`), and Android companion (`FEAT-104`).
