# Tymora Changelog

All notable user-facing changes to **Tymora** will be documented in this file.

---

## [Unreleased] — v0.1 Development

### Added & Verified (Milestone 3 Stage 3.2 `T1`–`T6` — `T1`–`T5` Merged via PRs `#14`–`#18` @ `7b3a471`; `T6` Closeout Pending Review)
- Added online-only Alembic migration `0006_debt_accounting_and_extensions` (`PR #14`) and ORM models (`EntertainmentPolicy`, `EntertainmentExtensionRequest`, `ExtensionAuthorization`, `DebtLot`, `FocusRewardSettlement`, `DebtRepaymentAllocation`), plus `EntertainmentSessionLease.extension_authorization_id` and `settled_debt` constraints on `EntertainmentLeaseReport`.
- Added `entertainment_policy_service` (`900s` / `3600s` / `30s` defaults) integrated into `_lifespan` (`PR #15`), keeping `EntertainmentPolicy` internal (`Q1`) with no public policy endpoints.
- Implemented `debt_repository` and `debt_service` (`PR #16`) for 300s extension quotes, explicit empty-body `{}` confirmations, cumulative partial-usage authorization accounting (`active`/`consumed`/`released`/`revoked`), fail-closed reconciliation and over-repayment checks, and trusted-clock internal extension lease/report primitives.
- Integrated atomic FIFO debt repayment (`plan_fifo_repayment_in_tx`), `POSTGRES_INT32_MAX` reward overflow rollback (`422`), durable `FocusRewardSettlement` + append-only `DebtRepaymentAllocation` persistence, and `Q5` outcome fields (`debt_repaid_seconds`, `remaining_outstanding_debt_seconds`) into both `/complete` and `/review` (`adjust_and_complete`) focus settlement (`PR #17`).
- Exposed extension quote/confirm endpoints (`POST /api/v1/extension-requests`, `POST /api/v1/extension-requests/{request_id}/confirm`) and strictly read-only debt endpoints (`GET /api/v1/debt`, `GET /api/v1/debt/transactions`) (`PR #18`).
- Expanded automated test suite to `324` passing backend tests (`62` focused Stage 3.2 tests across `test_migration_0006`, `test_entertainment_policy`, `test_debt_extensions`, `test_focus_debt_settlement`, `test_debt_api`, including `T6` concurrency and E2E HTTP tests).

### Added & Hardened (Milestone 3 Stage 3.1 — Merged via PR `#12` @ `ebeda64`)
- Added `EntertainmentSessionLease`, `CreditLotReservation` (partial consumption/release accounting with `active`/`consumed`/`partially_consumed`/`released` invariants), and `EntertainmentLeaseReport` (durable `settled_spend` / `settled_zero` receipts) alongside nullable `WalletTransaction.entertainment_lease_id` and partial unique `uq_wallet_tx_entertainment_lease` via online-only Alembic migration `0005_wallet_fifo_and_lease_reservations` (with non-destructive `downgrade()` safety guards and full SQLite table/uniqueness/column-order/`WHERE` partial-index verification across upgrade and downgrade).
- Implemented reservation-aware FIFO wallet spending in `backend/app/services/wallet_service.py` and `backend/app/repositories/wallet_repository.py`: trusted server clock issuance via `_resolve_trusted_lease_issuance_time()` (preventing caller-backdated `issued_at` while preserving `wallet_service.utc_now` test injection), FIFO lot selection (`expires_at ASC, created_at ASC, id ASC`), strict rejection without clamping across earliest lot expiry, `threading.Barrier`-safe `BEGIN IMMEDIATE` reservation & settlement serialization, durable zero-use settlement reports surviving 7-day cache pruning, fail-closed `unsettled_missing` lease transition supporting late valid reports, overdue reservation protection in `materialize_expired_lots`, and owner-approved `S + A + O_unreserved` cap headroom in `earn_credits_in_tx`.
- Extended `GET /api/v1/wallet` (`backend/app/schemas/wallet.py`) to report spendable `available_balance_seconds`, total active `reserved_balance_seconds` (including overdue reservations), and per-lot `reserved_seconds` and `spendable_seconds` while remaining strictly read-only.
- Expanded automated test suite to `262` passing tests (`12` in `backend/tests/test_wallet_fifo_reservations.py`, `24` in `backend/tests/test_database.py`, `32` in `backend/tests/test_wallet.py`).

