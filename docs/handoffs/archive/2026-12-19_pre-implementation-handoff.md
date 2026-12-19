# Tymora Current Engineering Handoff

**Handoff Date:** 2026-12-19  
**Current Development Phase:** Tymora `v0.1` — Final Architecture Decisions & Documentation Governance Complete (Pre-Implementation)  
**Git Branch:** `main`

---

## 1. Project Overview

Tymora is a personal time-intelligence and productivity reward system built around **Work → Earn → Enjoy**. Users complete manual productive focus sessions to earn entertainment credits into a server-authoritative SQLite ledger wallet and spend them via manually controlled timed entertainment sessions, all operated as an independent service inside **Lovshik Hub** (`127.0.0.1:8000`).

---

## 2. Approved Architecture & Current Decisions

All v0.1 architectural decisions are finalized and recorded in [docs/adr/](../../adr/README.md):
- **[ADR-001](../../adr/ADR-001-modular-monolith-and-server-independence.md):** Modular monolith; independent Lovshik Hub service; host-independent from the monitored Windows laptop; resilient client readiness (full offline sync post-v0.1).
- **[ADR-002](../../adr/ADR-002-synchronous-sqlalchemy-sqlite-wal.md):** **Python 3.12** baseline; synchronous SQLAlchemy 2.x; SQLite (`WAL`, `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout`); Alembic migrations; transactional `BEGIN IMMEDIATE` writes.
- **[ADR-003](../../adr/ADR-003-ledger-credit-lots-and-fifo-expiry.md):** Ledger wallet (`wallet_transactions`, `credit_lots` with `48h` expiry, `wallet_allocations` FIFO); `1:2` reward above `60s` cumulative active threshold in exact integer seconds; `10,800s` max balance (excess forfeited at grant time); read-only `GET` endpoints; `HTTP 409` on insufficient balance / idempotency mismatch.
- **[ADR-004](../../adr/ADR-004-focus-session-segments-and-recovery-review.md) & [ADR-008](../../adr/ADR-008-interrupted-focus-recovery-and-audit.md):** Single non-terminal focus session; `focus_session_segments`; paused periods earn nothing; `needs_review` triggered on server restart with open segment or open segment `> 4h` (`14,400s`); `paused` stays `paused` across restarts; `adjust_and_complete` (explicit confirmed duration + mandatory `review_note`) and `discard_session`, both recorded in `focus_session_review_audits`.
- **[ADR-005](../../adr/ADR-005-timed-entertainment-sessions.md) & [ADR-007](../../adr/ADR-007-entertainment-overdraft-and-session-lifecycle.md):** Single non-terminal timed entertainment session (`active` or `paused`); `start`, `pause`, `resume`, `stop` via `entertainment_session_segments` (no `cancel` in v0.1); on `stop`, deduct available unexpired balance, close `completed`, record `overdraft_seconds`, never allow negative balance or leave session trapped open.
- **[ADR-006](../../adr/ADR-006-localhost-security-and-csrf-protection.md):** Loopback `127.0.0.1:8000`; `Host`, `Origin`, `Sec-Fetch-Site`, `X-Tymora-Request` custom header, strict CORS allowlist, `403` CSRF rejections; no embedded frontend secrets; explicit distinction between browser requests and future trusted local service requests.
- **[ADR-009](../../adr/ADR-009-dependency-management-and-lockfiles.md):** Separate `backend/requirements.txt` (runtime) and `backend/requirements-dev.txt` (dev/test), pinned under Python `3.12`; committed frontend `package-lock.json` with minimal dependencies.

---

## 3. Completed Work

- Repository layout scaffolded (`backend/`, `dashboard/`, `docs/`, `.env.example`, `.gitignore`).
- Runtime and dev/test requirements split (`backend/requirements.txt`, `backend/requirements-dev.txt`).
- Minimal FastAPI initialization stub created (`backend/app/main.py` exposing `GET /api/v1/health`).
- Full Documentation & Knowledge Management ecosystem established (`README.md`, `docs/README.md`, `architecture/`, `planning/`, `engineering/`, `api/`, `database/`, `adr/`, `handoffs/`, `implementation/`, `testing/`).
- No product features implemented yet; no packages installed yet.

