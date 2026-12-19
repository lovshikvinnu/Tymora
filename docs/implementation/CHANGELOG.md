# Tymora Changelog

All notable user-facing changes to **Tymora** will be documented in this file.

---

## [Unreleased] — v0.1 Development

### Added & Hardened (Milestone 2 Stage 1)
- Restricted `Settings.validate_database_url` and `build_engine()` strictly to synchronous SQLite drivers (`sqlite`, `sqlite+pysqlite`), rejecting asynchronous drivers (`sqlite+aiosqlite`) and non-SQLite backends in v0.1.
- Added `ck_wallet_transactions_sign` to `WalletTransaction` (`earn > 0`, `spend < 0`, `expire < 0`) via new Alembic migration `0002_wallet_tx_sign_invariant` with pre-rebuild historical data validation (never modifying/deleting legacy rows) and an explicit online-only guard (`context.is_offline_mode()` raises a clear `RuntimeError` during `--sql` offline generation so preflight validation is never bypassed).
- Updated `backend/migrations/env.py` with a migration-specific SQLite foreign-key lifecycle (`PRAGMA foreign_keys = OFF` outside transaction via `driver_connection`, `PRAGMA foreign_key_check` before commit, restoration/verification of `PRAGMA foreign_keys = ON` after commit/rollback, and connection invalidation + engine disposal if restoration fails), preserving `PRAGMA foreign_keys = ON` for all normal runtime connections.
- Removed `delete-orphan` cascade from `FocusSession.review_audits` to reinforce application-level append-only audit preservation alongside FK parent-deletion blocking.
- Expanded backend automated test suite to `71` passing tests (`test_core.py`, `test_database.py`, `test_security.py`).

### Security & Architecture Review Corrections (Milestone 1)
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