### Accepted Architecture (Milestone 3 Stage 0 — Documentation Only; Merged in PR `#11`)
- Accepted ADR-011 through ADR-013 for server-authoritative entertainment entitlements, explicit extension debt, and the separate Windows enforcement agent; ADR-005 and ADR-007 are superseded.
- Normal entertainment now targets bounded backend leases, FIFO credit-lot reservations, automatic cutoff, and original 48-hour lot-expiry preservation.
- Extensions require a separate explicit confirmation; unused time creates no debt; actual authorized use creates separate non-expiring debt repaid FIFO by future focus rewards before any wallet credit.
- Approved initial limits: 900 seconds per extension, 3,600 seconds maximum outstanding debt, and 30-second maximum initial agent lease. Windows desktop apps only; user-space enforcement is best-effort.
- Updated `README.md`, `docs/README.md`, product vision, roadmap, release plan, requirements, API/database/architecture/data-flow/security docs, engineering guides, backlog, test plan, implementation status, feature log, known issues, and engineering handoff.
- **No runtime behavior changed:** No application code, migration, UI, Windows agent, or Milestone 3 tests have been implemented or executed yet. Draft PR #11 contains the documentation changes (Stage 0 architecture accepted 2026-12-20; owner authorized Milestone 3 implementation on 2026-12-21; Stage 3.1 begins after PR #11 merges, with Stages 3.2+ gated on stage-by-stage review and authorization).

### Added & Verified (Milestone 2 Stage 6 — Integration, Regression Hardening & Release Readiness)
- Added cross-stage Milestone 2 integration suite ([test_milestone2_integration.py](../../backend/tests/test_milestone2_integration.py)) exercising full HTTP + FastAPI lifespan + SQLite workflows across Focus → Reward → Wallet, `PUT /api/v1/policy` reassignment → completion, startup recovery → audited `/review` + post-7d terminal guard, multi-lot wallet expiry materialization & ledger reconciliation, `ADR-010` mutual exclusion, and localhost security/CSRF checks across all 7 Milestone 2 mutation routes.
- Verified clean temporary-DB Alembic lifecycle (`upgrade head` → `check` → `downgrade -1` → `upgrade head` → `check` → `downgrade base` → `upgrade head` → `check`), SQLite connection pragmas (`WAL`, `foreign_keys=1`, `busy_timeout=5000`), `pip check`, and full backend regression (`245` passing tests).
- Integrated the accepted Stage 5 architecture decision record and archived the pre-Stage-5 engineering handoff in `main`; closed superseded documentation PR `#7` after preserving its remaining documentation.

