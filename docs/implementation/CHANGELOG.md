# Tymora Changelog

All notable user-facing changes to **Tymora** will be documented in this file.

---

## [Unreleased] — v0.1 Development

### Added & Hardened (Milestone 2 Stage 3 — Including PR #4 Review Corrections)
- Added `parse_uuidv4()` in `backend/app/core/ids.py` (reused by `idempotency_service` and `wallet_service`) and enforced UUIDv4 validation on `focus_session_id` and `policy_id` in `earn_credits_in_tx()` prior to database access (`422 VALIDATION_ERROR`).
- Updated permanent ledger-only replay contract on `EarnCreditsResult` so replays after 7-day cache expiry preserve `credited_seconds` from `wallet_transactions` while returning `requested_reward_seconds = None` and `forfeited_seconds = None`.
- Removed the redundant `status` field from `CreditLotResponse` in `backend/app/schemas/wallet.py` to match the approved `GET /api/v1/wallet` contract.
- Implemented `backend/app/repositories/wallet_repository.py` for non-committing `WalletTransaction`, `CreditLot`, and `WalletAllocation` persistence, deterministic sorting, balance aggregation, and ledger reconciliation queries.
- Implemented `backend/app/services/wallet_service.py` with atomic `materialize_expired_lots` (writing negative `expire` transactions at `lot.expires_at` and positive `WalletAllocation` rows at materialization time, and marking zero-remaining overdue lots expired without zero-value rows) and `earn_credits` / `earn_credits_in_tx` (verifying `focus_session.policy_id == policy_id`, enforcing permanent positive-earning idempotency after 7-day cache pruning, enforcing `max_balance_seconds` cap clamping, omitting ledger/lot inserts on zero-credit earnings, and selectively translating duplicate earning `IntegrityError`s).
- Added strictly read-only `GET /api/v1/wallet` and `GET /api/v1/wallet/transactions` endpoints (`backend/app/api/v1/wallet.py`, `backend/app/schemas/wallet.py`) excluding overdue lots from live balance, omitting `idempotency_key` from history responses, and returning `500 INTERNAL_ERROR` if the active policy is unexpectedly missing.
- Expanded automated test suite to `129` passing tests (`31` tests in `backend/tests/test_wallet.py`).

### Added & Hardened (Milestone 2 Stage 2)
- Added FastAPI application `lifespan` in `backend/app/main.py` initializing one SQLAlchemy `Engine`, default `RewardPolicy`, and `sessionmaker` on `application.state` per app startup, and disposing the engine cleanly on shutdown or startup failure (without running schema migrations or `create_all()`).
- Added FastAPI database dependencies (`get_db_engine`, `get_session_factory`, `get_db_session`) in `backend/app/database/dependencies.py` with clean session closing and no implicit commits on teardown.
- Implemented `policy_repository` and `policy_service.initialize_default_policy()` executing inside `BEGIN IMMEDIATE` to seed the approved default `RewardPolicy` (`2:1`, `10,800s` cap, `172,800s` expiry, `60s` min interval) on empty tables, preserve existing active policies, and fail startup clearly if only inactive or multiple active policies exist.
- Implemented `idempotency_repository` and `idempotency_service` providing strict UUIDv4 validation (`<= 64` chars), deterministic SHA-256 JSON payload/target/operation fingerprinting, `409 IDEMPOTENCY_KEY_CONFLICT` mismatch rejection, and caller-transaction-scoped 7-day retention pruning (`expires_at <= now_utc` on write paths only).
- Expanded automated test suite to `98` passing tests (`test_core.py`, `test_database.py`, `test_idempotency.py`, `test_lifespan_and_dependencies.py`, `test_security.py`).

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
