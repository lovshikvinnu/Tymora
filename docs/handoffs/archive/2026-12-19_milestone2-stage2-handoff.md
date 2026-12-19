# Tymora Current Engineering Handoff

**Handoff Date:** 2026-12-19  
**Current Development Phase:** Tymora `v0.1` — **Milestone 2 Stage 2 Complete** (Lifespan, DB Dependencies, Policy Bootstrap & Idempotency Infrastructure; awaiting Stage 2 PR review before Stage 3)  
**Git Branch:** `feat/003-milestone2-stage2-app-lifecycle-idempotency` (branched from `main` at `3843e94088aa3591a1d0a719d9c923c96a6d4e096664eb4b31388de59032bf29`; PR open into `main` — do not merge without architecture approval)

---

## 1. Project Overview

Tymora is a personal time-intelligence and productivity reward system built around **Work → Earn → Enjoy**. Users complete manual productive focus sessions to earn entertainment credits into a server-authoritative SQLite ledger wallet and spend them via manually controlled timed entertainment sessions, operated as an independent service inside **Lovshik Hub** (`127.0.0.1:8000`).

---

## 2. Approved Architecture & Milestone 2 Scope (`Option B: Focus-to-Earn`)

- **Approved Core ADRs:** `ADR-001` through `ADR-010` ([docs/adr/](../adr/README.md)).
- **Approved Milestone 2 Scope (Option B):** Implement `FEAT-003` (focus lifecycle, segments, startup/>4h recovery & audit), `FEAT-004` (reward calculation & versioned policy API), and the earning/expiry/`WalletAllocation`/read-only slice of `FEAT-005`. Defer FIFO spending allocation and `FEAT-006` (timed entertainment sessions) to **Milestone 3**.
- **Milestone 2 Staged Implementation Sequence:**
  1. **Stage 1 (Merged at `3843e94`):** Synchronous SQLite driver hardening, `FocusSession.review_audits` `delete-orphan` removal, `env.py` SQLite FK migration lifecycle, and online-only Migration `0002_wallet_tx_sign_invariant`.
  2. **Stage 2 (Done in this branch):** FastAPI `lifespan`, `app.state` DB dependencies (`dependencies.py`), atomic default `RewardPolicy` startup bootstrap (`BEGIN IMMEDIATE`), and reusable transaction-scoped 7-day `IdempotencyRecord` infrastructure.
  3. **Stage 3 (Next after Stage 2 approval):** Wallet repositories, overdue lot expiry materialization (`created_at = lot.expires_at` + positive `WalletAllocation`), earn creation + permanent `wallet_transactions.idempotency_key` pre-check (`409 IDEMPOTENCY_KEY_CONFLICT`), and strictly read-only `GET /wallet` + `GET /wallet/transactions`.
  4. **Stage 4:** Pure reward calculator + `GET`/`PUT /api/v1/policy` (`409 ACTIVE_SESSION_EXISTS`, `409 POLICY_CAP_BELOW_BALANCE`, no-op if unchanged).
  5. **Stage 5:** Focus lifecycle (`POST/GET /sessions*`, `pause`, `resume`, `complete`, `cancel`, `review`), `>14,400s` commit-before-409 `needs_review`, startup recovery, `ADR-010` mutual exclusion.
  6. **Stage 6:** Full regression suite, security & migration checks, and complete documentation update.

---

## 3. Completed Work (Milestone 1 + Stage 1 Merged + Milestone 2 Stage 2)

