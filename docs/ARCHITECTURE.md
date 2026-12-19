# Tymora Architecture Specification

> **Status:** Approved Architecture Decisions Incorporated (Tymora v0.1)  
> **ADRs:** See [docs/adr/README.md](adr/README.md) for individual Architecture Decision Records.  
> **Scope Rule:** This document describes the approved architecture for Tymora v0.1 and planned future extensions. Future components (Windows agent, browser extension, Android app, full offline sync) are excluded from v0.1 implementation.

---

## 1. Overall System Architecture

Tymora is a personal time-intelligence and productivity reward system built around the core philosophy:

**Work → Earn → Enjoy**

Users complete productive focus sessions to earn entertainment credits into a server-authoritative wallet, and spend those credits via timed entertainment sessions.

Architecturally, Tymora v0.1 is a **modular monolith** consisting of:

1. **Backend Service (`backend/`):** A Python `3.12` + FastAPI REST service bound to `127.0.0.1:8000`, using synchronous SQLAlchemy 2.x, Alembic migrations, and SQLite (`WAL` mode).
2. **Web Dashboard (`dashboard/`):** A Vite + React + TypeScript + Tailwind CSS single-page application communicating with the backend via `/api/v1` (through Vite's development API proxy during local development).

```mermaid
flowchart LR
    subgraph Host["Lovshik Hub Host (Laptop initially; Dedicated Mini PC / Server later)"]
        subgraph Dashboard["Web Dashboard (Vite + React + TypeScript + Tailwind)"]
            UI["SPA UI"]
            PROXY["Vite Dev Proxy (/api -> 127.0.0.1:8000)"]
        end
        subgraph Backend["Tymora Backend (FastAPI, 127.0.0.1:8000)"]
            SEC["Host / Origin / CORS / CSRF Middleware"]
            API["API Layer (api/v1/ + schemas/)"]
            SVC["Service Layer (services/)"]
            REPO["Repository Layer (repositories/)"]
            ORM["Models & DB (models/ + database/)"]
        end
        DB[("SQLite DB (WAL)<br/>tymora.db")]
    end

    subgraph Future["Future Clients (Post-v0.1, Not Implemented)"]
        WIN["Windows Monitoring Agent (Python)"]
        EXT["Chrome/Edge Extension (TypeScript MV3)"]
        AND["Android Companion (Kotlin)"]
    end

    UI --> PROXY -->|REST JSON /api/v1| SEC --> API --> SVC --> REPO --> ORM --> DB
    WIN -.->|Planned| SEC
    EXT -.->|Planned| SEC
    AND -.->|Planned via secure tunnel| SEC
```

---

## 2. Component Responsibilities

The backend enforces strict separation of concerns across layers. Dependencies flow strictly downward (`api` → `services` → `repositories` → `models`/`database`):

| Layer / Directory | Responsibility | Prohibited Actions |
| --- | --- | --- |
| `backend/app/api/v1/` | HTTP routing, query/path/header parsing, dependency injection, mapping domain results to HTTP status codes and response schemas. | Direct SQL queries, ORM manipulation, reward math, wallet state transitions. |
| `backend/app/schemas/` | Pydantic v2 request/response DTOs, structural and boundary validation (e.g., positive integer seconds, valid UUIDs). | Database access, business policy decisions. |
| `backend/app/services/` | Domain logic: single-open focus session state machine (`active`, `paused`, `needs_review`, `completed`, `cancelled`), segment tracking, recovery review, reward math, timed entertainment sessions, ledger-derived balance, earliest-expiring-first lot consumption, expiry materialization on write paths, idempotency enforcement, policy management. | HTTP `Request`/`Response` handling, raw SQL strings, mutating wallet state on `GET`. |
| `backend/app/repositories/` | Synchronous SQLAlchemy 2.x persistence operations for sessions, segments, entertainment sessions, ledger transactions, credit lots, allocations, policies, and idempotency records. | Business rules, HTTP status logic, partial wallet commits outside service transactions. |
| `backend/app/models/` | SQLAlchemy 2.x declarative ORM models, table definitions, foreign keys, check constraints, unique constraints, and indexes. | Business logic or API serialization. |
| `backend/app/database/` | Synchronous SQLAlchemy engine/session factory (`sqlite3`), connection listener setting `PRAGMA journal_mode = WAL`, `PRAGMA foreign_keys = ON`, and `PRAGMA busy_timeout`, plus atomic transaction helpers (`BEGIN IMMEDIATE`). | Domain logic. |
| `backend/app/core/` | Environment settings (`pydantic-settings`), Host/Origin/CSRF security middleware, structured logging, UTC clock helpers, UUID helpers, domain exceptions. | Database queries or route registration. |
| `dashboard/` | Vite + React + TypeScript + Tailwind CSS UI for manual focus sessions, recovery review prompts, timed entertainment sessions, wallet balance/expiry visibility, ledger history, and reward policy configuration. | Client-side authoritative reward calculations, direct balance overrides, or embedded permanent API secrets. |

---

## 3. Backend / Frontend Communication

- **Protocol & Versioning:** Synchronous REST JSON over HTTP under `/api/v1`.
- **Development API Proxy:** In local development, Vite proxies `/api` requests directly to `http://127.0.0.1:8000`, keeping browser requests same-origin with the dev server and avoiding unnecessary cross-origin exposure.
- **Time & Unit Conventions:**
  - All serialized timestamps use **UTC ISO-8601** format (`2026-12-19T09:00:00Z`).
  - All durations, balances, caps, and reward quantities are **integer seconds** (`10800` for 180 min, `172800` for 48 hours, `60` for minimum threshold). The dashboard formats seconds for human display only.
- **Read vs Write Discipline:**
  - `GET` endpoints are strictly read-only and **never** mutate wallet state or write `expire` transactions.
  - Mutating endpoints (`complete`, entertainment session `stop`, etc.) execute atomically and return `HTTP 409` on insufficient balance or idempotency payload mismatches.
- **Client Resilience Architecture (v0.1 Readiness / Post-v0.1 Offline Sync):**
  - Even though full offline synchronization is **not** implemented in v0.1, API contracts use client-supplied `Idempotency-Key` headers, UUID identifiers, and versioned/timestamped policy responses so clients can later cache active policies, tolerate temporary disconnections, and retry safely without duplicating mutations.

---

## 4. Lovshik Hub Integration & Server Independence

Tymora operates as an **independent service** within **Lovshik Hub**:

- **Host Independence:** Tymora's backend architecture must not depend on the monitored Windows laptop. While it runs initially on the owner's laptop, Lovshik Hub may relocate to an always-on mini PC or dedicated server in the future without redesigning Tymora's backend, schema, or API.
- **Isolated Persistence & Lifecycle:** Tymora owns its own SQLite database (`tymora.db`), Alembic migrations, and Python `3.12` environment. No other Lovshik Hub service reads or writes Tymora's database directly.
- **API Boundary:** Any future integration with a Lovshik Hub shell or external clients happens solely over `/api/v1`.

---

## 5. Future Windows, Browser, and Android Integration (Post-v0.1)

Excluded from v0.1 implementation; planned for later releases:

- **Windows Activity Monitoring Agent (Python):** Observes desktop activity/idle state and enforces app blocking once implemented; designed to tolerate temporary disconnections from the Tymora server, cache active policies, and synchronize events eventually.
- **Chrome/Edge Browser Extension (TypeScript, Manifest V3):** Tracks browser domain usage and enforces website blocking when credits reach zero.
- **Android Companion Application (Kotlin):** Tracks mobile usage and displays wallet state, syncing over an authenticated encrypted channel when cross-device sync is designed.

**Self-Reported Provenance:** Manual focus sessions in v0.1 (including offline activities such as reading or exercise) are always tagged `is_self_reported = true` and `verification_status = "self_reported"` and are never represented as independently verified.

---

## 6. Security Boundaries

1. **Loopback-Only Binding:** Backend binds strictly to `127.0.0.1:8000` and is never exposed publicly (`0.0.0.0` is prohibited).
2. **Host & Origin Validation:** Middleware validates incoming `Host` headers (defending against DNS rebinding) and validates `Origin` / `Referer` headers on requests.
3. **Restricted CORS:** CORS allows only explicit local dashboard origins and never uses wildcard (`*`) with credentials.
4. **CSRF Protection:** State-changing endpoints (`POST`, `PUT`, `PATCH`, `DELETE`) are protected against cross-site request forgery without embedding permanent API secrets in frontend bundles.
5. **No Embedded Frontend Secrets:** Permanent API keys or secrets must never be bundled into `dashboard/` client code.
6. **Server-Authoritative Time & Wallet:** All elapsed durations, expiry checks, reward math, and balance deductions use server UTC time inside atomic database transactions.
7. **Config Hygiene:** Environment variables are loaded via `.env` (gitignored); `.env.example` contains placeholders only.

---

## 7. Core Design Principles

- **Modular Monolith** with strict downward dependencies.
- **Python 3.12 Baseline** with minimal, necessary dependencies (`fastapi`, synchronous `sqlalchemy>=2.0`, `alembic`, `uvicorn`, `pydantic-settings`).
- **UTC Timestamps** and **UUIDv4 Identifiers** everywhere.
- **Integer Seconds** for all time and credit calculations (no floating-point drift).
- **Atomic Wallet Transactions** (`BEGIN IMMEDIATE` on SQLite `WAL` mode, foreign keys enabled, busy timeout configured).
- **Ledger-Derived Balance** backed by `credit_lots` and `wallet_allocations`, with strict read-only `GET` endpoints.
- **Single Non-Terminal Focus Session** with explicit `focus_session_segments` and recovery review for interrupted sessions.
- **Timed Entertainment Sessions** as the manually controlled v0.1 spending model.

---

## 8. Remaining Unresolved Decisions

The core architecture decisions are now finalized. Only the following implementation-edge details remain for confirmation before coding v0.1:

1. **Interrupted Focus Session Triggers & Recovery Actions:** Confirm exact triggers that transition an `active` session into `needs_review` (e.g., server startup recovery finding an `active` session left open across a restart, or elapsed segment duration exceeding a configurable threshold such as 4 hours) and what review actions are permitted (`confirm_capped`, `adjust_duration`, `cancel`).
2. **Timed Entertainment Session Overdraft & Pause Semantics:**
   - If a running entertainment session is stopped after consuming *more* seconds than the current wallet balance (e.g., balance was `1,200s` and elapsed time reached `1,800s`), should stopping clamp deduction to available balance (`1,200s`, leaving `0` balance and recording unrecovered excess) rather than failing with `409` (which would trap the session open)?
   - Should entertainment sessions also enforce a single non-terminal session at a time, and support `pause`/`resume` or strictly `start`/`stop`/`cancel`?
3. **Specific CSRF Mechanism:** Confirm the exact CSRF enforcement pattern for state-changing endpoints in v0.1 (e.g., strict `Origin` + `Sec-Fetch-Site: same-origin` validation with a required custom header such as `X-Tymora-Client` vs double-submit CSRF cookie/header token).
4. **Dependency Packaging & Pinning:** Confirm whether to split `requirements.txt` and `requirements-dev.txt` (or use `pyproject.toml`) and pin exact versions under Python 3.12.
