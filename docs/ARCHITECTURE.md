# Tymora Architecture Specification

> **Status:** Initialization & Architecture Review (Tymora v0.1)  
> **Scope Rule:** This document describes the approved architecture for Tymora v0.1 and planned future extensions. Future components (Windows agent, browser extension, Android app) are explicitly out of scope for v0.1 implementation.

---

## 1. Overall System Architecture

Tymora is a personal time-intelligence and productivity reward system built around the core philosophy:

**Work → Earn → Enjoy**

Users complete productive focus sessions to earn entertainment credits into a server-authoritative wallet, and spend those credits on entertainment.

Architecturally, Tymora v0.1 is a **modular monolith** consisting of:

1. **Backend Service (`backend/`)**: A Python + FastAPI REST service bound to `127.0.0.1:8000`, backed by SQLAlchemy 2.x, Alembic migrations, and SQLite.
2. **Web Dashboard (`dashboard/`)**: A React + TypeScript + Tailwind CSS single-page application communicating exclusively with the backend via `/api/v1`.

```mermaid
flowchart LR
    subgraph Localhost["Owner Laptop (127.0.0.1 / Lovshik Hub)"]
        UI["Web Dashboard<br/>(React + TypeScript + Tailwind)"]
        subgraph Backend["Tymora Backend (FastAPI, 127.0.0.1:8000)"]
            API["API Layer<br/>api/v1/ + schemas/"]
            SVC["Service Layer<br/>services/"]
            REPO["Repository Layer<br/>repositories/"]
            ORM["Models & DB<br/>models/ + database/"]
        end
        DB[("SQLite DB<br/>(tymora.db)")]
    end

    subgraph Future["Future Clients (Post-v0.1, Not Implemented)"]
        WIN["Windows Monitoring Agent<br/>(Python)"]
        EXT["Chrome/Edge Extension<br/>(TypeScript MV3)"]
        AND["Android Companion<br/>(Kotlin)"]
    end

    UI -->|REST JSON /api/v1| API
    API --> SVC --> REPO --> ORM --> DB
    WIN -.->|Planned| API
    EXT -.->|Planned| API
    AND -.->|Planned via secure tunnel| API
```

---

## 2. Component Responsibilities

The backend enforces strict separation of concerns across layers. Dependencies flow strictly downward (`api` → `services` → `repositories` → `models`/`database`):

| Layer / Directory | Responsibility | Prohibited Actions |
| --- | --- | --- |
| `backend/app/api/v1/` | HTTP routing, query/path/header parsing, dependency injection, mapping domain results to HTTP status codes and response schemas. | Direct SQL queries, ORM manipulation, reward math, wallet state transitions. |
| `backend/app/schemas/` | Pydantic v2 request/response DTOs, structural and boundary validation (e.g., positive integer seconds, valid UUIDs). | Database access, business policy decisions. |
| `backend/app/services/` | Core domain logic: focus session state machine (`start`, `pause`, `resume`, `complete`, `cancel`), reward calculation, wallet balance derivation, earliest-expiring-first spending, expiry processing, idempotency enforcement, policy management. | HTTP concerns (`Request`/`Response` objects), raw SQL strings. |
| `backend/app/repositories/` | Persistence operations via SQLAlchemy 2.x `Session`: querying and persisting sessions, ledger transactions, credit lots, allocations, policies, and idempotency records. | Business rules, HTTP status logic, committing independent partial wallet mutations outside service transaction boundaries. |
| `backend/app/models/` | SQLAlchemy 2.x declarative ORM models, table definitions, foreign keys, unique constraints, and indexes. | Business logic or API serialization. |
| `backend/app/database/` | SQLAlchemy engine creation, session factory, SQLite connection pragmas (e.g., `PRAGMA foreign_keys=ON`), transaction context management. | Domain logic. |
| `backend/app/core/` | Environment-based settings (`pydantic-settings`), structured logging, UTC clock helpers, UUID helpers, domain exception types. | Database queries or route registration. |
| `dashboard/` | User-facing UI for starting/managing manual focus sessions, viewing wallet balance/expiry, spending credits, viewing transaction history, and configuring reward policy. | Client-side authoritative reward calculations or direct balance edits. |

---

## 3. Backend / Frontend Communication

- **Protocol & Versioning:** Synchronous REST JSON over HTTP under `/api/v1`.
- **Origin & CORS:** The backend binds exclusively to `127.0.0.1:8000`. During local development, CORS will allow only explicit local dashboard origins (e.g., `http://127.0.0.1:5173`, `http://localhost:5173`) configured via `TYMORA_CORS_ORIGINS`.
- **Time & Unit Conventions:**
  - All timestamps serialized in JSON use **UTC ISO-8601** format (`2026-12-19T09:00:00Z`).
  - All durations, balances, caps, and reward quantities are transmitted as **integer seconds** (never floats or decimal minutes). The dashboard formats seconds into minutes/hours purely for display.
- **Server Authority:** The dashboard sends intent (`start`, `pause`, `resume`, `complete`, `cancel`, `spend`), never calculated rewards or resulting balances.
- **Idempotency:** Reward-generating (`complete`) and spending (`spend`) requests carry a client-generated UUID `Idempotency-Key` header so network retries or accidental double-clicks do not double-credit or double-debit the wallet.

---

## 4. Future Windows, Browser, and Android Integration (Post-v0.1)

The following components are **excluded from v0.1** and will be designed in detail when their respective milestones begin:

