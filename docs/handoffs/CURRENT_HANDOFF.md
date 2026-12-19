# Tymora Current Engineering Handoff

**Handoff Date:** 2026-12-19  
**Current Development Phase:** Tymora `v0.1` — **Milestone 2 Stage 3 Corrections Complete (Awaiting Fresh Architecture Review)**  
**Git Branch & PR:** `feat/004-milestone2-stage3-wallet-ledger` · **PR #4** (`OPEN`, unmerged, targeting `main` at `e14a5dc9f8a1d25c8edfeb63e776c30ea14ca957bcf822098604555cfc1bbf77`)  
**Stage 4 Authorization:** **Not authorized** — wait for fresh architecture review and approval of PR #4 before starting Stage 4.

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
  3. **Stage 3 (Implemented on `feat/004-milestone2-stage3-wallet-ledger` / PR #4 — awaiting fresh architecture review; not approved/merged):** Wallet repositories, write-path overdue lot expiry materialization (`created_at = lot.expires_at` + positive `WalletAllocation`), atomic earning (`earn_credits` / `earn_credits_in_tx`) with policy provenance & permanent positive-earning ledger idempotency, and strictly read-only `GET /api/v1/wallet` + `GET /api/v1/wallet/transactions`.
  4. **Stage 4 (Not yet authorized):** Pure reward calculator + `GET`/`PUT /api/v1/policy`.
  5. **Stage 5 (Not yet authorized):** Focus lifecycle (`POST/GET /sessions*`, `pause`, `resume`, `complete`, `cancel`, `review`), `>14,400s` commit-before-409 `needs_review`, startup recovery, `ADR-010` mutual exclusion, and terminal zero-credit completion protection.
  6. **Stage 6 (Not yet authorized):** Full regression suite, security & migration checks, and complete documentation update.

---

## 3. Stage 3 Implementation & PR #4 Review Corrections

- **UUIDv4 Service-Boundary Validation (`ids.py`, `idempotency_service.py`, `wallet_service.py`):** Added `parse_uuidv4()` (reusing `parse_uuid()`) and shared `_validate_earning_ids(focus_session_id, policy_id)` helper used by both `earn_credits()` (before entering `immediate_transaction(engine)`) and `earn_credits_in_tx()` (before any repository lookup), raising `422 VALIDATION_ERROR` for malformed or non-v4 UUIDs while preserving `404 SESSION_NOT_FOUND` / `404 POLICY_NOT_FOUND` for nonexistent valid UUIDv4s.
- **Permanent Ledger Replay Contract (`wallet_service.py`):** `EarnCreditsResult` keeps `credited_seconds` from the persisted `WalletTransaction` on permanent ledger-only replays (`replayed=True` after 7-day `idempotency_records` cache expiry) and explicitly sets `requested_reward_seconds = None` and `forfeited_seconds = None` so unavailable historical inputs are never fabricated or mismatched against retried arguments. First-time earnings preserve integer `requested_reward_seconds` and `forfeited_seconds`, and Stage 5 cached responses preserve the original payload within the 7-day cache window.
- **Zero-Credit Permanent Idempotency Boundary (Documented, Behavior Unchanged):** Permanent ledger-based earning idempotency applies only to positive earnings. Zero-credit earning operations intentionally do not create zero-value `wallet_transactions` or `credit_lots` rows; their replay protection depends on the 7-day `idempotency_records` cache until **Stage 5** makes focus-session completion terminal and persists completion/idempotency state atomically in the same transaction.
- **`CreditLotResponse` Alignment (`schemas/wallet.py`):** Removed the redundant `status` field from `CreditLotResponse` (`GET /api/v1/wallet` returns only active, unexpired, positive-balance lots), leaving `CreditLot.status` unchanged in the database and internal lifecycle logic.
- **Database Migrations:** **No schema migrations were added or modified** in Stage 3 or in these review corrections.

---

## 4. Verification Results (Local Execution Only — No GitHub CI Configured)

- **Focused Wallet Suite (`..\.venv\Scripts\pytest.exe -v tests/test_wallet.py`):** **32 passed, 0 failed** (`65` expected warnings) in `3.67s`.
- **Full Backend Suite (`..\.venv\Scripts\pytest.exe -v`):** **130 passed, 0 failed** (`119` expected warnings) in `6.02s` (`test_core.py`: 36, `test_database.py`: 13, `test_idempotency.py`: 16, `test_lifespan_and_dependencies.py`: 11, `test_security.py`: 22, `test_wallet.py`: 32).
- **Dependency Check (`..\.venv\Scripts\pip.exe check`):** `No broken requirements found.` (`exit 0`).
- **Alembic Check (temporary SQLite DB):** `alembic upgrade head` & `alembic check` → `No new upgrade operations detected.` (`exit 0`).

---

## 5. Relevant File Paths

- Wallet API & Schemas: [wallet.py](../../backend/app/api/v1/wallet.py) · [router.py](../../backend/app/api/v1/router.py) · [wallet.py](../../backend/app/schemas/wallet.py)
- Wallet Service & Repos: [wallet_service.py](../../backend/app/services/wallet_service.py) · [wallet_repository.py](../../backend/app/repositories/wallet_repository.py) · [policy_repository.py](../../backend/app/repositories/policy_repository.py)
- Core & Shared Helpers: [ids.py](../../backend/app/core/ids.py) · [time.py](../../backend/app/core/time.py) · [exceptions.py](../../backend/app/core/exceptions.py) · [idempotency_service.py](../../backend/app/services/idempotency_service.py)
- Tests: [test_wallet.py](../../backend/tests/test_wallet.py) · [test_core.py](../../backend/tests/test_core.py) · [test_database.py](../../backend/tests/test_database.py) · [test_lifespan_and_dependencies.py](../../backend/tests/test_lifespan_and_dependencies.py) · [test_idempotency.py](../../backend/tests/test_idempotency.py) · [test_security.py](../../backend/tests/test_security.py)
- Docs: [DATABASE.md](../database/DATABASE.md) · [API_SPEC.md](../api/API_SPEC.md) · [IMPLEMENTATION_STATUS.md](../implementation/IMPLEMENTATION_STATUS.md) · [FEATURE_LOG.md](../implementation/FEATURE_LOG.md) · [TEST_RESULTS.md](../testing/TEST_RESULTS.md) · [KNOWN_ISSUES.md](../testing/KNOWN_ISSUES.md)

---

## 6. Known Issues

- `ENV-001`: Host uses `py -V:Astral/CPython3.12.13` instead of `py -3.12`.
- `DB-001`: Alembic emits expected reflection warnings for `uq_focus_sessions_single_open` and `uq_entertainment_sessions_single_open` (verified directly in `test_database.py`). Migration `0002` intentionally requires online execution (`--sql` rejected).
- `TEST-001`: `fastapi.testclient` emits `StarletteDeprecationWarning` for `httpx` vs `httpx2`.
- `IMPL-002`: Permanent positive-earning ledger replay returns `requested_reward_seconds = null` and `forfeited_seconds = null` once the 7-day `idempotency_records` cache expires; zero-credit earnings create no permanent ledger rows and rely on the 7-day cache plus Stage 5 terminal `focus_sessions` state.
- See [KNOWN_ISSUES.md](../testing/KNOWN_ISSUES.md) for details.

---

## 7. Next Authorized Step

**Await fresh architecture team review of PR #4 (`feat/004-milestone2-stage3-wallet-ledger`).**  
Do not merge PR #4 and do not begin Stage 4 without explicit authorization.
