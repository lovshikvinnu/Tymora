# Tymora Current Engineering Handoff

**Handoff Date:** 2026-12-19  
**Current Development Phase:** Tymora `v0.1` — Milestone 1 (`FEAT-001` + `FEAT-002`) PR #1 Review Corrections on `feat/001-backend-foundation` (Awaiting Formal PR Approval)  
**Git Branch:** `feat/001-backend-foundation` (PR #1 open into `main`; do not merge without architecture approval)

---

## 1. Project Overview

Tymora is a personal time-intelligence and productivity reward system built around **Work → Earn → Enjoy**. Users complete manual productive focus sessions to earn entertainment credits into a server-authoritative SQLite ledger wallet and spend them via manually controlled timed entertainment sessions, operated as an independent service inside **Lovshik Hub** (`127.0.0.1:8000`).

---

## 2. Approved Architecture & Current Decisions

All v0.1 decisions are recorded in [docs/adr/](../../adr/README.md) (`ADR-001` through `ADR-010`):
- **[ADR-001](../../adr/ADR-001-modular-monolith-and-server-independence.md):** Modular monolith; independent Lovshik Hub service; host-independent from the monitored Windows laptop.
- **[ADR-002](../../adr/ADR-002-synchronous-sqlalchemy-sqlite-wal.md):** **Python 3.12** baseline; synchronous SQLAlchemy 2.x; SQLite (`WAL`, `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout`); Alembic migrations; transactional `BEGIN IMMEDIATE` writes.
- **[ADR-003](../../adr/ADR-003-ledger-credit-lots-and-fifo-expiry.md):** Ledger wallet (`wallet_transactions`, `credit_lots` with `48h` expiry, `wallet_allocations` FIFO); `1:2` reward above `60s` cumulative active threshold in exact integer seconds; `10,800s` max balance (excess forfeited at grant time); read-only `GET` endpoints; `HTTP 409` on insufficient balance / idempotency mismatch.
- **[ADR-004](../../adr/ADR-004-focus-session-segments-and-recovery-review.md) & [ADR-008](../../adr/ADR-008-interrupted-focus-recovery-and-audit.md):** Single non-terminal focus session; `focus_session_segments`; `needs_review` on restart with open segment or open segment `> 4h` (`14,400s`); `paused` stays `paused` on restart; `adjust_and_complete` (confirmed duration + mandatory `review_note`) and `discard_session` logged in `focus_session_review_audits`.
- **[ADR-005](../../adr/ADR-005-timed-entertainment-sessions.md) & [ADR-007](../../adr/ADR-007-entertainment-overdraft-and-session-lifecycle.md):** Single non-terminal timed entertainment session (`active` or `paused`); `start`, `pause`, `resume`, `stop` via `entertainment_session_segments` (no `cancel` in v0.1); on `stop`, deduct available unexpired balance, close `completed`, record `overdraft_seconds`, never negative balance.
- **[ADR-006](../../adr/ADR-006-localhost-security-and-csrf-protection.md):** Loopback `127.0.0.1:8000`; `Host`, `Origin`, `Sec-Fetch-Site`, `X-Tymora-Request` header, strict CORS allowlist, `403` CSRF rejections; no embedded frontend secrets; browser vs trusted local service separation.
- **[ADR-009](../../adr/ADR-009-dependency-management-and-lockfiles.md):** Separated `backend/requirements.txt` and `backend/requirements-dev.txt` pinned under Python `3.12`; committed frontend `package-lock.json`.
- **[ADR-010](../../adr/ADR-010-focus-entertainment-mutual-exclusion.md):** Mutual exclusion between `active` focus and `active` entertainment sessions enforced atomically inside `BEGIN IMMEDIATE` in the backend service layer for both `start` and `resume` (`HTTP 409`), while `paused` sessions may coexist until resumed.

---

## 3. Completed Work (Milestone 1 + Review Corrections)

- **Python 3.12 Environment:** Created `.venv` via `py -V:Astral/CPython3.12.13 -m venv .venv` (`Python 3.12.13`), installed and verified all packages (`pip check`), and pinned exact versions in `backend/requirements.txt` and `backend/requirements-dev.txt`.
- **Backend Core & Security (`backend/app/core/`, `api/v1/`, `main.py`):** Implemented typed `Settings`, UTC utilities, UUID utilities, UTC logging, JSON error handlers, FastAPI `create_app()` factory, `GET`/`HEAD` `/api/v1/health`, and deny-by-default `LocalhostSecurityMiddleware` (`403` CSRF/Host/Origin/Sec-Fetch-Site, `405` unsupported methods) + `CORSMiddleware`.
- **Database & Schema (`backend/app/database/`, `models/`, `migrations/`):** Implemented synchronous SQLAlchemy 2.x SQLite engine (`WAL`, `foreign_keys = ON`, `busy_timeout = 5000`, `BEGIN IMMEDIATE` via `immediate_transaction()`), all 10 v0.1 ORM models, and initial Alembic migration `89e152c6d99e_initial_v0_1_schema`.
- **Tests:** Created `backend/tests/test_core.py`, `test_security.py`, `test_database.py` (**57 passed, 0 failed**), verified live `uvicorn` `/api/v1/health` response (`200 OK`), and verified Alembic `upgrade`/`check`/`downgrade`.

---

## 4. Pending Work

All domain services, domain endpoints, and dashboard UI remain **Planned** (not started per Milestone 1 boundaries):
1. `FEAT-003`: Focus sessions, segments, restart/>4h recovery review, and `focus_session_review_audits`.
2. `FEAT-004`: Reward engine & versioned policy API.
3. `FEAT-005`: Wallet ledger, credit lots, FIFO expiry, read-only `GET` endpoints, idempotency.
4. `FEAT-006`: Timed entertainment sessions (`start`/`pause`/`resume`/`stop`), overdraft settlement, and mutual exclusion (`ADR-010`).
5. `FEAT-007`: Vite + React + TypeScript + Tailwind dashboard with dev proxy & committed `package-lock.json`.

---

## 5. Relevant File Paths

- Backend Core & Security: [config.py](../../../backend/app/core/config.py) · [time.py](../../../backend/app/core/time.py) · [ids.py](../../../backend/app/core/ids.py) · [logging.py](../../../backend/app/core/logging.py) · [exceptions.py](../../../backend/app/core/exceptions.py) · [security.py](../../../backend/app/core/security.py) · [main.py](../../../backend/app/main.py) · [health.py](../../../backend/app/api/v1/health.py)
- Database & Models: [session.py](../../../backend/app/database/session.py) · [models/__init__.py](../../../backend/app/models/__init__.py) · [alembic.ini](../../../backend/alembic.ini) · [migrations/env.py](../../../backend/migrations/env.py) · [89e152c6d99e_initial_v0_1_schema.py](../../../backend/migrations/versions/89e152c6d99e_initial_v0_1_schema.py)
- Tests & Manifests: [test_core.py](../../../backend/tests/test_core.py) · [test_security.py](../../../backend/tests/test_security.py) · [test_database.py](../../../backend/tests/test_database.py) · [requirements.txt](../../../backend/requirements.txt) · [requirements-dev.txt](../../../backend/requirements-dev.txt)
- Docs: [IMPLEMENTATION_STATUS.md](../../implementation/IMPLEMENTATION_STATUS.md) · [TEST_RESULTS.md](../../testing/TEST_RESULTS.md) · [KNOWN_ISSUES.md](../../testing/KNOWN_ISSUES.md)

---

## 6. Development & Test Commands

```powershell
# Activate Python 3.12 virtual environment
.\.venv\Scripts\Activate.ps1

# Run full automated test suite
cd backend
..\.venv\Scripts\pytest.exe -v

# Run Alembic migration check / upgrade
$env:TYMORA_DATABASE_URL="sqlite:///./data/tymora.db"
..\.venv\Scripts\alembic.exe upgrade head
..\.venv\Scripts\alembic.exe check

# Run FastAPI backend locally (127.0.0.1:8000)
..\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8000 --reload
```

---

## 7. Known Issues

- GitHub repository uses `object-format=sha256`; `origin/main` (`a3cc621`) is pushed and configured as the GitHub default branch, and PR `#1` (`feat/001-backend-foundation` → `main`) is open for review (`GIT-001`).
- Host uses `py -V:Astral/CPython3.12.13` instead of `py -3.12` (`ENV-001`).
- Alembic emits expression-index reflection warnings for `uq_focus_sessions_single_open` and `uq_entertainment_sessions_single_open` (`DB-001`, directly tested in `test_database.py`).
- Starlette emits a deprecation warning for `httpx` vs `httpx2` in `TestClient` (`TEST-001`).
- See [KNOWN_ISSUES.md](../../testing/KNOWN_ISSUES.md) for details.

---

## 8. Next Approved Task

**Await architecture team review of Milestone 1 (`feat/001-backend-foundation`).**  
Recommended next milestone once approved: **Milestone 2 (`FEAT-003` + `FEAT-004`)** — Focus session repositories/services/endpoints (with `focus_session_segments`, restart/>4h `needs_review` recovery & audit, and `ADR-010` mutual exclusion hook) + reward calculation engine & versioned policy endpoints.