### Added & Hardened (Milestone 2 Stage 5 — Focus Session Lifecycle, Recovery & Persisted Duration Bounds)
- Added four portable `<= POSTGRES_INT32_MAX` `CheckConstraint`s to `backend/app/models/focus.py` (`FocusSession.total_active_seconds`, non-`NULL` `FocusSessionSegment.duration_seconds`, `FocusSessionReviewAudit.raw_elapsed_seconds`, `FocusSessionReviewAudit.approved_active_seconds`) via self-contained online-only Alembic migration `0004_focus_persisted_duration_bounds` (preserving `NULL` on open segments and preserving `uq_focus_sessions_single_open` & `uq_focus_segment_single_open` across SQLite batch rebuilds).
- Hardened `error_envelope()` and `to_json_safe_error_data()` in `backend/app/core/exceptions.py` (alongside `_validate_start_request` and `_validate_review_request` in `focus_service.py`) so both `TymoraError` and `RequestValidationError` handlers safely JSON-encode `BaseException` values raised by custom validators into `422 VALIDATION_ERROR`.
- Implemented `backend/app/schemas/focus.py`, `backend/app/repositories/focus_repository.py`, and `backend/app/services/focus_service.py` covering multi-segment tracking (excluding paused intervals), single non-terminal session enforcement, `Q1`–`Q6` semantics (`2,000`-char `notes`, direct `paused` completion, audited `/review` discard required from `needs_review`), 4-hour Commit-Before-409 `needs_review` guard across `pause`/`complete`/`cancel`, `422` atomic rollback on valid-segment `POSTGRES_INT32_MAX` overflow, `ADR-010` active entertainment conflict checks inside `BEGIN IMMEDIATE`, and atomic 7-step reward/wallet/7-day idempotency integration closing Stage 3's zero-credit post-cache-expiry replay gap.
- Integrated `recover_interrupted_focus_sessions(engine)` into FastAPI `_lifespan` (`backend/app/main.py`) with deterministic startup invariant validation (`FocusRecoveryIntegrityError`) and exposed all 9 `/api/v1/sessions*` routes in `backend/app/api/v1/sessions.py` (`GET /current` registered before `/{session_id}`).
- Expanded automated test suite to `239` passing tests (`29` in `backend/tests/test_focus_sessions.py`, `19` in `backend/tests/test_database.py`).

### Added & Hardened (Milestone 2 Stage 4 — Reward Engine, Policy APIs & Reassignment Audit)
- Added shared runtime constant `POSTGRES_INT32_MAX = 2_147_483_647` in `backend/app/core/constants.py` and applied five portable upper-bound `CheckConstraint`s (`<= POSTGRES_INT32_MAX`) to `RewardPolicy` alongside the new `FocusSessionPolicyAudit` (`focus_session_policy_audits`) model in `backend/app/models/focus.py`.
- Created self-contained, online-only Alembic migration `0003_focus_policy_reassignment_audit` (`_FROZEN_INT32_MAX = 2147483647`) adding `reward_policies` upper bounds (with historical preflight validation) and `focus_session_policy_audits` (with per-session `sequence_number >= 1` and `UNIQUE (focus_session_id, sequence_number)`), while preserving `uq_reward_policies_single_active` (`WHERE is_active = 1`) and keeping Migrations `0001`/`0002` untouched.
- Implemented pure, SQLAlchemy-free deterministic reward calculation engine (`RewardPolicyRules`, `RewardCalculationResult`, `calculate_reward`) in `backend/app/services/reward_service.py` using integer-only floor arithmetic and strict non-boolean validation.
- Extracted shared `UtcDateTime` into `backend/app/schemas/common.py` (reused by `schemas/wallet.py` and `schemas/policy.py`) and added `PolicyResponse` / `PolicyUpdateRequest` (`StrictInt`, `extra="forbid"`, `1`/`60 .. POSTGRES_INT32_MAX` bounds).
- Extended `backend/app/repositories/policy_repository.py` and `backend/app/services/policy_service.py` with strictly read-only active policy retrieval and atomic `BEGIN IMMEDIATE` policy replacement implementing `Q1` immediate non-terminal focus session reassignment, `Q2` permitted wallet cap reduction without touching existing lots/transactions/balances, `Q3` identical-policy zero-write no-op, and `Q4` monotonic per-session audit sequencing.
- Added `GET /api/v1/policy` and `PUT /api/v1/policy` in `backend/app/api/v1/policy.py` (registered in `backend/app/api/v1/router.py`), preserving existing localhost security and CSRF protections.
- Expanded automated test suite to `207` passing tests (`40` in `test_reward_engine.py`, `34` in `test_policy.py`, `16` in `test_database.py`).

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
