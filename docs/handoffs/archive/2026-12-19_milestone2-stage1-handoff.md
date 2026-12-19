# Tymora Current Engineering Handoff

**Handoff Date:** 2026-12-19  
**Current Development Phase:** Tymora `v0.1` — **Milestone 2 Stage 1 Complete** (`FEAT-003`/`FEAT-004`/`FEAT-005` foundation only; awaiting Stage 1 PR review before Stage 2)  
**Git Branch:** `feat/002-milestone2-stage1-db-hardening` (branched from `main` at `c91e71a`; PR open into `main` — do not merge without architecture approval)

---

## 1. Project Overview

Tymora is a personal time-intelligence and productivity reward system built around **Work → Earn → Enjoy**. Users complete manual productive focus sessions to earn entertainment credits into a server-authoritative SQLite ledger wallet and spend them via manually controlled timed entertainment sessions, operated as an independent service inside **Lovshik Hub** (`127.0.0.1:8000`).

---

## 2. Approved Architecture & Milestone 2 Scope (`Option B: Focus-to-Earn`)

- **Approved Core ADRs:** `ADR-001` through `ADR-010` ([docs/adr/](../../adr/README.md)).
- **Approved Milestone 2 Scope (Option B):** Implement `FEAT-003` (focus lifecycle, segments, startup/>4h recovery & audit), `FEAT-004` (reward calculation & versioned policy API), and the earning/expiry/`WalletAllocation`/read-only slice of `FEAT-005`. Defer FIFO spending allocation and `FEAT-006` (timed entertainment sessions) to **Milestone 3**.
- **Milestone 2 Staged Implementation Sequence:**
  1. **Stage 1 (Done in this branch):** Synchronous SQLite driver hardening, `FocusSession.review_audits` `delete-orphan` removal, `env.py` SQLite FK migration lifecycle, and Migration `0002_wallet_tx_sign_invariant`.
  2. **Stage 2 (Next after approval):** FastAPI `lifespan`, DB dependencies, default `RewardPolicy` startup initialization (`BEGIN IMMEDIATE`), and `IdempotencyRecord` service/repo (7-day retention, write-time pruning).
  3. **Stage 3:** Wallet repositories, overdue lot expiry materialization (`created_at = lot.expires_at` + positive `WalletAllocation`), earn creation + permanent `idempotency_key` pre-check (`409`), and non-mutating `GET /wallet` + `GET /wallet/transactions`.
  4. **Stage 4:** Pure reward calculator + `GET`/`PUT /api/v1/policy` (`409 ACTIVE_SESSION_EXISTS`, `409 POLICY_CAP_BELOW_BALANCE`, no-op if unchanged).
  5. **Stage 5:** Focus lifecycle (`POST/GET /sessions*`, `pause`, `resume`, `complete`, `cancel`, `review`), `>14,400s` commit-before-409 `needs_review`, startup recovery, `ADR-010` mutual exclusion.
  6. **Stage 6:** Full regression suite, security & migration checks, and complete documentation update.

---

## 3. Completed Work (Milestone 1 Merged + Milestone 2 Stage 1)

- **Milestone 1 Merged (`c91e71a` on `main`):** Core config/UTC/UUID/logging/exceptions, `GET`/`HEAD` `/api/v1/health`, deny-by-default localhost security/CSRF middleware, SQLite `WAL` engine + `BEGIN IMMEDIATE`, all 10 ORM models, initial migration `89e152c6d99e`.
- **Milestone 2 Stage 1 (`feat/002-milestone2-stage1-db-hardening`):**
  - Hardened [config.py](../../../backend/app/core/config.py) & [session.py](../../../backend/app/database/session.py) to accept only synchronous SQLite URLs (`sqlite`, `sqlite+pysqlite`), rejecting async drivers (`sqlite+aiosqlite`) and non-SQLite backends while keeping runtime `PRAGMA foreign_keys = ON`, `WAL`, `busy_timeout`, and `BEGIN IMMEDIATE`.
  - Removed `delete-orphan` from `FocusSession.review_audits` in [focus.py](../../../backend/app/models/focus.py) (`cascade="save-update, merge"`).
  - Added `ck_wallet_transactions_sign` to `WalletTransaction` ([wallet.py](../../../backend/app/models/wallet.py)) and created Migration [0002_wallet_tx_sign_invariant.py](../../../backend/migrations/versions/0002_wallet_tx_sign_invariant.py) (with explicit online-only check in `upgrade()` refusing `--sql` offline generation so historical row validation is never bypassed, pre-rebuild historical row check, and reversible SQLite `batch_alter_table`; Migration `0001` remains unchanged).
  - Implemented SQLite migration FK lifecycle in [env.py](../../../backend/migrations/env.py) (`PRAGMA foreign_keys = OFF` outside transaction via `driver_connection`, `PRAGMA foreign_key_check` before commit, restoration/verification of `1` outside transaction, plus `connection.invalidate()` + `connectable.dispose()` failure protection).
  - Added automated unit, runtime FK, audit relationship, populated/invalid-data migration, FK-restore-failure, and offline-mode rejection tests (`71 passed, 0 failed` across `test_core.py`, `test_database.py`, `test_security.py`).

