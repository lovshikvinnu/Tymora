# Tymora Current Engineering Handoff

**Handoff Date:** 2026-12-19  
**Current Development Phase:** Tymora `v0.1` — **Milestone 2 Stage 3 Complete** (Wallet Ledger, Earning, Expiry Materialization & Read-Only Wallet APIs; awaiting Stage 3 PR review before Stage 4)  
**Git Branch:** `feat/004-milestone2-stage3-wallet-ledger` (branched from `main` at `e14a5dc9f8a1d25c8edfeb63e776c30ea14ca957bcf822098604555cfc1bbf77`; PR open into `main` — do not merge without architecture approval)

---

## 1. Project Overview

Tymora is a personal time-intelligence and productivity reward system built around **Work → Earn → Enjoy**. Users complete manual productive focus sessions to earn entertainment credits into a server-authoritative SQLite ledger wallet and spend them via manually controlled timed entertainment sessions, operated as an independent service inside **Lovshik Hub** (`127.0.0.1:8000`).

---

## 2. Approved Architecture & Milestone 2 Scope (`Option B: Focus-to-Earn`)

- **Approved Core ADRs:** `ADR-001` through `ADR-010` ([docs/adr/](../adr/README.md)).
- **Approved Milestone 2 Scope (Option B):** Implement `FEAT-003` (focus lifecycle, segments, startup/>4h recovery & audit), `FEAT-004` (reward calculation & versioned policy API), and the earning/expiry/`WalletAllocation`/read-only slice of `FEAT-005`. Defer FIFO spending allocation and `FEAT-006` (timed entertainment sessions) to **Milestone 3**.
- **Milestone 2 Staged Implementation Sequence:**
  1. **Stage 1 (Merged at `3843e94`):** Synchronous SQLite driver hardening, `FocusSession.review_audits` `delete-orphan` removal, `env.py` SQLite FK migration lifecycle, and online-only Migration `0002_wallet_tx_sign_invariant`.
  2. **Stage 2 (Merged at `e14a5dc`):** FastAPI `lifespan`, `app.state` DB dependencies (`dependencies.py`), atomic default `RewardPolicy` startup bootstrap (`BEGIN IMMEDIATE`), and reusable transaction-scoped 7-day `IdempotencyRecord` infrastructure.
  3. **Stage 3 (Done in this branch):** Wallet repositories, write-path overdue lot expiry materialization (`created_at = lot.expires_at` + positive `WalletAllocation`), atomic earning (`earn_credits` / `earn_credits_in_tx`) with policy provenance & permanent ledger idempotency, and strictly read-only `GET /api/v1/wallet` + `GET /api/v1/wallet/transactions`.
  4. **Stage 4 (Next after Stage 3 approval):** Pure reward calculator + `GET`/`PUT /api/v1/policy` (`409 ACTIVE_SESSION_EXISTS`, `409 POLICY_CAP_BELOW_BALANCE`, no-op if unchanged).
  5. **Stage 5:** Focus lifecycle (`POST/GET /sessions*`, `pause`, `resume`, `complete`, `cancel`, `review`), `>14,400s` commit-before-409 `needs_review`, startup recovery, `ADR-010` mutual exclusion.
  6. **Stage 6:** Full regression suite, security & migration checks, and complete documentation update.

---

## 3. Completed Work (Milestone 1 + Stages 1–2 Merged + Milestone 2 Stage 3)

- **Wallet Repositories (`backend/app/repositories/wallet_repository.py` & `policy_repository.py`):** Added non-committing SQLAlchemy 2.x queries for `WalletTransaction`, `CreditLot`, and `WalletAllocation` (create/flush, lookup by focus session / `(transaction_type, idempotency_key)` / earn transaction, overdue & available active lot queries, paginated ledger history `created_at DESC, id DESC`, counts, ledger/available balance sums, and `get_policy_by_id`).
- **Expiry Materialization (`wallet_service.materialize_expired_lots`):** Runs inside caller-owned `BEGIN IMMEDIATE`, selects `status == 'active' AND expires_at <= now_utc`, inserts negative `expire` transactions (`created_at = lot.expires_at`) + positive `WalletAllocation` (`created_at = now_utc`) for positive remaining balances, marks zero-remaining overdue active lots expired without zero-value rows, and rolls back atomically on failure.
- **Earning Service (`wallet_service.earn_credits` & `earn_credits_in_tx`):** Validates non-negative non-boolean integer `requested_reward_seconds` and UUIDv4 `idempotency_key`, verifies `focus_session.policy_id == policy_id`, enforces permanent ledger idempotency (same session + same key replay; same key + other session `409 IDEMPOTENCY_KEY_CONFLICT`; same session + other key `409 INVALID_STATE_TRANSITION`) surviving 7-day `idempotency_records` cache pruning, materializes overdue expirations before cap calculation, omits ledger/lot rows on zero-credit results, and selectively translates only recognized duplicate earning `IntegrityError`s.
- **Read-Only Wallet APIs (`backend/app/api/v1/wallet.py`, `backend/app/schemas/wallet.py`):** Implemented strictly non-mutating `GET /api/v1/wallet` (returns `available_balance_seconds`, `max_balance_seconds`, sorted `active_lots` excluding overdue lots, UTC `as_of`; `500 INTERNAL_ERROR` if active policy missing/corrupted) and `GET /api/v1/wallet/transactions` (`transaction_type`, `limit` 1..100 default 20, `offset` >= 0, exact `total`, never exposes `idempotency_key`).
- **Tests:** `119 passed, 0 failed` (`test_core.py`: 36, `test_database.py`: 13, `test_idempotency.py`: 16, `test_lifespan_and_dependencies.py`: 11, `test_security.py`: 22, `test_wallet.py`: 21). `pip check` clean; `alembic upgrade head` & `alembic check` exited `0`.