- **Windows Activity Monitoring Agent (Python):**
  - Local daemon observing foreground applications and idle time.
  - Reports verified desktop activity events to `/api/v1` and, in later phases, enforces blocking when entertainment credits reach zero.
- **Chrome/Edge Browser Extension (TypeScript, Manifest V3):**
  - Tracks active browser tab domains for productive vs entertainment classification.
  - Queries wallet state and enforces site blocking when entertainment credits are depleted.
- **Android Companion Application (Kotlin):**
  - Tracks mobile app usage and displays wallet balance.
  - Requires cross-device synchronization, secure authentication, and an encrypted transport layer (never exposing raw `127.0.0.1:8000` directly to the public internet).

**Self-Reported vs Verified Provenance:** Manual offline sessions in v0.1 (e.g., reading a physical book, exercising) are explicitly tagged as **self-reported** (`is_self_reported = true`, `verification_status = "self_reported"`). Future automated agents will introduce verified provenance separately so self-reported data is never misrepresented as independently verified.

---

## 5. Lovshik Hub Integration

Tymora operates as an **independent service** within **Lovshik Hub** (currently hosted on the owner's laptop):

- **Isolated Persistence:** Tymora maintains its own SQLite database file (`tymora.db`) and Alembic migration history. No other Lovshik Hub service reads or writes Tymora's database directly.
- **Isolated API & Lifecycle:** Tymora runs as its own process/service on `127.0.0.1:8000` with its own dependency environment and release cadence.
- **Inter-Service Integration (Future):** If Lovshik Hub surfaces Tymora status in a shared hub shell, integration must occur strictly through Tymora's versioned `/api/v1` HTTP interface.

---

## 6. Security Boundaries

1. **No Public Exposure:** The backend binds strictly to `127.0.0.1:8000`. It must not bind to `0.0.0.0` or be exposed to the public internet.
2. **Server-Authoritative Wallet:** All wallet balance calculations, caps, expiry enforcement, and deductions execute inside database transactions on the server.
3. **Server-Authoritative Clock:** Session duration accumulation and credit expiry timestamps use server UTC time (`datetime.now(timezone.utc)`), never client-supplied clocks.
4. **Secrets & Config Hygiene:** Configuration is loaded from environment variables / local `.env` files. `.env` and SQLite `.db` files are gitignored and never committed.
5. **Local Browser Threat Surface:** Even when bound to `127.0.0.1`, local APIs can be targeted by malicious web pages via CSRF or DNS rebinding if unprotected. Mitigation strategy (CORS + `Content-Type: application/json` + optional local API token / `Host` validation) is flagged in Section 8.

---

## 7. Core Design Principles

- **Modular Monolith:** Single deployable backend with clean internal module boundaries; no microservices overhead.
- **UTC Everywhere:** All internal and persisted timestamps are timezone-aware UTC.
- **Integer Seconds:** All time durations, rewards, balances, caps, and expiry calculations use integer seconds to eliminate floating-point rounding drift.
- **UUID Identifiers:** Primary keys and idempotency keys use UUIDs (UUIDv4).
- **Transactional Integrity:** Every wallet mutation (earn, spend, expire) executes atomically inside a single database transaction.
- **Ledger-Derived Balance:** Wallet balance is derived from the immutable transaction ledger and reconciled credit lots, never stored as an unverified mutable counter.
- **Idempotency:** Reward generation and credit spending enforce idempotency keys.
- **Testability:** Critical domain rules (state transitions, reward math, cap clamping, earliest-expiring-first spending, expiry, idempotency) must be covered by automated tests before release.

---

## 8. Pending Architecture Decisions

The following architectural questions require review and approval by the project owner and architecture team before v0.1 implementation begins:

1. **Local API Authentication (`127.0.0.1`):** Should v0.1 endpoints on `127.0.0.1:8000` run without authentication (relying on localhost + strict CORS), or require a local bearer token (`TYMORA_API_TOKEN`) to defend against localhost CSRF / DNS rebinding from untrusted browser tabs?
2. **Sync vs Async SQLAlchemy:** Should the FastAPI backend use synchronous SQLAlchemy (`sqlite3` driver + `def` endpoints run in FastAPI's threadpool) or async SQLAlchemy (`aiosqlite` + `async def` endpoints)? Synchronous SQLAlchemy avoids async SQLite locking/greenlet complexity for a single-user local service.
3. **Python Runtime & Dependency Management:** The current host environment runs Python `3.14.5`. Should we target/pin a specific Python baseline (e.g., 3.12+ vs 3.14), split `requirements.txt` and `requirements-dev.txt` (or adopt `pyproject.toml`), and pin exact dependency versions after installation?
4. **Spend Interaction Model in v0.1:** When a user spends entertainment credits in v0.1, is spending an **instantaneous debit** (e.g., "Spend 30 minutes for YouTube"), a **timed entertainment session** (start/stop consuming credits in real time), or both?
5. **Concurrent Focus Sessions:** May a user have only **one** active/paused focus session at a time, or multiple concurrent sessions?
6. **Stale / System-Sleep Session Handling:** If the owner's laptop sleeps while a manual focus session is `active`, elapsed wall-clock time on resume/complete could accidentally include hours of sleep. Should v0.1 enforce a maximum single-session duration cap, require periodic dashboard heartbeats, or allow manual duration adjustment/capping on completion?
7. **Frontend Tooling Choices:** Confirm Vite as the build tool for `dashboard/` (React + TypeScript + Tailwind CSS), Tailwind version (v3 vs v4), and whether a dev proxy (`/api/v1` → `127.0.0.1:8000`) or direct CORS requests will be used.