---

## 4. Pending Work

- Milestone 2 Stages 2–6 (domain services, repositories, schemas, `lifespan`, and `/api/v1` endpoints for `FEAT-003`, `FEAT-004`, and `FEAT-005` earn/expiry/read slice).
- Milestone 3: `FEAT-005` FIFO spending allocator + `FEAT-006` (timed entertainment sessions & overdraft settlement).
- Milestone 4: `FEAT-007` (`dashboard/` Vite + React + TypeScript + Tailwind UI).

---

## 5. Relevant File Paths

- Config, Session & Models: [config.py](../../../backend/app/core/config.py) · [session.py](../../../backend/app/database/session.py) · [focus.py](../../../backend/app/models/focus.py) · [wallet.py](../../../backend/app/models/wallet.py) · [policy.py](../../../backend/app/models/policy.py)
- Migrations: [env.py](../../../backend/migrations/env.py) · [89e152c6d99e_initial_v0_1_schema.py](../../../backend/migrations/versions/89e152c6d99e_initial_v0_1_schema.py) · [0002_wallet_tx_sign_invariant.py](../../../backend/migrations/versions/0002_wallet_tx_sign_invariant.py)
- Tests: [test_core.py](../../../backend/tests/test_core.py) · [test_database.py](../../../backend/tests/test_database.py) · [test_security.py](../../../backend/tests/test_security.py)
- Docs: [DATABASE.md](../../database/DATABASE.md) · [ARCHITECTURE.md](../../architecture/ARCHITECTURE.md) · [IMPLEMENTATION_STATUS.md](../../implementation/IMPLEMENTATION_STATUS.md) · [FEATURE_LOG.md](../../implementation/FEATURE_LOG.md) · [TEST_RESULTS.md](../../testing/TEST_RESULTS.md) · [KNOWN_ISSUES.md](../../testing/KNOWN_ISSUES.md)

---

## 6. Development & Test Commands

```powershell
# Activate Python 3.12 virtual environment
.\.venv\Scripts\Activate.ps1

# Run full automated test suite (71 tests)
cd backend
..\.venv\Scripts\pytest.exe -v

# Verify dependency integrity
..\.venv\Scripts\pip.exe check

# Run online Alembic migration checks against target SQLite database
# Note: Migration 0002 requires online execution (--sql offline mode intentionally unsupported)
$env:TYMORA_DATABASE_URL="sqlite:///./data/tymora.db"
..\.venv\Scripts\alembic.exe upgrade head
..\.venv\Scripts\alembic.exe check
```

---

## 7. Known Issues

- `ENV-001`: Host uses `py -V:Astral/CPython3.12.13` instead of `py -3.12`.
- `DB-001`: Alembic emits expected reflection warnings for `uq_focus_sessions_single_open` and `uq_entertainment_sessions_single_open` (verified directly in `test_database.py`).
- `TEST-001`: `fastapi.testclient` emits `StarletteDeprecationWarning` for `httpx` vs `httpx2`.
- See [KNOWN_ISSUES.md](../../testing/KNOWN_ISSUES.md) for full details.

---

## 8. Next Authorized Step

**Await architecture team review and approval of Milestone 2 Stage 1 (`feat/002-milestone2-stage1-db-hardening` PR).**  
Once Stage 1 is approved/merged or Stage 2 is authorized, proceed to **Milestone 2 Stage 2** (FastAPI `lifespan`, DB dependencies, default `RewardPolicy` startup bootstrap, and `IdempotencyRecord` infrastructure).
