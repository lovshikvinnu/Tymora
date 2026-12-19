# Tymora Changelog

All notable user-facing changes to **Tymora** will be documented in this file.

---

## [Unreleased] — v0.1 Development

### Security & Architecture Review Corrections
- Strengthened `TYMORA_DATABASE_URL` validation in `backend/app/core/config.py` using `sqlalchemy.engine.make_url` to reject malformed or driverless URLs while preserving valid SQLite URLs without rewriting.
- Documented the `wallet_transactions` type-specific sign invariant (`earn > 0`, `spend < 0`, `expire < 0`) as a required `FEAT-005` database `CHECK` constraint and service validation.
- Synchronized repository status documentation (`main` set as GitHub default branch, PR `#1` open) and expanded unit test suite to `57` passing tests.
- Hardened `LocalhostSecurityMiddleware` to deny-by-default HTTP method handling: only `GET`, `HEAD`, and `OPTIONS` are treated as safe; all other HTTP methods enforce browser-origin/CSRF or trusted-local-service checks first (`403`) and reject unsupported methods with `405 Method Not Allowed`.
- Added `HEAD` support to `/api/v1/health` and expanded security regression tests (`49` tests total).
- Explicitly documented `BEGIN IMMEDIATE` atomicity and TOCTOU race prevention for future `start` and `resume` mutual exclusion in `ADR-010`, `ARCHITECTURE.md`, and `DATA_FLOW.md`.

### Added
- **Milestone 1 (`FEAT-001` + `FEAT-002`):**
  - Validated Python `3.12.13` environment and pinned backend runtime (`backend/requirements.txt`) and dev/test (`backend/requirements-dev.txt`) dependencies.
  - Implemented backend core (`config`, `time`, `ids`, `logging`, `exceptions`, FastAPI app factory, `/api/v1/health`).
  - Implemented localhost security middleware (`Host`, `Origin`, `Sec-Fetch-Site`, `X-Tymora-Request` CSRF validation, strict CORS allowlist, browser vs local service separation).
  - Implemented synchronous SQLAlchemy 2.x SQLite `WAL` engine (`PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout`, `BEGIN IMMEDIATE` atomic transaction helper), all 10 v0.1 ORM models, and initial Alembic migration (`89e152c6d99e_initial_v0_1_schema`).
  - Added `ADR-010` (Focus & Entertainment Session Mutual Exclusion).
- Initialized Tymora repository structure and complete Documentation-First ecosystem (`docs/`).