---

## 4. Pending Work

- Milestone 2 Stage 4: Reward calculation engine & versioned `/api/v1/policy` endpoints (`FEAT-004`).
- Milestone 2 Stage 5: Focus session lifecycle, recovery review & audit (`FEAT-003`).
- Milestone 2 Stage 6: Final Milestone 2 integration, regression & documentation sync.
- Milestone 3: `FEAT-005` FIFO spending allocator + `FEAT-006` (timed entertainment sessions & overdraft settlement).
- Milestone 4: `FEAT-007` (`dashboard/` Vite + React + TypeScript + Tailwind UI).

---

## 5. Relevant File Paths

- Wallet API & Schemas: [wallet.py](../../backend/app/api/v1/wallet.py) · [router.py](../../backend/app/api/v1/router.py) · [wallet.py](../../backend/app/schemas/wallet.py)
- Wallet Service & Repos: [wallet_service.py](../../backend/app/services/wallet_service.py) · [wallet_repository.py](../../backend/app/repositories/wallet_repository.py) · [policy_repository.py](../../backend/app/repositories/policy_repository.py)
- Core & Shared Helpers: [time.py](../../backend/app/core/time.py) · [exceptions.py](../../backend/app/core/exceptions.py) · [idempotency_service.py](../../backend/app/services/idempotency_service.py)
- Tests: [test_wallet.py](../../backend/tests/test_wallet.py) · [test_core.py](../../backend/tests/test_core.py) · [test_database.py](../../backend/tests/test_database.py) · [test_lifespan_and_dependencies.py](../../backend/tests/test_lifespan_and_dependencies.py) · [test_idempotency.py](../../backend/tests/test_idempotency.py) · [test_security.py](../../backend/tests/test_security.py)
- Docs: [DATABASE.md](../database/DATABASE.md) · [API_SPEC.md](../api/API_SPEC.md) · [IMPLEMENTATION_STATUS.md](../implementation/IMPLEMENTATION_STATUS.md) · [FEATURE_LOG.md](../implementation/FEATURE_LOG.md) · [TEST_RESULTS.md](../testing/TEST_RESULTS.md) · [KNOWN_ISSUES.md](../testing/KNOWN_ISSUES.md)

---

## 6. Development & Test Commands

```powershell
# Activate Python 3.12 virtual environment
.\.venv\Scripts\Activate.ps1

# Run full automated test suite (119 tests)
cd backend
..\.venv\Scripts\pytest.exe -v

# Verify dependency integrity
..\.venv\Scripts\pip.exe check

# Provision database online (required before running uvicorn)
$env:TYMORA_DATABASE_URL="sqlite:///./data/tymora.db"
..\.venv\Scripts\alembic.exe upgrade head
..\.venv\Scripts\alembic.exe check
```

---

## 7. Known Issues

- `ENV-001`: Host uses `py -V:Astral/CPython3.12.13` instead of `py -3.12`.
- `DB-001`: Alembic emits expected reflection warnings for `uq_focus_sessions_single_open` and `uq_entertainment_sessions_single_open` (verified directly in `test_database.py`). Migration `0002` intentionally requires online execution (`--sql` rejected).
- `TEST-001`: `fastapi.testclient` emits `StarletteDeprecationWarning` for `httpx` vs `httpx2`.
- `IMPL-002`: Permanent `wallet_transactions` ledger enforces 1 earn per focus session and unique `(transaction_type, idempotency_key)` after 7-day `idempotency_records` cache expiry, without permanently storing a full request payload hash column.
- See [KNOWN_ISSUES.md](../testing/KNOWN_ISSUES.md) for details.

---

## 8. Next Authorized Step

**Await architecture team review of Milestone 2 Stage 3 (`feat/004-milestone2-stage3-wallet-ledger` PR).**  
Once Stage 3 is approved/merged and Stage 4 is authorized, proceed to **Milestone 2 Stage 4** (pure reward calculation engine and `GET`/`PUT /api/v1/policy`).