---

## 4. Pending Work

All v0.1 product features (`FEAT-001` through `FEAT-007` in [FEATURE_BACKLOG.md](../../planning/FEATURE_BACKLOG.md)) remain **Planned** and await architecture approval to begin implementation:
1. `FEAT-001`: Python 3.12 venv + pinned deps, SQLite WAL engine, ORM models, initial Alembic migration.
2. `FEAT-002`: Host/Origin/Sec-Fetch-Site/`X-Tymora-Request`/CORS security middleware.
3. `FEAT-003`: Focus sessions, segments, restart/>4h recovery review, and `focus_session_review_audits`.
4. `FEAT-004`: Reward engine & versioned policy API.
5. `FEAT-005`: Wallet ledger, credit lots, FIFO expiry, read-only `GET` endpoints, idempotency.
6. `FEAT-006`: Timed entertainment sessions (`start`/`pause`/`resume`/`stop`) + overdraft settlement.
7. `FEAT-007`: Vite + React + TypeScript + Tailwind dashboard with dev proxy & committed `package-lock.json`.

---

## 5. Relevant File Paths

- Documentation Hub: [docs/README.md](../../README.md)
- Architecture & Security: [docs/architecture/ARCHITECTURE.md](../../architecture/ARCHITECTURE.md) · [SECURITY.md](../../architecture/SECURITY.md) · [DATA_FLOW.md](../../architecture/DATA_FLOW.md)
- Contracts: [docs/api/API_SPEC.md](../../api/API_SPEC.md) · [docs/database/DATABASE.md](../../database/DATABASE.md)
- Decisions: [docs/adr/README.md](../../adr/README.md)
- Planning & Status: [docs/planning/FEATURE_BACKLOG.md](../../planning/FEATURE_BACKLOG.md) · [ROADMAP.md](../../planning/ROADMAP.md) · [IMPLEMENTATION_STATUS.md](../../implementation/IMPLEMENTATION_STATUS.md)
- Engineering & Testing: [DEVELOPMENT_SETUP.md](../../engineering/DEVELOPMENT_SETUP.md) · [CODING_STANDARDS.md](../../engineering/CODING_STANDARDS.md) · [TEST_PLAN.md](../../testing/TEST_PLAN.md) · [TEST_RESULTS.md](../../testing/TEST_RESULTS.md)
- Code & Dependency Manifests: [backend/app/main.py](../../../backend/app/main.py) · [backend/requirements.txt](../../../backend/requirements.txt) · [backend/requirements-dev.txt](../../../backend/requirements-dev.txt) · [.env.example](../../../.env.example)

---

## 6. Development & Test Commands

```powershell
# Setup (Python 3.12 baseline)
Copy-Item .env.example .env
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r backend\requirements-dev.txt

# Run backend skeleton
cd backend
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload

# Run tests (once test suites are implemented)
cd backend
pytest
```

- **Tests Executed So Far:** None ([TEST_RESULTS.md](../../testing/TEST_RESULTS.md)).

---

## 7. Known Issues

- Host machine has `Python 3.14.5` globally; must explicitly use **Python `3.12`** for `.venv` and pin `requirements.txt` / `requirements-dev.txt` after validating in Python `3.12` ([KNOWN_ISSUES.md](../../testing/KNOWN_ISSUES.md)).
- `backend/app/main.py` is only a `/api/v1/health` stub and `dashboard/` contains only `.gitkeep`.

---

## 8. Next Approved Task

**Awaiting final architecture approval on this documentation set.** Once approved, the recommended first implementation milestone is **Milestone 1 (`FEAT-001` + `FEAT-002`)**: validate Python `3.12` dependencies & pin `requirements*.txt`, build the SQLite WAL + Alembic database foundation, and implement the localhost security/CSRF middleware with automated tests.