- **FastAPI Lifespan (`backend/app/main.py`):** Builds one SQLite engine at startup (no module-import engine, no Alembic/`create_all()`), seeds default `RewardPolicy` via `initialize_default_policy(engine)` inside `BEGIN IMMEDIATE`, creates `sessionmaker`, stores resources on `application.state`, and disposes engine cleanly on shutdown or startup failure.
- **Database Dependencies (`backend/app/database/dependencies.py`):** `get_db_engine`, `get_session_factory`, and `get_db_session` retrieve resources from `request.app.state`, raise `DatabaseStateError` if uninitialized, and always close sessions on teardown without auto-committing.
- **Default Policy Initialization (`policy_repository.py`, `policy_service.py`):** Seeds `2/1`, `10,800s`, `172,800s`, `60s` inside `BEGIN IMMEDIATE` when empty, preserves existing active policy, fails startup clearly if only inactive or >1 active rows exist, and serializes concurrent startups cleanly.
- **Idempotency Infrastructure (`idempotency_repository.py`, `idempotency_service.py`):** Strict UUIDv4 validation (`<= 64` chars), canonical SHA-256 JSON fingerprinting (`operation`, `target_resource_id`, normalized payload), replay vs `409 IDEMPOTENCY_KEY_CONFLICT`, 7-day retention (`expires_at <= now_utc` write-path pruning only), and caller-owned transaction execution.
- **Tests:** `98 passed, 0 failed` (`test_core.py`: 36, `test_database.py`: 13, `test_idempotency.py`: 16, `test_lifespan_and_dependencies.py`: 11 including `threading.Barrier(4)` + 4-independent-engine concurrent startup test, `test_security.py`: 22). PR #3 open for review (`OPEN`, not yet approved/merged).

---

## 4. Pending Work

- Milestone 2 Stage 3: Wallet repositories, write-path expiry materialization (`WalletAllocation`), earn issuance + permanent ledger key conflict pre-check, and read-only wallet APIs (`FEAT-005` earn/expiry/read slice).
- Milestone 2 Stages 4–6: Reward engine & policy APIs (`FEAT-004`), focus lifecycle/recovery/audit (`FEAT-003`), and full regression/docs sync.
- Milestone 3: `FEAT-005` FIFO spending allocator + `FEAT-006` (timed entertainment sessions & overdraft settlement).
- Milestone 4: `FEAT-007` (`dashboard/` Vite + React + TypeScript + Tailwind UI).

---

## 5. Relevant File Paths

- App & DB Lifecycle: [main.py](../../backend/app/main.py) · [dependencies.py](../../backend/app/database/dependencies.py) · [session.py](../../backend/app/database/session.py) · [config.py](../../backend/app/core/config.py)
- Policy & Idempotency: [policy_repository.py](../../backend/app/repositories/policy_repository.py) · [policy_service.py](../../backend/app/services/policy_service.py) · [idempotency_repository.py](../../backend/app/repositories/idempotency_repository.py) · [idempotency_service.py](../../backend/app/services/idempotency_service.py)
- Models & Migrations: [policy.py](../../backend/app/models/policy.py) · [wallet.py](../../backend/app/models/wallet.py) · [env.py](../../backend/migrations/env.py) · [0002_wallet_tx_sign_invariant.py](../../backend/migrations/versions/0002_wallet_tx_sign_invariant.py)
- Tests: [test_core.py](../../backend/tests/test_core.py) · [test_database.py](../../backend/tests/test_database.py) · [test_lifespan_and_dependencies.py](../../backend/tests/test_lifespan_and_dependencies.py) · [test_idempotency.py](../../backend/tests/test_idempotency.py) · [test_security.py](../../backend/tests/test_security.py)
- Docs: [IMPLEMENTATION_STATUS.md](../implementation/IMPLEMENTATION_STATUS.md) · [FEATURE_LOG.md](../implementation/FEATURE_LOG.md) · [TEST_RESULTS.md](../testing/TEST_RESULTS.md) · [KNOWN_ISSUES.md](../testing/KNOWN_ISSUES.md)

---

## 6. Development & Test Commands

```powershell
# Activate Python 3.12 virtual environment
.\.venv\Scripts\Activate.ps1

# Run full automated test suite (98 tests)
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
- See [KNOWN_ISSUES.md](../testing/KNOWN_ISSUES.md) for details.

---

## 8. Next Authorized Step

**Await architecture team review of Milestone 2 Stage 2 (`feat/003-milestone2-stage2-app-lifecycle-idempotency` PR).**  
Once Stage 2 is approved/merged and Stage 3 is authorized, proceed to **Milestone 2 Stage 3** (wallet repositories, write-path expiry materialization with `WalletAllocation`, earn issuance + permanent ledger key conflict pre-check, and non-mutating `GET /wallet` & `GET /wallet/transactions` endpoints).
