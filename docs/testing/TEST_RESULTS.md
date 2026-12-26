# Tymora Test Results

> **Policy:** Record only test runs actually executed after the latest edit, with exact command, scope, and observed output.

---

## Run #19 — Milestone 3 Stage 3.2 T6 Final Verification & Closeout (`2026-12-22`, Local)

- **Branch / Interpreter:** `docs/m3-stage-3-2-t6-closeout` (from `main` at `7b3a471217df81b22e67087eb11a2961266ba28fd12d6393348e392dafcc1629`, Stage 3.2 `T1`–`T5` merged via PRs `#14`–`#18`) · Python `3.12.13` (`.venv`), `pytest 9.2.0`, SQLite `3.53.1` · **Execution Environment:** Local only (no GitHub Actions CI checks configured on repository; only Markdown documentation edited after running the code/migration checks below, with zero edits to `backend/app/` or `backend/migrations/`).
- **Commands Executed (from `backend/`):**
  ```powershell
  ..\.venv\Scripts\pytest.exe -v tests\test_migration_0006.py tests\test_entertainment_policy.py tests\test_debt_extensions.py tests\test_focus_debt_settlement.py tests\test_debt_api.py
  ..\.venv\Scripts\pytest.exe -v
  ..\.venv\Scripts\pip.exe check
  # Temporary SQLite DB ($env:TYMORA_DATABASE_URL in $env:TEMP, cleaned up afterward):
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ..\.venv\Scripts\alembic.exe downgrade -1
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ..\.venv\Scripts\alembic.exe downgrade base
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ..\.venv\Scripts\alembic.exe current
  ```
- **Outcome:**
  - Focused Stage 3.2 suites (`tests/test_migration_0006.py`: 19, `tests/test_entertainment_policy.py`: 10, `tests/test_debt_extensions.py`: 16, `tests/test_focus_debt_settlement.py`: 12 incl. T6 concurrency & HTTP E2E tests, `tests/test_debt_api.py`: 5): **62 passed, 0 failed** (`135` expected non-blocking warnings) in `23.40s`.
  - Complete backend suite (`pytest -v`): **324 passed, 0 failed** (`433` expected non-blocking warnings) in `71.74s` (`test_core`: 36, `test_database`: 24, `test_debt_api`: 5, `test_debt_extensions`: 16, `test_entertainment_policy`: 10, `test_focus_debt_settlement`: 12, `test_focus_sessions`: 29, `test_idempotency`: 16, `test_lifespan_and_dependencies`: 11, `test_migration_0006`: 19, `test_milestone2_integration`: 6, `test_policy`: 34, `test_reward_engine`: 40, `test_security`: 22, `test_wallet`: 32, `test_wallet_fifo_reservations`: 12).
  - `..\.venv\Scripts\pip.exe check` → `No broken requirements found.` (`exit 0`).
  - Temporary SQLite DB Alembic lifecycle (`upgrade head` → `check` → `downgrade -1` → `upgrade head` → `check` → `downgrade base` → `upgrade head` → `check`) → `No new upgrade operations detected.`, `0006_debt_accounting_and_extensions (head)` (`exit 0`).
  - SQLite runtime pragma & FK integrity check on migrated temporary DB → `journal_mode= wal`, `foreign_keys= 1`, `busy_timeout= 5000`, `fk_check= []` (`exit 0`).

---

## Run #18 — PR #12 Review Corrections Verification (`2026-12-21`, Local)

- **Branch / Interpreter:** `m3/stage-3-1-wallet-fifo-reservations` (from `main` at `0da86a59a0280d90790ca26d7e1322fedde0fd2c16523032416a3e474ea748c5`) · Python `3.12.13` (`.venv`) · **Execution Environment:** Local only (no GitHub Actions CI checks configured on repository; only Markdown documentation and `graphify-out/` were updated afterward).
- **Commands Executed:**
  ```powershell
  Set-Location backend
  ..\.venv\Scripts\pytest.exe -v tests/test_wallet_fifo_reservations.py tests/test_wallet.py tests/test_database.py
  ..\.venv\Scripts\pytest.exe -v
  ..\.venv\Scripts\pip.exe check
  # Temporary SQLite DB online Alembic upgrade/check/downgrade/re-upgrade & pragma check (cleaned up afterward):
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ..\.venv\Scripts\alembic.exe downgrade -1
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ..\.venv\Scripts\alembic.exe downgrade base
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ```
- **Outcome:**
  - Focused reservation, wallet, and migration suites (`tests/test_wallet_fifo_reservations.py`, `tests/test_wallet.py`, `tests/test_database.py`): **68 passed, 0 failed** (`141` expected non-blocking warnings) in `34.69s`.
  - Complete backend suite (`pytest -v`): **262 passed, 0 failed** (`305` expected non-blocking warnings) in `68.00s` (`test_core`: 36, `test_database`: 24, `test_focus_sessions`: 29, `test_idempotency`: 16, `test_lifespan_and_dependencies`: 11, `test_milestone2_integration`: 6, `test_policy`: 34, `test_reward_engine`: 40, `test_security`: 22, `test_wallet`: 32, `test_wallet_fifo_reservations`: 12).
  - `..\.venv\Scripts\pip.exe check` → `No broken requirements found.` (`exit 0`).
  - Temporary SQLite DB Alembic lifecycle (`upgrade head` → `check` → `downgrade -1` → `upgrade head` → `check` → `downgrade base` → `upgrade head` → `check`) → `No new upgrade operations detected.` (`exit 0`).
  - SQLite runtime pragma & FK integrity check on migrated temporary DB → `journal_mode= wal`, `foreign_keys= 1`, `fk_check= []` (`exit 0`).

---

## Run #17 — Milestone 3 Stage 3.1 Implementation & Full Regression Verification (`2026-12-21`, Local)

- **Branch / Interpreter:** `m3/stage-3-1-wallet-fifo-reservations` (from `main` at `0da86a59a0280d90790ca26d7e1322fedde0fd2c16523032416a3e474ea748c5`) · Python `3.12.13` (`.venv`) · **Execution Environment:** Local only (no GitHub Actions CI checks configured on repository; only Markdown documentation and `graphify-out/` were updated afterward).
- **Commands Executed:**
  ```powershell
  Set-Location backend
  ..\.venv\Scripts\pytest.exe -v
  ..\.venv\Scripts\pip.exe check
  # Temporary SQLite DB online Alembic upgrade/check/downgrade/re-upgrade & pragma check (cleaned up afterward):
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ..\.venv\Scripts\alembic.exe downgrade -1
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ..\.venv\Scripts\alembic.exe downgrade base
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ```
- **Outcome:**
  - Complete backend suite (`pytest -v`): **260 passed, 0 failed** (`301` expected non-blocking warnings) in `30.25s` (`test_core`: 36, `test_database`: 23, `test_focus_sessions`: 29, `test_idempotency`: 16, `test_lifespan_and_dependencies`: 11, `test_milestone2_integration`: 6, `test_policy`: 34, `test_reward_engine`: 40, `test_security`: 22, `test_wallet`: 32, `test_wallet_fifo_reservations`: 11).
  - Focused Stage 3.1 suite (`tests/test_wallet_fifo_reservations.py`): **11 passed, 0 failed** (`23` expected warnings) in `3.58s`.
  - `..\.venv\Scripts\pip.exe check` → `No broken requirements found.` (`exit 0`).
  - Temporary SQLite DB Alembic lifecycle (`upgrade head` → `check` → `downgrade -1` → `upgrade head` → `check` → `downgrade base` → `upgrade head` → `check`) → `No new upgrade operations detected.` (`exit 0`).
  - SQLite runtime pragma & FK integrity check on migrated temporary DB → `journal_mode= wal`, `foreign_keys= 1`, `fk_check= []` (`exit 0`).

---

## Run #16 — PR #9 Stage 6 Review Findings Follow-Up Verification (`2026-12-20`, Local)

- **Branch / Interpreter:** `test/007-milestone2-stage6-integration` (from `main` at `2868078526ff793600fdff1316bd882114721c69b5a7687644c0436e25b9b394`) · Python `3.12.13` (`.venv`) · **Execution Environment:** Local only (no GitHub Actions CI checks configured on repository; only Markdown documentation files edited afterward to record these exact run outputs).
- **Commands Executed:**
  ```powershell
  Set-Location backend
  ..\.venv\Scripts\pytest.exe -v tests/test_milestone2_integration.py
  ..\.venv\Scripts\pip.exe check
  ..\.venv\Scripts\pytest.exe -v
  # Temporary SQLite DB online Alembic upgrade/check/downgrade/re-upgrade & pragma check (cleaned up afterward):
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ..\.venv\Scripts\alembic.exe downgrade -1
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ..\.venv\Scripts\alembic.exe downgrade base
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ```
- **Outcome:**
  - Cross-stage Milestone 2 integration suite (`tests/test_milestone2_integration.py`): **6 passed, 0 failed** (`13` expected warnings) in `8.24s`.
  - `..\.venv\Scripts\pip.exe check` → `No broken requirements found.` (`exit 0`).
  - Complete backend suite (`pytest -v`): **245 passed, 0 failed** (`271` expected non-blocking warnings) in `40.56s` (`test_core`: 36, `test_database`: 19, `test_focus_sessions`: 29, `test_idempotency`: 16, `test_lifespan_and_dependencies`: 11, `test_milestone2_integration`: 6, `test_policy`: 34, `test_reward_engine`: 40, `test_security`: 22, `test_wallet`: 32).
  - Temporary SQLite DB Alembic lifecycle (`upgrade head` → `check` → `downgrade -1` → `upgrade head` → `check` → `downgrade base` → `upgrade head` → `check`) → `No new upgrade operations detected.` (`exit 0`).
  - SQLite runtime pragma & FK integrity check on migrated temporary DB → `journal_mode: wal`, `foreign_keys: 1`, `busy_timeout: 5000`, `fk_check: []` (`exit 0`).

---

## Run #15 — Milestone 2 Stage 6 Cross-Stage Integration, Alembic Lifecycle & Full Regression (`2026-12-19`, Local)

- **Branch / Interpreter:** `test/007-milestone2-stage6-integration` (from `main` at `2868078526ff793600fdff1316bd882114721c69b5a7687644c0436e25b9b394`) · Python `3.12.13` (`.venv`) · **Execution Environment:** Local only (no GitHub Actions CI checks configured on repository).
- **Commands Executed:**
  ```powershell
  Set-Location backend
  ..\.venv\Scripts\pytest.exe -v tests/test_milestone2_integration.py
  ..\.venv\Scripts\pip.exe check
  ..\.venv\Scripts\pytest.exe -v
  # Temporary SQLite DB online Alembic upgrade/check/downgrade/re-upgrade & pragma check (cleaned up afterward):
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ..\.venv\Scripts\alembic.exe downgrade -1
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ..\.venv\Scripts\alembic.exe downgrade base
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ```
- **Outcome:**
  - Cross-stage Milestone 2 integration suite (`tests/test_milestone2_integration.py`): **6 passed, 0 failed** (`13` expected warnings) in `2.96s`.
  - `..\.venv\Scripts\pip.exe check` → `No broken requirements found.` (`exit 0`).
  - Complete backend suite (`pytest -v`): **245 passed, 0 failed** (`271` expected non-blocking warnings) in `23.78s` (`test_core`: 36, `test_database`: 19, `test_focus_sessions`: 29, `test_idempotency`: 16, `test_lifespan_and_dependencies`: 11, `test_milestone2_integration`: 6, `test_policy`: 34, `test_reward_engine`: 40, `test_security`: 22, `test_wallet`: 32).
  - Temporary SQLite DB Alembic lifecycle (`upgrade head` → `check` → `downgrade -1` → `upgrade head` → `check` → `downgrade base` → `upgrade head` → `check`) → `No new upgrade operations detected.` (`exit 0`).
  - SQLite runtime pragma & FK integrity check on migrated temporary DB → `journal_mode: wal`, `foreign_keys: 1`, `busy_timeout: 5000`, `fk_check: []` (`exit 0`).

---

## Run #14 — PR #8 JSON-Safe Error Envelope Review Fix (`2026-12-19`, Local)

- **Branch / Interpreter:** `feat/006-milestone2-stage5-focus-lifecycle` · Python `3.12.13` (`.venv`) · **Execution Environment:** Local only (no GitHub Actions CI checks configured on repository).
- **Commands Executed:**
  ```powershell
  cd backend
  ..\.venv\Scripts\pytest.exe -v tests/test_focus_sessions.py
  ..\.venv\Scripts\pytest.exe -v
  ..\.venv\Scripts\pip.exe check
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ```
- **Outcome:**
  - Focused focus-session suite (`tests/test_focus_sessions.py`): **29 passed, 0 failed** (`59` expected warnings) in `4.35s`.
  - Complete backend suite (`pytest -v`): **239 passed, 0 failed** (`259` expected non-blocking warnings) in `14.62s` (`test_core`: 36, `test_database`: 19, `test_focus_sessions`: 29, `test_idempotency`: 16, `test_lifespan_and_dependencies`: 11, `test_policy`: 34, `test_reward_engine`: 40, `test_security`: 22, `test_wallet`: 32).
  - `..\.venv\Scripts\pip.exe check` → `No broken requirements found.` (`exit 0`).
  - Temporary SQLite DB `..\.venv\Scripts\alembic.exe upgrade head` & `..\.venv\Scripts\alembic.exe check` → `No new upgrade operations detected.` (`exit 0`).

---

## Run #13 — Milestone 2 Stage 5 Verification (`2026-12-19`, Local)

- **Branch / Interpreter:** `feat/006-milestone2-stage5-focus-lifecycle` · Python `3.12.13` (`.venv`) · **Execution Environment:** Local only (no GitHub Actions CI checks configured on repository).
- **Commands Executed:**
  ```powershell
  cd backend
  ..\.venv\Scripts\pytest.exe -v tests/test_focus_sessions.py
  ..\.venv\Scripts\pytest.exe -v tests/test_database.py
  ..\.venv\Scripts\pytest.exe -v
  ..\.venv\Scripts\pip.exe check
  # Temporary SQLite DB online Alembic upgrade/check/downgrade/re-upgrade (cleaned up afterward):
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ..\.venv\Scripts\alembic.exe downgrade -1
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ```
- **Outcome:**
  - Focused focus-session suite (`tests/test_focus_sessions.py`): **28 passed, 0 failed** (`57` expected warnings) in `5.35s`.
  - Focused database & Migration `0004` suite (`tests/test_database.py`): **19 passed, 0 failed** (`42` expected warnings) in `3.20s`.
  - Complete backend suite (`pytest -v`): **238 passed, 0 failed** (`257` expected warnings) in `21.94s`:
    - `tests/test_core.py`: **36 passed**
    - `tests/test_database.py`: **19 passed**
    - `tests/test_focus_sessions.py`: **28 passed**
    - `tests/test_idempotency.py`: **16 passed**
    - `tests/test_lifespan_and_dependencies.py`: **11 passed**
    - `tests/test_policy.py`: **34 passed**
    - `tests/test_reward_engine.py`: **40 passed**
    - `tests/test_security.py`: **22 passed**
    - `tests/test_wallet.py`: **32 passed**
- **Dependency & Migration Verification (Local):**
  - `..\.venv\Scripts\pip.exe check` → `No broken requirements found.` (`exit 0`).
  - Temporary SQLite DB `..\.venv\Scripts\alembic.exe upgrade head` (`89e152c6d99e` -> `0002_wallet_tx_sign_invariant` -> `0003_focus_policy_reassignment_audit` -> `0004_focus_persisted_duration_bounds`) → `check` → `downgrade -1` (`0004` -> `0003`) → `upgrade head` (`0003` -> `0004`) → `check` → `No new upgrade operations detected.` (`exit 0` on all 5 Alembic commands).
- **Warnings (`257` expected in full `pytest -v`, non-blocking):**
  - `1` × `StarletteDeprecationWarning` (`fastapi/testclient.py:1`: `httpx` vs `httpx2`).
  - `246` × `SAWarning` (`contextlib.py:144`: `123` × `uq_entertainment_sessions_single_open` and `123` × `uq_focus_sessions_single_open` skipped reflection across test DB fixtures).
  - `6` × `SAWarning` (`migrations/env.py:98`) and `4` × `UserWarning` (`alembic/ddl/impl.py:859`) during `alembic check` inside DB/migration tests.

---

## Run #12 — Milestone 2 Stage 4 Verification (`2026-12-19`, Local)

- **Branch / Interpreter:** `feat/005-milestone2-stage4-reward-policy` · Python `3.12.13` (`.venv`) · **Execution Environment:** Local only (no GitHub Actions CI checks configured on repository).
- **Commands Executed:**
  ```powershell
  cd backend
  ..\.venv\Scripts\pytest.exe -v tests/test_reward_engine.py
  ..\.venv\Scripts\pytest.exe -v tests/test_policy.py
  ..\.venv\Scripts\pytest.exe -v tests/test_database.py
  ..\.venv\Scripts\pytest.exe -v
  ..\.venv\Scripts\pip.exe check
  # Temporary SQLite DB online Alembic upgrade/check/downgrade/re-upgrade (cleaned up afterward):
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ..\.venv\Scripts\alembic.exe downgrade -1
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ```
- **Outcome:**
  - Focused reward calculator suite (`tests/test_reward_engine.py`): **40 passed, 0 failed** (`0` warnings) in `0.29s`.
  - Focused policy service/API/concurrency suite (`tests/test_policy.py`): **34 passed, 0 failed** (`69` expected warnings) in `3.30s`.
  - Focused database & Migration `0003` suite (`tests/test_database.py`): **16 passed, 0 failed** (`36` expected warnings) in `1.57s`.
  - Complete backend suite (`pytest -v`): **207 passed, 0 failed** (`195` expected warnings) in `8.93s`:
    - `tests/test_core.py`: **36 passed**
    - `tests/test_database.py`: **16 passed**
    - `tests/test_idempotency.py`: **16 passed**
    - `tests/test_lifespan_and_dependencies.py`: **11 passed**
    - `tests/test_policy.py`: **34 passed**
    - `tests/test_reward_engine.py`: **40 passed**
    - `tests/test_security.py`: **22 passed**
    - `tests/test_wallet.py`: **32 passed**
- **Dependency & Migration Verification (Local):**
  - `..\.venv\Scripts\pip.exe check` → `No broken requirements found.` (`exit 0`).
  - Temporary SQLite DB `..\.venv\Scripts\alembic.exe upgrade head` (`89e152c6d99e` -> `0002_wallet_tx_sign_invariant` -> `0003_focus_policy_reassignment_audit`) → `check` → `downgrade -1` (`0003` -> `0002`) → `upgrade head` (`0002` -> `0003`) → `check` → `No new upgrade operations detected.` (`exit 0` on all 5 Alembic commands).
- **Warnings (`195` expected in full `pytest -v`, non-blocking):**
  - `1` × `StarletteDeprecationWarning` (`fastapi/testclient.py:1`: `httpx` vs `httpx2`).
  - `184` × `SAWarning` (`contextlib.py:144`: `92` × `uq_entertainment_sessions_single_open` and `92` × `uq_focus_sessions_single_open` skipped reflection across test DB fixtures).
  - `6` × `SAWarning` (`migrations/env.py:98`) and `4` × `UserWarning` (`alembic/ddl/impl.py:859`) during `alembic check` inside Migration/alembic DB tests.

---

## Run #11 — PR #4 Transaction-Boundary UUIDv4 Validation Fix (`2026-12-19`, Local)

- **Branch / Interpreter:** `feat/004-milestone2-stage3-wallet-ledger` · Python `3.12.13` (`.venv`) · **Execution Environment:** Local only (no GitHub Actions CI checks configured on repository).
- **Commands Executed:**
  ```powershell
  cd backend
  ..\.venv\Scripts\pytest.exe -v tests/test_wallet.py
  ..\.venv\Scripts\pytest.exe -v
  ..\.venv\Scripts\pip.exe check
  # Temporary SQLite DB online Alembic check (cleaned up afterward):
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ```
- **Outcome:**
  - Focused wallet suite (`tests/test_wallet.py`): **32 passed, 0 failed** (`65` expected warnings) in `3.67s`.
  - Complete backend suite (`pytest -v`): **130 passed, 0 failed** (`119` expected warnings) in `6.02s`:
    - `tests/test_core.py`: **36 passed**
    - `tests/test_database.py`: **13 passed**
    - `tests/test_idempotency.py`: **16 passed**
    - `tests/test_lifespan_and_dependencies.py`: **11 passed**
    - `tests/test_security.py`: **22 passed**
    - `tests/test_wallet.py`: **32 passed** (proves `earn_credits()` rejects invalid/non-v4 `focus_session_id` and `policy_id` before `immediate_transaction` is entered, and `earn_credits_in_tx()` validates IDs before repository lookups).
- **Dependency & Migration Verification (Local):**
  - `..\.venv\Scripts\pip.exe check` → `No broken requirements found.` (`exit 0`)
  - `..\.venv\Scripts\alembic.exe upgrade head` & `..\.venv\Scripts\alembic.exe check` against temporary SQLite DB → `No new upgrade operations detected.` (`exit 0`, zero new migrations).
- **Warnings (`119` expected, non-blocking):**
  - `1` × `StarletteDeprecationWarning` (`fastapi/testclient.py:1`: `httpx` vs `httpx2`).
  - `110` × `SAWarning` (`contextlib.py:144`: `55` × `uq_entertainment_sessions_single_open` and `55` × `uq_focus_sessions_single_open` skipped reflection during SQLite `batch_alter_table` across test DB fixtures).
  - `4` × `SAWarning` (`migrations/env.py:98`) and `4` × `UserWarning` (`alembic/ddl/impl.py:859`) during `alembic check`.

---

## Run #10 — Milestone 2 Stage 3 PR #4 Review Corrections Suite (`2026-12-19`, Local)

- **Branch / Interpreter:** `feat/004-milestone2-stage3-wallet-ledger` · Python `3.12.13` (`.venv`) · **Execution Environment:** Local only (no GitHub Actions CI checks configured on repository).
- **Commands Executed:**
  ```powershell
  cd backend
  ..\.venv\Scripts\pytest.exe -v tests/test_wallet.py
  ..\.venv\Scripts\pytest.exe -v
  ..\.venv\Scripts\pip.exe check
  # Temporary SQLite DB online Alembic check (cleaned up afterward):
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ```
- **Outcome:**
  - Focused wallet suite (`tests/test_wallet.py`): **31 passed, 0 failed** (`63` expected warnings) in `3.51s`.
  - Complete backend suite (`pytest -v`): **129 passed, 0 failed** (`117` expected warnings) in `5.40s`:
    - `tests/test_core.py`: **36 passed**
    - `tests/test_database.py`: **13 passed**
    - `tests/test_idempotency.py`: **16 passed**
    - `tests/test_lifespan_and_dependencies.py`: **11 passed**
    - `tests/test_security.py`: **22 passed**
    - `tests/test_wallet.py`: **31 passed** (adds 10 parameterized malformed/non-v4 `focus_session_id`/`policy_id` pre-DB validation tests, changed-amount permanent replay consistency regression test, and `CreditLotResponse` `status`-omission check).
- **Dependency & Migration Verification (Local):**
  - `..\.venv\Scripts\pip.exe check` → `No broken requirements found.` (`exit 0`)
  - `..\.venv\Scripts\alembic.exe upgrade head` & `..\.venv\Scripts\alembic.exe check` against temporary SQLite DB → `No new upgrade operations detected.` (`exit 0`, zero new migrations).
- **Warnings (`117` expected, non-blocking):**
  - `1` × `StarletteDeprecationWarning` (`fastapi/testclient.py:1`: `httpx` vs `httpx2`).
  - `108` × `SAWarning` (`contextlib.py:144`: `54` × `uq_entertainment_sessions_single_open` and `54` × `uq_focus_sessions_single_open` skipped reflection during SQLite `batch_alter_table` across test DB fixtures).
  - `4` × `SAWarning` (`migrations/env.py:98`) and `4` × `UserWarning` (`alembic/ddl/impl.py:859`) during `alembic check`.

---

## Run #9 — Milestone 2 Stage 3 Wallet Ledger, Earning, Expiry & Read-Only APIs Suite (`2026-12-19`)

- **Branch / Interpreter:** `feat/004-milestone2-stage3-wallet-ledger` · Python `3.12.13` (`.venv`)
- **Commands Executed:**
  ```powershell
  cd backend
  ..\.venv\Scripts\pytest.exe -v
  ..\.venv\Scripts\pip.exe check
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ```
- **Outcome:**
  - Complete backend suite: **119 passed, 0 failed** (`97` expected warnings) in `5.55s`
    - `tests/test_core.py`: **36 passed**
    - `tests/test_database.py`: **13 passed**
    - `tests/test_idempotency.py`: **16 passed**
    - `tests/test_lifespan_and_dependencies.py`: **11 passed**
    - `tests/test_security.py`: **22 passed**
    - `tests/test_wallet.py`: **21 passed** (earning, cap clamping, zero-credit omission, negative/bool rejection, policy provenance, atomic rollback, permanent idempotency across 7-day cache pruning, `threading.Barrier(4)` concurrent earn & expiry tests, selective `IntegrityError` translation vs unrelated `IntegrityError` propagation, expiry boundary/partial/zero-remaining tests, accounting reconciliation, strictly read-only `GET /api/v1/wallet` & `GET /api/v1/wallet/transactions` with zero DB writes/pruning, `500 INTERNAL_ERROR` on missing active policy, and security middleware protection)
- **Dependency & Migration Verification:**
  - `..\.venv\Scripts\pip.exe check` → `No broken requirements found.` (`exit 0`)
  - `..\.venv\Scripts\alembic.exe upgrade head` & `..\.venv\Scripts\alembic.exe check` against temporary SQLite DB (`No new upgrade operations detected.`) exited `0`.
- **Warnings (`97` expected, non-blocking):**
  - `1` × `StarletteDeprecationWarning` (`fastapi/testclient.py:1`: `httpx` vs `httpx2`).
  - `88` × `SAWarning` (`contextlib.py:144`: `44` × `uq_entertainment_sessions_single_open` and `44` × `uq_focus_sessions_single_open` skipped reflection during SQLite `batch_alter_table` across test DB fixtures).
  - `4` × `SAWarning` (`migrations/env.py:98`) and `4` × `UserWarning` (`alembic/ddl/impl.py:859`) during `alembic check`.

---

## Run #8 — PR #3 Concurrent Startup Test Correction Suite (`2026-12-19`)

- **Branch / Interpreter:** `feat/003-milestone2-stage2-app-lifecycle-idempotency` · Python `3.12.13` (`.venv`)
- **Commands Executed:**
  ```powershell
  cd backend
  ..\.venv\Scripts\pytest.exe -v tests/test_lifespan_and_dependencies.py -k "concurrent_startup"
  # Also repeated 10x sequentially to verify zero flakiness (10/10 passed)
  ..\.venv\Scripts\pytest.exe -v
  ```
- **Outcome:**
  - Independent concurrency test: **1 passed** (10 deselected) in `1.89s` (plus `10/10` repeat pass using `threading.Barrier(4)` and 4 independent `build_engine(..., busy_timeout_ms=5000)` instances).
  - Complete backend suite: **98 passed, 0 failed** (`55` warnings) in `4.67s`
    - `tests/test_core.py`: **36 passed**
    - `tests/test_database.py`: **13 passed**
    - `tests/test_idempotency.py`: **16 passed**
    - `tests/test_lifespan_and_dependencies.py`: **11 passed**
    - `tests/test_security.py`: **22 passed**
- **Dependency & Migration Verification:**
  - `..\.venv\Scripts\pip.exe check` → `No broken requirements found.` (`exit 0`)
  - `..\.venv\Scripts\alembic.exe -x db_url=... upgrade head` and `alembic check` (`No new upgrade operations detected.`) exited `0`.
- **Warnings (`55` expected, non-blocking):**
  - `1` × `StarletteDeprecationWarning` (`fastapi/testclient.py:1`: `httpx` vs `httpx2`).
  - `46` × `SAWarning` (`contextlib.py:144`: `23` × `uq_entertainment_sessions_single_open` and `23` × `uq_focus_sessions_single_open` skipped reflection during SQLite `batch_alter_table`).
  - `4` × `SAWarning` (`migrations/env.py:98`) and `4` × `UserWarning` (`alembic/ddl/impl.py:859`) during `alembic check`.

---

## Run #7 — Milestone 2 Stage 2 Lifespan, Dependencies, Policy Init & Idempotency Suite (`2026-12-19`)

- **Branch / Interpreter:** `feat/003-milestone2-stage2-app-lifecycle-idempotency` · Python `3.12.13` (`.venv`)
- **Command Executed:**
  ```powershell
  cd backend
  ..\.venv\Scripts\pytest.exe -v
  ```
- **Outcome:** **98 passed, 0 failed** (55 warnings) in `13.37s`
  - `tests/test_core.py`: **36 passed**
  - `tests/test_database.py`: **13 passed**
  - `tests/test_idempotency.py`: **16 passed** (UUIDv4 validation/normalization, invalid/padded/non-v4 rejections, deterministic SHA-256 payload/target/operation hashing, replay vs `409 IDEMPOTENCY_KEY_CONFLICT`, deterministic UTC 7-day boundary pruning on write paths only, and transaction rollback removing both business writes and `IdempotencyRecord`)
  - `tests/test_lifespan_and_dependencies.py`: **11 passed** (lifespan engine creation/disposal on shutdown & unmigrated startup failure, multi-app isolation, default `RewardPolicy` empty seed/restart preservation/inactive-only failure/multi-active failure/4-thread concurrency/rollback, and `app.state` DB dependency reuse/teardown/missing-state checks)
  - `tests/test_security.py`: **22 passed**
- **Warnings (55 expected, non-blocking):**
  - `1` × `StarletteDeprecationWarning` (`fastapi/testclient.py:1`): `httpx` vs `httpx2` notice from `starlette 1.11.1`.
  - `46` × `SAWarning` (`contextlib.py:144`): `23` × `uq_entertainment_sessions_single_open` and `23` × `uq_focus_sessions_single_open` during SQLite `batch_alter_table` reflection across DB/lifespan/idempotency test fixtures (`10` in `test_database.py`, `3` in `test_idempotency.py`, `10` in `test_lifespan_and_dependencies.py`).
  - `4` × `SAWarning` (`migrations/env.py:98`) and `4` × `UserWarning` (`alembic/ddl/impl.py:859`) during `alembic check`.

---

## Run #6 — PR #2 Offline-Mode Guard Regression Suite (`2026-12-19`)

- **Branch / Interpreter:** `feat/002-milestone2-stage1-db-hardening` · Python `3.12.13` (`.venv`)
- **Command Executed:**
  ```powershell
  cd backend
  ..\.venv\Scripts\pytest.exe -v
  ```
- **Outcome:** **71 passed, 0 failed** (29 warnings) in `3.20s`
  - `tests/test_core.py`: **36 passed**
  - `tests/test_database.py`: **13 passed** (includes `test_migration_0002_rejects_offline_sql_generation_clearly` verifying `command.upgrade(..., "head", sql=True)` raises clear online-only `RuntimeError` without emitting `0002` DDL/version update, alongside all populated, invalid-data, FK-restore-failure, and runtime constraint tests)
  - `tests/test_security.py`: **22 passed**
- **Dependency, Online & Offline Migration CLI Verification:**
  - `..\.venv\Scripts\pip.exe check` → `No broken requirements found.` (`exit 0`)
  - Online sequence (`upgrade head`, `check`, `downgrade -1`, `upgrade head`, `downgrade base`, `upgrade head`, `check` on temporary SQLite DB, cleaned up afterward) → all exited `0` (`No new upgrade operations detected.`).
  - Offline SQL generation (`..\.venv\Scripts\alembic.exe -x db_url=sqlite:///:memory: upgrade head --sql`) → exited `1` with explicit `RuntimeError: Migration 0002_wallet_tx_sign_invariant requires online execution because it validates existing wallet_transactions rows before applying the CHECK constraint. Offline SQL generation cannot perform this validation. Run alembic upgrade head against the target SQLite database.`
- **Warnings (29 expected, non-blocking):**
  - `1` × `StarletteDeprecationWarning` (`fastapi/testclient.py:1`): `httpx` vs `httpx2` notice from `starlette 1.11.1`.
  - `20` × `SAWarning` (`contextlib.py:144`): `10` × `uq_entertainment_sessions_single_open` and `10` × `uq_focus_sessions_single_open` during SQLite `batch_alter_table` reflection across migration tests.
  - `4` × `SAWarning` (`migrations/env.py:98`): reflection skips those two expression-based partial unique indexes during `alembic check`.
  - `4` × `UserWarning` (`alembic/ddl/impl.py:859`): Alembic skips expression-index comparison during `alembic check`.

---

## Run #5 — Milestone 2 Stage 1 Database & Migration Hardening Suite (`2026-12-19`)

- **Branch / Interpreter:** `feat/002-milestone2-stage1-db-hardening` · Python `3.12.13` (`.venv`)
- **Command Executed:**
  ```powershell
  cd backend
  ..\.venv\Scripts\pytest.exe -v
  ```
- **Outcome:** **70 passed, 0 failed** (29 warnings) in `6.00s`
  - `tests/test_core.py`: **36 passed** (adds `sqlite+pysqlite:///` acceptance plus rejection of `sqlite+aiosqlite:///...`, `postgresql://...`, `postgresql+psycopg://...`, and `mysql+pymysql://...` alongside existing settings/UTC/UUID tests)
  - `tests/test_database.py`: **12 passed** (runtime `build_engine()` async/non-SQLite guard; `ck_wallet_transactions_sign` runtime enforcement; `FocusSession.review_audits` `delete-orphan` removal + FK parent delete block; populated Migration `0002` `upgrade`/`check`/`downgrade`/`upgrade` verifying row survival, `PRAGMA foreign_key_check == []`, `PRAGMA foreign_keys == 1`, all 4 `wallet_transactions` indexes including partial `WHERE` clauses, and all FKs/`CHECK`s; invalid historical `wallet_transactions` failure/rollback without mutation; `env.py` FK-restoration-failure invalidation & engine disposal test; plus existing Milestone 1 pragma/concurrency tests)
  - `tests/test_security.py`: **22 passed** (existing safe/mutating/unknown HTTP method, CSRF, CORS, and trusted-local-service checks)
- **Dependency & Migration Verification:**
  - `..\.venv\Scripts\pip.exe check` → `No broken requirements found.` (`exit 0`)
  - `alembic upgrade head`, `alembic check` (`No new upgrade operations detected.`), `alembic downgrade -1`, `alembic upgrade head`, `alembic downgrade base`, `alembic upgrade head`, `alembic check` against temporary SQLite DB (`backend/data/tymora_stage1_verify.db`, cleaned up afterward) all exited with code `0`.
- **Warnings (29 expected, non-blocking):**
  - `1` × `StarletteDeprecationWarning` (`fastapi/testclient.py:1`): `httpx` vs `httpx2` notice from `starlette 1.11.1`.
  - `20` × `SAWarning` (`contextlib.py:144`): `10` × `uq_entertainment_sessions_single_open` and `10` × `uq_focus_sessions_single_open` during SQLite `batch_alter_table` reflection across migration tests.
  - `4` × `SAWarning` (`migrations/env.py:98`): reflection skips those two expression-based partial unique indexes during `alembic check`.
  - `4` × `UserWarning` (`alembic/ddl/impl.py:859`): Alembic skips expression-index comparison during `alembic check`.

---

## Run #4 — PR #1 Review Corrections Suite (`2026-12-19`)

- **Branch / Interpreter:** `feat/001-backend-foundation` · Python `3.12.13` (`.venv`)
- **Command Executed:**
  ```powershell
  cd backend
  ..\.venv\Scripts\pytest.exe -v
  ```
- **Outcome:** **57 passed, 0 failed** (5 warnings) in `2.34s`
  - `tests/test_core.py`: **30 passed** (settings defaults/overrides, SQLAlchemy `make_url` database URL validation accepting valid SQLite URLs unchanged and rejecting malformed/driverless/empty-SQLite URLs, invalid host/port/log-level/wildcard rejections, UTC utilities, UUID utilities)
  - `tests/test_database.py`: **5 passed** (Alembic `upgrade head` + `alembic check` + `sqlite_master` verification, SQLite `WAL` / `foreign_keys` / `busy_timeout` pragmas, commit & rollback, 4-thread concurrent `BEGIN IMMEDIATE` serialization, FK & partial unique constraint enforcement)
  - `tests/test_security.py`: **22 passed** (safe `GET`/`HEAD`/`OPTIONS`, invalid `Host` rejection, `POST`/`PUT`/`PATCH`/`DELETE` CSRF checks, unknown methods `PROPFIND`/`CUSTOM`/`TRACE` `403` then `405`, missing/invalid `Origin`, `cross-site`/`none` `Sec-Fetch-Site`, allowed/rejected CORS, non-browser safe `GET` & trusted local service separation)
- **Dependency & Migration Verification:**
  - `pip check` → `No broken requirements found.`
  - `alembic upgrade head`, `alembic check` (`No new upgrade operations detected.`), `alembic downgrade base`, and `alembic upgrade head` against temporary SQLite DB (`backend/data/tymora_mig_check.db`, cleaned up afterward) all exited with code `0`.
- **Warnings (5 non-blocking):**
  1. `StarletteDeprecationWarning` (`fastapi/testclient.py:1`): `httpx` vs `httpx2` notice from `starlette 1.11.1`.
  2–3. `SAWarning` (`migrations/env.py:64`): SQLAlchemy skips reflecting the two `(1)` expression-based partial unique indexes (`uq_entertainment_sessions_single_open`, `uq_focus_sessions_single_open`).
  4–5. `UserWarning` (`alembic/ddl/impl.py:859`): Alembic skips comparison of those two SQLite expression-based indexes during `command.check()`.

---

## Run #3 — Milestone 1 Security Hardening Suite (`2026-12-19`)

- `pytest -v` → **49 passed, 0 failed** (5 warnings) in `2.27s`.

## Run #2 — Live Server & Alembic CLI Verification (`2026-12-19`)

- Started `uvicorn app.main:app --host 127.0.0.1 --port 8000` and queried `GET http://127.0.0.1:8000/api/v1/health` → `{"status":"ok","service":"tymora","version":"0.1.0"}` (`200 OK`).

## Run #1 — Initial Milestone 1 Suite (`2026-12-19`)

- `pytest -v` → **38 passed, 0 failed** (5 warnings) in `3.64s`.

## Run #20 — Milestone 3 Stage 3.3 PR B T1 Database Foundation (`2026-12-24`, Local)

- **Branch:** `feat/m3-stage-3-3-pr-b-database-foundation` (based on post-PR-A `main` commit `e7026ddd73737387709840d71d0e27d47fa356dc125ca0c7ccba49c8bd25a91e`).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `pytest 9.2.0`, SQLAlchemy `2.1.10`, Alembic `1.20.1`, SQLite `3.53.1` (`WAL`, `foreign_keys=1`, `busy_timeout=5000`). No runtime or development dependency was changed. No GitHub Actions CI is configured.
- **Commands Executed (from `backend/`):**
  ```powershell
  ..\.venv\Scripts\python.exe -m pip check
  ..\.venv\Scripts\pytest.exe -q
  $env:TYMORA_DATABASE_URL = "sqlite:///.../pr_b_migration_check.db"
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ..\.venv\Scripts\alembic.exe downgrade -1
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ..\.venv\Scripts\alembic.exe downgrade base
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ```
- **Outcome:**
  - Single-process `pytest -q` → **`336 passed, 0 failed`** (`472 warnings`) in `128.77s` (`exit 0`). Includes `24` database tests, `19` Migration `0006` tests, and `12` Migration `0007` tests (including `5` parametrized non-hex/uppercase/length/newline rejection tests across all `5` SHA-256 hex columns and `1` entity-existence FK test for `session_commands` and `lease_recovery_audits`).
  - `python -m pip check` → `No broken requirements found.` (`exit 0`).
  - Initial PR B validation ran the full Alembic lifecycle (`upgrade head -> check -> downgrade -1 -> upgrade head -> check -> downgrade base -> upgrade head -> check`); after review fixes, re-ran `upgrade head -> check -> downgrade -1 -> upgrade head -> check` — all exited `0`, and every `alembic check` reported `No new upgrade operations detected.`
  - SQLite pragma & FK verification against fresh head (`0007_stage_3_3_agent_commands_and_recovery`): `journal_mode=wal`, `foreign_keys=1`, `busy_timeout=5000`, `PRAGMA foreign_key_check == []`, `29` tables (excluding `alembic_version`), and every FK on the 11 entertainment/Stage 3.3 tables uses `ON DELETE NO ACTION`.
  - Migration `0007` tests verify historical row/index preservation, online-only upgrade/downgrade, sequence overflow rejection without schema mutation, lowercase 64-char hex SHA-256 CHECK constraints (including nullable `entertainment_session_leases.target_snapshot_hash`), entity-existence FKs, the D3 non-NULL `target_action` guard, safe empty-schema downgrade, and refusal to downgrade when Stage 3.3 data exists.
- **Warnings:** SQLAlchemy warns that SQLite cannot reflect the two existing expression-based indexes (`uq_entertainment_sessions_single_open`, `uq_focus_sessions_single_open`) during metadata comparison; those indexes are explicitly checked for exact preservation by the Migration `0007` regression test. Also observed `StarletteDeprecationWarning` (`httpx`/`starlette.testclient`) and 15 legacy Python `3.12` SQLite datetime adapter deprecation warnings in `test_database.py`.

## Run #21 — Milestone 3 Stage 3.3 PR C T2 + T3 Enrollment & Cryptographic Security (`2026-12-24`, Local)

- **Branch:** `feat/m3-stage-3-3-pr-c-enrollment-crypto-security` (based on post-PR-B `main` commit `a230614c2a5f0b641a83a3c10d50889c1db126a8a7b774f28e96adbb04088252`).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `cryptography 51.0.1`, `pytest 9.2.0`, SQLAlchemy `2.1.10`, Alembic `1.20.1`, SQLite `3.53.1` (`WAL`, `foreign_keys=1`, `busy_timeout=5000`). Added pinned `cryptography==51.0.1` to `backend/requirements.txt` (no separate JCS dependency per **D5**). No GitHub Actions CI is configured.
- **Commands Executed (from `backend/`):**
  ```powershell
  ..\.venv\Scripts\python.exe -m pip check
  ..\.venv\Scripts\pytest.exe -q
  $env:TYMORA_DATABASE_URL = "sqlite:///.../pr_c_migration_check.db"
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ..\.venv\Scripts\alembic.exe downgrade -1
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ```
- **Outcome:**
  - `python -m pip check` → `No broken requirements found.` (`exit 0`).
  - Single-process `pytest -q` → **`371 passed, 0 failed`** (`494 warnings`, `98.28s`, `exit 0`). Includes `26` new T3 tests (`test_crypto_jcs_and_keys.py`, incl. raw CR/LF rejection and `%0A`/`%0D` preservation) and `9` new T2/T3 integration tests (`test_enrollment_and_agent_auth.py`, incl. browser-only `GET /api/v1/devices` with `allow_trusted_local_services` both `False` and `True`, and bounded rate-limiter pruning/eviction + separate source/token limiters), covering exact LF-terminated domain separators (`16`/`22`/`24` bytes), deterministic RFC 8785 JCS vectors (UTF-16 ordering, raw UTF-8, unescaped `/`, canonical escaping, unpaired surrogates, safe int bounds `-(2^53 - 1)`..`+(2^53 - 1)`, float/`Decimal`/`NaN`/±Inf rejection), AES-256-GCM auth/AAD/key failures, Ed25519 certs & revocation lists, Windows DPAPI round-trip/corruption, fail-closed `development`/`production` startup, one-time D4/D7 enrollment (no mandatory `Idempotency-Key`, no HMAC, no caching, `threading.Barrier(4)`, CLI lost-response recovery, log secrecy), exact `GET /api/v1/devices` schema/ordering, revocation idempotency/conflict, route-class isolation blocking `TYMORA_ALLOW_TRUSTED_LOCAL_SERVICES` bypass, HMAC canonical bytes/skew/replay/pre-handler nonce commit, and hard-blocked compromised devices.
  - Alembic lifecycle (`upgrade head -> check -> downgrade -1 -> upgrade head -> check`) exited `0` (`ALEMBIC_EXITS=0,0,0,0,0`); every `alembic check` reported `No new upgrade operations detected.`
- **Legacy test fixes:** Fixed `test_focus_debt_settlement.py` (`app_env="test"` → `env="test"`) and `test_wallet_fifo_reservations.py` (added missing `env="test"`) after D6 fail-closed startup caught both silently defaulting to `env="development"`. Updated `test_debt_api.py` route-boundary check to permit `/api/v1/agent/enrollments` only (still rejecting all PR D–H routes).
- **Warnings:** Pre-existing SQLAlchemy/Alembic `SAWarning`/`UserWarning` on the two expression-based indexes (`uq_entertainment_sessions_single_open`, `uq_focus_sessions_single_open`), `StarletteDeprecationWarning` (`httpx`), and `15` legacy Python `3.12` SQLite datetime adapter deprecation warnings in `test_database.py`.

## Run #22 — Milestone 3 Stage 3.3 PR D T4 Targets & Session Lifecycle (`2026-12-24`, Local)

- **Branch:** `feat/m3-stage-3-3-pr-d-targets-session-lifecycle` (based on post-PR-C `main` commit `b0cb31d95f589deb58776f8899638e90cc6ffa9074727239a14eeb5275756945`).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `cryptography 51.0.1`, `pytest 9.2.0`, SQLAlchemy `2.1.10`, Alembic `1.20.1`, SQLite `3.53.1` (`WAL`, `foreign_keys=1`, `busy_timeout=5000`). No new migration or dependency added. No GitHub Actions CI is configured.
- **Commands Executed (from `backend/`):**
  ```powershell
  ..\.venv\Scripts\python.exe -m pip check
  ..\.venv\Scripts\pytest.exe -q
  $env:TYMORA_DATABASE_URL = "sqlite:///.../pr_d_migration_check.db"
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ..\.venv\Scripts\alembic.exe downgrade -1
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ```
- **Outcome:**
  - `python -m pip check` → `No broken requirements found.` (`exit 0`).
  - Single-process `pytest -q` → **`392 passed, 0 failed`** (`536 warnings`, `109.67s`, `exit 0`). Includes `15` target/snapshot tests (`test_targets.py`, incl. disabled-only add/update/remove preserving version/hash/snapshot while identical full configs remain zero-write no-ops) and `6` entertainment session/D1 resume tests (`test_entertainment_sessions.py`, incl. single-open DB index rejection and deterministic `/current` selection on historical multi-open rows).
  - Alembic lifecycle (`upgrade head -> check -> downgrade -1 -> upgrade head -> check`) + FK/pragma script exited `0` (`ALEMBIC_EXITS=0,0,0,0,0,FK=0`), `No new upgrade operations detected.`, `PRAGMA foreign_key_check == []`, `foreign_keys=1`, `journal_mode=wal`, `busy_timeout=5000`.
- **Route boundary update:** Updated `test_debt_api.py` route-boundary assertion to allow the exact PR C + PR D routes while still asserting zero `entertainment-policy`, `/pause`, `/stop`, `/recovery/waive`, or other `/agent/*` routes exist.
- **Warnings:** Pre-existing SQLAlchemy/Alembic `SAWarning`/`UserWarning` on the two expression-based indexes (`uq_entertainment_sessions_single_open`, `uq_focus_sessions_single_open`), `StarletteDeprecationWarning` (`httpx`), and `15` legacy Python `3.12` SQLite datetime adapter deprecation warnings in `test_database.py`.

## Run #23 — Milestone 3 Stage 3.3 PR E T5 Sequential Lease Engine (`2026-12-24`, Local)

- **Branch:** `feat/m3-stage-3-3-pr-e-sequential-lease-engine` (based on post-PR-D `main` commit `0e96818c52b0fb3a67daff73db5e193bb6a696e5e733cc27b9400cec870f643c`).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `cryptography 51.0.1`, `pytest 9.2.0`, SQLAlchemy `2.1.10`, Alembic `1.20.1`, SQLite `3.53.1` (`WAL`, `foreign_keys=1`, `busy_timeout=5000`). No new migration or dependency added. No GitHub Actions CI is configured.
- **Commands Executed (from `backend/`):**
  ```powershell
  ..\.venv\Scripts\python.exe -m pip check
  ..\.venv\Scripts\pytest.exe -q
  $env:TYMORA_DATABASE_URL = "sqlite:///.../pr_e_rev1_migration_check.db"
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ..\.venv\Scripts\alembic.exe downgrade -1
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ```
- **Outcome (updated after PR #25 independent review corrections):**
  - `python -m pip check` → `No broken requirements found.` (`exit 0`).
  - Single-process `pytest -q` → **`415 passed, 0 failed`** (`580 warnings`, `234.93s`, `exit 0`). Includes `22` T5 lease engine tests in `test_agent_leases.py` (`12` initial T5 tests plus `10` review-correction tests covering: forbidden caller-supplied timestamp params on `reserve_credits_for_lease_in_tx`, `reserve_bounded_credits_for_lease_in_tx`, and `issue_extension_lease_in_tx`; single trusted clock read under a ticking `wallet_service.utc_now` matching persisted DB timestamps and signed Ed25519 contract timestamps; credit-lot expiry `29s`/`30s`/`31s` boundaries plus sub-second `<1s` and exact `now == lot.expires_at` fail-closed behavior with clean `409` rollback and subsequent materialization; extension lease blocking `release`/`revoke` while `active` or `unsettled_missing` with `409 LEASE_UNRECONCILED` and zero debt, accepted settlement + idempotent duplicate replay without double-counting, post-settlement `release`/`revoke` returning `409 EXTENSION_NOT_AVAILABLE` on renewal with zero extra debt, fail-closed `409 INVALID_STATE_TRANSITION` against pre-existing non-active `released`/`revoked` authorization state, and `0s` extension report + partial release) plus `2` revocation-list startup fail-closed assertions in `test_crypto_jcs_and_keys.py`.
  - Alembic lifecycle (`upgrade head -> check -> downgrade -1 -> upgrade head -> check`) + FK/pragma script exited `0` (`ALEMBIC_EXITS=0,0,0,0,0,FK=0`), `No new upgrade operations detected.`, `journal_mode=wal`, `foreign_keys=1`, `busy_timeout=5000`, `fk_check=[]`, `table_count=29`.
- **Route boundary update:** Updated `test_debt_api.py` route-boundary assertion to allow the exact PR C + PR D + PR E routes (`/api/v1/agent/enrollments`, `/api/v1/agent/state`, `/api/v1/agent/leases/renew`, `/api/v1/agent/leases/{lease_id}/report`) while still asserting zero PR F–H routes exist.
- **Warnings:** Pre-existing SQLAlchemy/Alembic `SAWarning`/`UserWarning` on the two expression-based indexes (`uq_entertainment_sessions_single_open`, `uq_focus_sessions_single_open`), `StarletteDeprecationWarning` (`httpx`), and `15` legacy Python `3.12` SQLite datetime adapter deprecation warnings in `test_database.py`.

## Run #24 — Milestone 3 Stage 3.3 PR F T6 Durable Pause/Stop Commands (`2026-12-24`, Local)

- **Branch:** `feat/m3-stage-3-3-pr-f-durable-pause-stop` (based on post-PR-E `main` commit `09c2c85e6663892d79cf349fbf7b9dceafdcc1ecd9998c4007f11355739286df`).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `cryptography 51.0.1`, `pytest 9.2.0`, SQLAlchemy `2.1.10`, Alembic `1.20.1`, SQLite `3.53.1` (`WAL`, `foreign_keys=1`, `busy_timeout=5000`). No new migration or dependency added. No GitHub Actions CI is configured.
- **Commands Executed (from `backend/`):**
  ```powershell
  ..\.venv\Scripts\python.exe -m pip check
  ..\.venv\Scripts\pytest.exe -q
  $env:TYMORA_DATABASE_URL = "sqlite:///.../pr_f_migration_check.db"
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ..\.venv\Scripts\alembic.exe downgrade -1
  ..\.venv\Scripts\alembic.exe upgrade head
  ..\.venv\Scripts\alembic.exe check
  ```
- **Outcome (updated after PR #26 revoked-device command-creation fix):**
  - `python -m pip check` → `No broken requirements found.` (`exit 0`).
  - Single-process `pytest -q` → **`424 passed, 0 failed`** (`598 warnings`, `139.16s`, `exit 0`). Includes `9` T6 command tests in `test_session_commands.py` (original `7` plus `2` parametrized `decommission`/`compromise` tests verifying new Pause/Stop commands and supersession attempts on revoked devices return `403 DEVICE_REVOKED` with zero DB mutations while valid same-key retries of existing pre-revocation commands continue to replay cleanly).
  - Alembic lifecycle (`upgrade head -> check -> downgrade -1 -> upgrade head -> check`) + FK/pragma script exited `0` (`ALEMBIC_EXITS=0,0,0,0,0,FK=0`), `No new upgrade operations detected.`, `journal_mode=wal`, `foreign_keys=1`, `busy_timeout=5000`, `fk_check=[]`, `table_count=29`.
- **Route boundary updates:** Updated `test_debt_api.py` to allow the exact PR C–F routes and `test_entertainment_sessions.py` to verify `/pause` and `/stop` return `422` without `Idempotency-Key` while PR G's `/recovery/waive` remains `404`.
- **Warnings:** Pre-existing SQLAlchemy/Alembic `SAWarning`/`UserWarning` on the two expression-based indexes (`uq_entertainment_sessions_single_open`, `uq_focus_sessions_single_open`), `StarletteDeprecationWarning` (`httpx`), and `15` legacy Python `3.12` SQLite datetime adapter deprecation warnings in `test_database.py`.

## Run #25 — Milestone 3 Stage 3.3 PR G T7 Recovery & Periodic Reconciler (`2026-12-25`, Local)

- **Branch:** `feat/m3-stage-3-3-pr-g-recovery-reconciler` (based on post-PR-F `main` commit `d1e6a2ae4ae80488ada3033f8484e2020f7bad3d9f649e85d862cc6412715f5c`).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `cryptography 51.0.1`, `pytest 9.2.0`, SQLAlchemy `2.1.10`, Alembic `1.20.1`, SQLite `3.53.1` (`WAL`, `foreign_keys=1`, `busy_timeout=5000`). No new migration or dependency added. No GitHub Actions CI is configured.
- **Commands Executed (from `backend/`):**
  ```powershell
  ..\.venv\Scripts\python.exe --version
  ..\.venv\Scripts\python.exe -m pip check
  ..\.venv\Scripts\pytest.exe -q
  # Temp-DB Alembic lifecycle via Python API (upgrade head -> check -> downgrade -1 -> upgrade head -> check) + PRAGMA checks
  ```
- **Outcome (updated after PR #27 startup scan #13 format checks):**
  - `python --version` → `Python 3.12.13`.
  - `python -m pip check` → `No broken requirements found.` (`exit 0`).
  - Single-process `pytest -q` → **`498 passed, 0 failed`** (`746 warnings`, `134.03s`, `exit 0`). Includes `74` T7 tests in `test_recovery_and_reconciler.py` (`70` prior plus `4` new parametrized read-only corruption fixtures for scan #13: uppercase `request_hash`, short `request_hash`, untrimmed `idempotency_key`, and non-`200` `response_status`, each verifying zero DB mutation on failure).
  - Alembic temp-DB lifecycle (`upgrade head -> check -> downgrade -1 -> upgrade head -> check`) + SQLite checks → `No new upgrade operations detected.`, `journal_mode=wal`, `foreign_keys=1`, `busy_timeout=5000`, `fk_violations=0`, `table_count=29`, `ALEMBIC_LIFECYCLE_OK` (`exit 0`).
- **Route boundary updates:** Updated `test_debt_api.py` to include `/api/v1/entertainment-sessions/{session_id}/recovery/waive` and `test_entertainment_sessions.py` to expect `422` (missing `Idempotency-Key`/payload) instead of `404` on `/recovery/waive`.
- **Warnings:** Pre-existing SQLAlchemy/Alembic `SAWarning`/`UserWarning` on the two expression-based indexes (`uq_entertainment_sessions_single_open`, `uq_focus_sessions_single_open`), `StarletteDeprecationWarning` (`httpx`), and `15` legacy Python `3.12` SQLite datetime adapter deprecation warnings in `test_database.py`.

## Run #26 — Milestone 3 Stage 3.3 PR H T8 Integration & Release Gate (`2026-12-26`, Local)

- **Branch:** `feat/m3-stage-3-3-pr-h-integration-release-gate` (based on post-PR-G `main` commit `f91ec9f04f58801e0760f8dc7d00cd85f9cded0b35d6620334d56ac98f9b35f3`).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `cryptography 51.0.1`, `pytest 9.2.0`, SQLAlchemy `2.1.10`, Alembic `1.20.1`, SQLite `3.53.1` (`WAL`, `foreign_keys=1`, `busy_timeout=5000`). Zero production code, migration, or dependency changes. **No GitHub Actions CI is configured.**
- **Commands Executed (from `backend/`):**
  ```powershell
  ..\.venv\Scripts\python.exe --version
  ..\.venv\Scripts\python.exe -m pip check
  ..\.venv\Scripts\pytest.exe -v tests/test_stage_3_3_integration.py
  ..\.venv\Scripts\pytest.exe -q
  # Temp-DB Alembic lifecycle via Python API (upgrade head -> check -> downgrade -1 -> upgrade head -> check) + PRAGMA checks
  ```
- **Outcome:**
  - `python --version` → `Python 3.12.13`.
  - `python -m pip check` → `No broken requirements found.` (`exit 0`).
  - `pytest -v tests/test_stage_3_3_integration.py` → **`4 passed, 0 failed`** (`9 warnings`, `3.19s`, `exit 0`), verifying: (1) full enrollment→target snapshot→session→`agent/state`→Ed25519+JCS+root-cert lease verification→Pause (`202` + ADR-010 block)→poll/ack/atomic complete→focus start/complete→resume→lease 2→Stop→atomic complete→wallet reconciliation→startup scan→log secrecy; (2) natural-expiry renewal D2 `INSUFFICIENT_CREDITS` cutoff→HTTP extension quote/confirm→extension lease→Pause-to-Stop supersession→reconciler `recovery_required` & `unsettled_missing`→owner Stop waiver releasing extension auth with zero `DebtLot`→late report/completion `409`→real `+8d` cache prune & permanent replay (`metrics_available: false`, `null` transient metrics)→startup scan; (3) `decommission` final-report grace + same-key retry vs `compromise` hard-block + D7 `inspect_enrollment_token_status()` + D4 replacement provenance (`replaces_device_id`/`replaced_device_id`, old device never reactivated) + idle reconciler ticks + clean lifespan shutdown before `engine.dispose()`; (4) all 12 strict Stage 3.3 owner operations (10 paths) + 6 HMAC agent operations route-isolation matrix with `allow_trusted_local_services=True` and absence of `FORBIDDEN_SECRET_KEYS` in `GET /api/v1/agent/state` and the 5 owner-facing read responses tested.
  - Single-process `pytest -q` → **`502 passed, 0 failed`** (`754 warnings`, `139.24s`, `exit 0`).
  - Alembic temp-DB lifecycle (`upgrade head -> check -> downgrade -1 -> upgrade head -> check`) + SQLite checks → `No new upgrade operations detected.`, `journal_mode=wal`, `foreign_keys=1`, `busy_timeout=5000`, `fk_violations=0`, `table_count=29`, `ALEMBIC_LIFECYCLE_OK` (`exit 0`).
- **Release/security audit:** Checked zero tracked `.pem`/`.key`/`.db`/`.sqlite`/`.env`/`.pfx`/`.p12` files, inspected `logger.*` call sites for secret material, confirmed exact 33 OpenAPI paths matching frozen contracts, and checked absence of `FORBIDDEN_SECRET_KEYS` keys in `GET /api/v1/agent/state` and the 5 tested owner-facing read responses (scoped check, not an exhaustive proof over untested responses/values).
- **Warnings:** Pre-existing SQLAlchemy/Alembic `SAWarning`/`UserWarning` on the two expression-based indexes (`uq_entertainment_sessions_single_open`, `uq_focus_sessions_single_open`), `StarletteDeprecationWarning` (`httpx`), and `15` legacy Python `3.12` SQLite datetime adapter deprecation warnings in `test_database.py`.

## Run #27 — Milestone 3 Stage 3.4 Implementation Batch 01: Slices F + G (`2026-12-26`, Local)

- **Branch:** `feat/m3-stage-3-4-agent-foundation-pair-fg` (based on merged `main` commit `b0252d351c07370b4a1301fe1984f762ce7e56f4381fbd247d77a4d284f8986c`, `PR #34`).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `pytest 9.2.0`, SQLite `3.53.1`. **No GitHub Actions CI is configured.**
- **Commands Executed:**
  ```powershell
  Push-Location windows_agent; ..\.venv\Scripts\python.exe -m pytest -v; Pop-Location
  .\.venv\Scripts\python.exe -m pytest -q backend/tests
  .\.venv\Scripts\python.exe -m pip check
  git diff --check
  ```
- **Outcome:**
  - Slice F (`windows_agent/tests/test_slice_f_lifecycle.py`): **`8 passed in 0.68s`** (incl. `@pytest.mark.windows` real Win32 named mutex acquisition/duplicate rejection/release and `python -m tymora_agent --once` subprocess clean exit).
  - Full Windows agent suite (`windows_agent/`, Slices F + G): **`16 passed in 1.00s`** (exit `0`), incl. 3 Windows-native integration tests:
    - `test_windows_real_named_mutex_single_instance_and_release`
    - `test_windows_module_entrypoint_clean_exit`
    - `test_windows_restrictive_owner_only_acl_applied_and_verified`
  - Full backend regression suite (`backend/tests`): **`575 passed, 1285 warnings in 198.34s`** (exit `0`; zero backend files modified).
  - `python -m pip check` → `No broken requirements found.` (exit `0`).
  - `git diff --check` → clean (exit `0`).
- **Dependencies:** `windows_agent/requirements.txt` has zero third-party runtime dependencies (pure Python 3.12 stdlib + Win32 `ctypes`). `windows_agent/requirements-dev.txt` pins `pytest==9.2.0`.

## Run #28 — PR #36 Independent Review Corrections (`2026-12-26`, Local)

- **Branch:** `feat/m3-stage-3-4-agent-foundation-pair-fg` (review corrections for `PR #36`).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `pytest 9.2.0`, SQLite `3.53.1`. **No GitHub Actions CI is configured.**
- **Commands Executed:**
  ```powershell
  Push-Location windows_agent; ..\.venv\Scripts\python.exe -m pytest -v; Pop-Location
  .\.venv\Scripts\python.exe -m pytest -q backend/tests
  .\.venv\Scripts\python.exe -m pip check
  git diff --check
  ```
- **Outcome:**
  - Full Windows agent suite (`windows_agent/`): **`20 passed in 1.05s`** (exit `0`; up from `16`, `+4` new regression tests covering `ReleaseMutex`/`CloseHandle` failure handling, startup+cleanup double failure, post-migration ACL failure cleanup, and locale-independent Win32 DACL verification).
  - Real Windows integration test `test_windows_restrictive_owner_only_acl_applied_and_verified` verified via Win32 `GetNamedSecurityInfoW` / `GetSecurityDescriptorControl` / `GetAce` / `ConvertSidToStringSidW` that after stripping extra explicit ACEs (`S-1-3-4`, `S-1-5-18`, `S-1-5-32-544`), `SE_DACL_PROTECTED=True` and strictly one explicit Full Control ACE for the current user SID remain.
  - Full backend regression suite (`backend/tests`): **`575 passed, 1285 warnings in 197.78s`** (exit `0`; zero backend files modified).
  - `python -m pip check` → `No broken requirements found.` (exit `0`).
  - `git diff --check` → clean (exit `0`).

## Run #29 — PR #36 Final Windows ACE Parsing Correction (`2026-12-26`, Local)

- **Branch:** `feat/m3-stage-3-4-agent-foundation-pair-fg` (final ACE parsing correction for `PR #36`).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `pytest 9.2.0`, SQLite `3.53.1`. **No GitHub Actions CI is configured.**
- **Commands Executed:**
  ```powershell
  Push-Location windows_agent; ..\.venv\Scripts\python.exe -m pytest -v; Pop-Location
  .\.venv\Scripts\python.exe -m pytest -q backend/tests
  .\.venv\Scripts\python.exe -m pip check
  git diff --check
  ```
- **Outcome:**
  - Full Windows agent suite (`windows_agent/`): **`21 passed in 1.20s`** (exit `0`; up from `20`, `+1` comprehensive ACE parsing/bounds/malformed-SID regression test).
  - `test_windows_restrictive_owner_only_acl_applied_and_verified` — PASSED on real Win32 using header-first `read_dacl_snapshot()` + `AclBytesInUse` buffer bounds check + `IsValidSid` + `GetLengthSid` + `ConvertSidToStringSidW`.
  - Full backend regression suite (`backend/tests`): **`575 passed, 1285 warnings in 189.99s`** (exit `0`; zero backend files modified).
  - `python -m pip check` → `No broken requirements found.` (exit `0`).
  - `git diff --check` → clean (exit `0`).
- **Limitations:** Only `ACCESS_ALLOWED_ACE_TYPE` (`0x00`) and `ACCESS_DENIED_ACE_TYPE` (`0x01`) are supported; any other ACE type fails closed with `AclProtectionError`. NTFS owner-only ACLs restrict other standard users and do not protect against the same interactive user account, local Administrators, or SYSTEM.

## Run #30 — Milestone 3 Stage 3.4 Implementation Batch 02: Slices H + I (`2026-12-26`, Local)

- **Branch:** `feat/m3-stage-3-4-dpapi-auth-client-pair-hi` (based on merged `main` commit `decd08df02e3cd9b9b37c9525b7638c239cfba87938c14ca17515bea6e023ba1`, `PR #36`).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `pytest 9.2.0`, SQLite `3.53.1`. **No GitHub Actions CI is configured.**
- **Commands Executed:**
  ```powershell
  Push-Location windows_agent; ..\.venv\Scripts\python.exe -m pytest -v tests/test_slice_h_dpapi.py; Pop-Location
  Push-Location windows_agent; ..\.venv\Scripts\python.exe -m pytest -v; Pop-Location
  .\.venv\Scripts\python.exe -m pytest -v backend/tests/test_agent_batch_02_compat.py
  .\.venv\Scripts\python.exe -m pytest -q backend/tests
  .\.venv\Scripts\python.exe -m pip check
  git diff --check
  ```
- **Outcome:**
  - Slice H (`windows_agent/tests/test_slice_h_dpapi.py`): **`6 passed in 0.76s`** (incl. real Win32 DPAPI round-trip, tamper rejection with preserved file, and real Win32 owner-only DACL verification).
  - Full Windows agent suite (`windows_agent/`, Slices F + G + H + I): **`33 passed in 1.89s`** (exit `0`).
  - Cross-implementation compatibility (`backend/tests/test_agent_batch_02_compat.py`): **`2 passed, 4 warnings in 3.22s`** (byte-for-byte ADR-018 HMAC canonicalization & signature match + real end-to-end enrollment, heartbeat, wrong-secret `401`, and revoked-device `403` against FastAPI backend).
  - Full backend regression suite (`backend/tests`): **`577 passed, 1288 warnings in 196.77s`** (exit `0`; up from `575`, `+2` new compat tests; zero backend production files modified).
  - `python -m pip check` → `No broken requirements found.` (exit `0`).
  - `git diff --check` → clean (exit `0`).
- **Dependencies:** Zero third-party runtime dependencies added (`windows_agent/requirements.txt` unchanged).

## Run #31 — PR #37 Independent Review Corrections (`2026-12-26`, Local)

- **Branch:** `feat/m3-stage-3-4-dpapi-auth-client-pair-hi` (review corrections for `PR #37`).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `pytest 9.2.0`, SQLite `3.53.1`. **No GitHub Actions CI is configured.**
- **Commands Executed:**
  ```powershell
  Push-Location windows_agent; ..\.venv\Scripts\python.exe -m pytest -v; Pop-Location
  .\.venv\Scripts\python.exe -m pytest -q backend/tests
  .\.venv\Scripts\python.exe -m pip check
  git diff --check
  ```
- **Outcome:**
  - Full Windows agent suite (`windows_agent/`): **`37 passed in 2.87s`** (exit `0`; up from `33`, `+4` new regression tests covering real Windows post-replace ACL failure rollback, unusable HTTP `201`/`5xx` ambiguous enrollment errors, `HeartbeatWorker.stop(timeout)` timeout reporting, and real TCP loopback timeout/redirect/response-size tests).
  - Full backend regression suite (`backend/tests`): **`577 passed, 1288 warnings in 195.63s`** (exit `0`; zero backend files modified).
  - `python -m pip check` → `No broken requirements found.` (exit `0`).
  - `git diff --check` → clean (exit `0`).

## Run #32 — PR #37 Rollback-Failure Backup Preservation Fix (`2026-12-26`, Local)

- **Branch:** `feat/m3-stage-3-4-dpapi-auth-client-pair-hi` (P1 rollback-failure blocker fix for `PR #37`).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `pytest 9.2.0`, SQLite `3.53.1`. **No GitHub Actions CI is configured.**
- **Commands Executed:**
  ```powershell
  Push-Location windows_agent; ..\.venv\Scripts\python.exe -m pytest -v; Pop-Location
  .\.venv\Scripts\python.exe -m pytest -q backend/tests
  .\.venv\Scripts\python.exe -m pip check
  git diff --check
  ```
- **Outcome:**
  - Full Windows agent suite (`windows_agent/`): **`38 passed in 6.02s`** (exit `0`; up from `37`, `+1` new Windows-native double-fault test verifying that when both post-replace ACL verification and rollback `os.replace()` fail, `CredentialRollbackFailedError` is raised, the `.bak-*` file is preserved with exact original bytes, `inspect_metadata().leftover_backup_files` and `load_credential()` surface it, `python -m tymora_agent --once` logs `event=credential_leftover_backup_detected`, diagnostic logs contain zero secrets, and restoring the backup decrypts via real DPAPI).
  - Full backend regression suite (`backend/tests`): **`577 passed, 1288 warnings in 388.52s (0:06:28)`** (exit `0`; zero backend files modified).
  - `python -m pip check` → `No broken requirements found.` (exit `0`).
  - `git diff --check` → clean (exit `0`).

## Run #33 — PR #37 Final Credential Recovery Hardening (`2026-12-26`, Local)

- **Branch:** `feat/m3-stage-3-4-dpapi-auth-client-pair-hi` (fail-closed `load_credential()` hardening for `PR #37`).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `pytest 9.2.0`, SQLite `3.53.1`. **No GitHub Actions CI is configured.**
- **Commands Executed:**
  ```powershell
  Push-Location windows_agent; ..\.venv\Scripts\python.exe -m pytest -v; Pop-Location
  .\.venv\Scripts\python.exe -m pytest -q backend/tests
  .\.venv\Scripts\python.exe -m pip check
  git diff --check
  ```
- **Outcome:**
  - Full Windows agent suite (`windows_agent/`): **`39 passed in 5.46s`** (exit `0`; up from `38`, `+1` new Windows-native test `test_windows_load_credential_fails_closed_when_any_backup_exists` covering normal replacement backup cleanup, normal load without backups, primary + single backup refusal, primary + multiple backups refusal, primary missing + backups refusal, no secret/raw-byte leakage in errors or logs, and recovery once backups are explicitly removed).
  - Full backend regression suite (`backend/tests`): **`577 passed, 1288 warnings in 404.32s (0:06:44)`** (exit `0`; zero backend files modified).
  - `python -m pip check` → `No broken requirements found.` (exit `0`).
  - `git diff --check` → clean (exit `0`).

## Run #34 — Milestone 3 Stage 3.4 Implementation Batch 03: Slices J + K (`2026-12-26`, Local)

- **Branch:** `feat/m3-stage-3-4-crypto-reconciliation-pair-jk` (based on merged `main` commit `f59edd8f8e3721bbf659bc242e5e26b9513e93e3a9cb7fab3d37192d07193d79`, `PR #37`).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `cryptography 51.0.1`, `pytest 9.2.0`, SQLite `3.53.1`. **No GitHub Actions CI is configured.**
- **Commands Executed:**
  ```powershell
  Push-Location windows_agent; ..\.venv\Scripts\python.exe -m pytest -v; Pop-Location
  .\.venv\Scripts\python.exe -m pytest -v backend/tests/test_agent_batch_03_compat.py
  .\.venv\Scripts\python.exe -m pytest -q backend/tests
  .\.venv\Scripts\python.exe -m pip check
  git diff --check
  ```
- **Outcome:**
  - Full Windows agent suite (`windows_agent/`, Slices F–K): **`46 passed in 7.24s`** (exit `0`; up from `39`, `+5` Slice J crypto tests + `+2` Slice K reconciliation/adversarial/restart-recovery tests).
  - Cross-implementation compatibility (`backend/tests/test_agent_batch_03_compat.py`): **`2 passed, 4 warnings in 3.80s`** (exit `0`; byte-for-byte RFC 8785 JCS match + real enrollment, target snapshot, `GET /api/v1/agent/state`, real Ed25519/JCS signed lease verification, wrong-root `INVALID_KRL`, missing-contract `LEASE_CONTRACT_REQUIRED`, tampered-lease `INVALID_LEASE_CONTRACT`, and revoked-device `DEVICE_REVOKED`).
  - Full backend regression suite (`backend/tests`): **`579 passed, 1291 warnings in 386.62s (0:06:26)`** (exit `0`; up from `577`, `+2` new compat tests; zero backend production files modified).
  - `python -m pip check` → `No broken requirements found.` (exit `0`).
  - `git diff --check` → clean (exit `0`).
- **Dependencies:** Added pinned `cryptography==51.0.1` to `windows_agent/requirements.txt` (matching `backend/requirements.txt`).

## Run #35 — PR #38 Independent Review Corrections (`2026-12-26`, Local)

- **Branch:** `feat/m3-stage-3-4-crypto-reconciliation-pair-jk` (review fixes for `PR #38`).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `cryptography 51.0.1`, `pytest 9.2.0`, SQLite `3.53.1`. **No GitHub Actions CI is configured.**
- **Commands Executed:**
  ```powershell
  Push-Location windows_agent; ..\.venv\Scripts\python.exe -m pytest -v; Pop-Location
  .\.venv\Scripts\python.exe -m pytest -v backend/tests/test_agent_batch_03_compat.py
  .\.venv\Scripts\python.exe -m pytest -q backend/tests
  .\.venv\Scripts\python.exe -m pip check
  git diff --check
  ```
- **Outcome:**
  - Full Windows agent suite (`windows_agent/`): **`49 passed in 7.41s`** (exit `0`; up from `46`, `+3` new regression tests covering duplicate JSON object key rejection across `http_client`, `jcs.loads_json_strict`, and embedded `canonical_json`, signed lease `issued_at`/`expires_at` UTC-instant binding, and frozen Stage 3.3 command/session/lease cross-field validation + restart baseline preservation).
  - Cross-implementation compatibility (`backend/tests/test_agent_batch_03_compat.py`): **`2 passed, 4 warnings in 7.22s`** (exit `0`).
  - Full backend regression suite (`backend/tests`): **`579 passed, 1291 warnings in 376.75s (0:06:16)`** (exit `0`; zero backend files modified).
  - `python -m pip check` → `No broken requirements found.` (exit `0`).
  - `git diff --check` → clean (exit `0`).

## Run #36 — Milestone 3 Stage 3.4 Implementation Batch 04: Slices L + M (`2026-12-26`, Local)

- **Branch:** `feat/m3-stage-3-4-app-discovery-monitoring-pair-lm` (based on merged `main` commit `4bf72238af2b60aac6b5365324855da74eb1da6449e784ff610c82ad6f292b69`, `PR #38`).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `cryptography 51.0.1`, `pytest 9.2.0`, SQLite `3.53.1`. **No GitHub Actions CI is configured.**
- **Commands Executed:**
  ```powershell
  Push-Location windows_agent; ..\.venv\Scripts\python.exe -m pytest -v; Pop-Location
  .\.venv\Scripts\python.exe -m pytest -q backend/tests
  .\.venv\Scripts\python.exe -m pip check
  git diff --check
  ```
- **Outcome:**
  - Full Windows agent suite (`windows_agent/`, Slices F–M): **`58 passed in 6.80s`** (exit `0`; up from `49`, `+5` Slice L discovery/identity tests incl. real Windows Authenticode & NTFS junction canonicalization + `+4` Slice M monitoring tests incl. real Win32 Toolhelp process scan & kernel `SYNCHRONIZE` exit notification).
  - Full backend regression suite (`backend/tests`, incl. `test_agent_batch_02_compat.py` and `test_agent_batch_03_compat.py`): **`579 passed, 1291 warnings in 358.58s (0:05:58)`** (exit `0`; zero backend files modified).
  - `python -m pip check` → `No broken requirements found.` (exit `0`).
  - `git diff --check` → clean (exit `0`).
- **Real Windows Benchmarks (standard user, zero elevation, counts only — zero app names recorded):**
  - Win32 process scan (`Win32ProcessInspector`): `SESSION_ID=1 PROCS=297 ACCESSIBLE=126 SCAN_MS=68.29 CUR_KB=61.5 PEAK_KB=65.5` (~0.45% of one core at `15s` reconciliation cadence).
  - Cold full app discovery (`discover_installed_applications(compute_hash=False)`): `TOTAL=190 AVAIL=101 UNAVAIL=82 AMBIG=7 VERIFIED=82 UNSIGNED=17 DISCOVERY_MS=26464.3 PEAK_KB=876.1`.
- **Dependencies:** Zero new runtime dependencies added (`windows_agent/requirements.txt` unchanged at `cryptography==51.0.1`).

## Run #37 — PR #39 Independent Review Corrections (`2026-12-26`, Local)

- **Branch:** `feat/m3-stage-3-4-app-discovery-monitoring-pair-lm` (review fixes for `PR #39`).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `cryptography 51.0.1`, `pytest 9.2.0`, SQLite `3.53.1`. **No GitHub Actions CI is configured.**
- **Commands Executed:**
  ```powershell
  Push-Location windows_agent; ..\.venv\Scripts\python.exe -m pytest -v; Pop-Location
  .\.venv\Scripts\python.exe -m pytest -q backend/tests
  .\.venv\Scripts\python.exe -m pip check
  git diff --check
  ```
- **Outcome:**
  - Full Windows agent suite (`windows_agent/`): **`62 passed in 7.37s`** (exit `0`; up from `58`, `+4` new regression tests covering same-size/same-`mtime_ns` executable replacement after cache removal, explicit `verified_no_signer_id` + missing thumbprint `MISSING_SIGNER_IDENTITY` enforcement, mocked `WAIT_FAILED` degradation/periodic fallback + real Win32 `WaitForMultipleObjects` invalid-handle `KernelWaitError`, and strict MS-SHLLINK `LinkInfo` adversarial header/offset/overlap/alignment/truncation validation).
  - Full backend regression suite (`backend/tests`): **`579 passed, 1291 warnings in 359.14s (0:05:59)`** (exit `0`; zero backend files modified).
  - `python -m pip check` → `No broken requirements found.` (exit `0`).
  - `git diff --check` → clean (exit `0`).

## Run #38 — Milestone 3 Stage 3.4 Implementation Batch 05: Slices N + O (`2026-12-26`, Local)

- **Branch:** `feat/m3-stage-3-4-clock-accounting-pair-no` (based on merged `main` commit `48832d74894de023a0810b509210cf1c5df43fafa33c0c74bca0c0c2f762e0cb`, `PR #39`).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `cryptography 51.0.1`, `pytest 9.2.0`, SQLite `3.53.1`. **No GitHub Actions CI is configured.**
- **Commands Executed:**
  ```powershell
  Push-Location windows_agent; ..\.venv\Scripts\python.exe -m pytest -v; Pop-Location
  .\.venv\Scripts\python.exe -m pytest -v backend/tests/test_agent_batch_05_compat.py
  .\.venv\Scripts\python.exe -m pytest -q backend/tests
  .\.venv\Scripts\python.exe -m pip check
  git diff --check
  ```
- **Outcome:**
  - Full Windows agent suite (`windows_agent/`, Slices F–O): **`71 passed in 8.97s`** (exit `0`; up from `62`, `+3` Slice N clock/outbox tests + `+6` Slice O preference/cutoff/Win32-adapter tests).
  - Cross-implementation compatibility (`backend/tests/test_agent_batch_05_compat.py`): **`1 passed, 4 warnings in 9.72s`** (exit `0`; real FastAPI enrollment, synchronized enforcement preferences, Ed25519/JCS signed lease, shared clock, immutable `report_outbox` persistence, real delivery to `POST /api/v1/agent/leases/{lease_id}/report`, and exact idempotent replay with `available_balance_seconds=588` = `600 - 12`, zero debt).
  - Full backend regression suite (`backend/tests`): **`580 passed, 1294 warnings in 356.56s (0:05:56)`** (exit `0`; up from `579`, `+1` new compat test; zero backend production files modified).
  - `python -m pip check` → `No broken requirements found.` (exit `0`).
  - `git diff --check` → clean (exit `0`).
- **Migrations / Dependencies:** Zero backend migrations, zero local agent SQLite migrations (`agent.db` remains v1), zero new runtime dependencies (`cryptography==51.0.1`).

## Run #39 — PR #40 Independent Review Corrections (Batch 05: Slices N + O) (`2026-12-26`, Local)

- **Branch:** `feat/m3-stage-3-4-clock-accounting-pair-no` (review fixes for `PR #40`, addressing all 5 findings in comment `#8096692421`).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `cryptography 51.0.1`, `pytest 9.2.0`, SQLite `3.53.1`. **No GitHub Actions CI is configured.**
- **Commands Executed:**
  ```powershell
  Push-Location windows_agent; ..\.venv\Scripts\python.exe -m pytest -v; Pop-Location
  .\.venv\Scripts\python.exe -m pytest -v backend/tests/test_agent_batch_05_compat.py
  .\.venv\Scripts\python.exe -m pytest -q backend/tests
  .\.venv\Scripts\python.exe -m pip check
  git diff --check
  Select-String -Path windows_agent\tymora_agent\**\*.py -Pattern "json\.loads"
  ```
- **Outcome:**
  - Full Windows agent suite (`windows_agent/`, Slices F–O): **`77 passed in 7.91s`** (exit `0`; up from `71`, `+6` new regression tests covering active lease-expiry interval accounting + drift/degradation/sleep/backward-jump/cap, persisted `CREDENTIAL_UNAVAILABLE` backoff surviving DB restart without touching DPAPI during backoff, ordinary `4xx` vs `5xx` classification + audited `requeue_needs_attention_report()` recovery, distinct contract fields for all 3 exhaustion modes, `ProcessInstanceKey` PID-reuse tracking + bare-PID rejection, helper-process `#32770` dialog detection via `GW_OWNER` / `related_instances`, prompt-check→exit/replace race guard, and fail-closed `Win32WindowActionAdapter` force termination).
  - Cross-implementation compatibility (`backend/tests/test_agent_batch_05_compat.py`): **`1 passed, 4 warnings in 8.18s`** (exit `0`).
  - Full backend regression suite (`backend/tests`): **`580 passed, 1294 warnings in 219.58s (0:03:39)`** (exit `0`; zero backend production files modified).
  - `python -m pip check` → `No broken requirements found.` (exit `0`).
  - `git diff --check` → clean (exit `0`).
  - `json.loads` audit → exactly 1 match (`windows_agent/tymora_agent/security/jcs.py:146`, inside `loads_json_strict()`).
- **Migrations / Dependencies:** Zero backend migrations, zero local agent SQLite migrations (`agent.db` remains v1), zero new runtime dependencies (`cryptography==51.0.1`).

## Run #40 — PR #40 Follow-Up Review Corrections (Comment `#8096925130`) (`2026-12-26`, Local)

- **Branch:** `feat/m3-stage-3-4-clock-accounting-pair-no` (follow-up review fixes for `PR #40`, addressing comment `#8096925130`).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `cryptography 51.0.1`, `pytest 9.2.0`, SQLite `3.53.1`. **No GitHub Actions CI is configured.**
- **Commands Executed:**
  ```powershell
  Push-Location windows_agent; ..\.venv\Scripts\python.exe -m pytest -v; Pop-Location
  .\.venv\Scripts\python.exe -m pytest -v backend/tests/test_agent_batch_05_compat.py
  .\.venv\Scripts\python.exe -m pip check
  git diff --check
  ```
- **Outcome:**
  - Full Windows agent suite (`windows_agent/`, Slices F–O): **`78 passed in 7.48s`** (exit `0`; up from `77`, `+1` new comprehensive `apply_verified_lease()` freshness/reconciliation/binding/stale-sequence test + explicit `WALL_CLOCK_BACKWARD_JUMP` normal-tick and expiry-branch tests).
  - Cross-implementation compatibility (`backend/tests/test_agent_batch_05_compat.py`): **`1 passed, 4 warnings in 8.08s`** (exit `0`).
  - `python -m pip check` → `No broken requirements found.` (exit `0`).
  - `git diff --check` → clean (exit `0`).
  - Backend suite not re-run in this follow-up (zero backend files touched; last full backend regression run is Run #39: `580 passed, 1294 warnings in 219.58s`).
- **Migrations / Dependencies:** Zero backend migrations, zero local agent SQLite migrations (`agent.db` remains v1), zero new runtime dependencies (`cryptography==51.0.1`).

## Run #41 — PR #40 Stale-Reconciliation & Mandatory Device Binding Fix (`#8097032471`) (`2026-12-26`, Local)

- **Branch:** `feat/m3-stage-3-4-clock-accounting-pair-no` (addressing comment `#8097032471` on `PR #40`).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `cryptography 51.0.1`, `pytest 9.2.0`, SQLite `3.53.1`. **No GitHub Actions CI is configured.**
- **Commands Executed:**
  ```powershell
  Push-Location windows_agent; ..\.venv\Scripts\python.exe -m pytest -v; Pop-Location
  .\.venv\Scripts\python.exe -m pytest -v backend/tests/test_agent_batch_05_compat.py
  .\.venv\Scripts\python.exe -m pip check
  git diff --check
  ```
- **Outcome:**
  - Full Windows agent suite (`windows_agent/`, Slices F–O): **`78 passed in 5.09s`** (exit `0`; expanded `apply_verified_lease()` assertions for mandatory `expected_device_id`, stale `state.server_time` > `30s`, future-skewed `state.server_time`, invalid `max_reconciliation_age_seconds`, and single-use reconciliation snapshot anti-replay).
  - Cross-implementation compatibility (`backend/tests/test_agent_batch_05_compat.py`): **`1 passed, 4 warnings in 2.86s`** (exit `0`).
  - `python -m pip check` → `No broken requirements found.` (exit `0`).
  - `git diff --check` → clean (exit `0`).
  - Backend suite not re-run (zero backend files touched; last full backend regression run is Run #39: `580 passed, 1294 warnings in 219.58s`).
- **Migrations / Dependencies:** Zero backend migrations, zero local agent SQLite migrations (`agent.db` remains v1), zero new runtime dependencies (`cryptography==51.0.1`).

## Run #42 — PR #40 `math.isfinite()` Fix & Bounded-Staleness Docs (`#8097106227`) (`2026-12-26`, Local)

- **Branch:** `feat/m3-stage-3-4-clock-accounting-pair-no` (addressing comment `#8097106227` on `PR #40`).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `cryptography 51.0.1`, `pytest 9.2.0`, SQLite `3.53.1`. **No GitHub Actions CI is configured.**
- **Commands Executed:**
  ```powershell
  Push-Location windows_agent; ..\.venv\Scripts\python.exe -m pytest -v; Pop-Location
  .\.venv\Scripts\python.exe -m pytest -v backend/tests/test_agent_batch_05_compat.py
  .\.venv\Scripts\python.exe -m pip check
  git diff --check
  ```
- **Outcome:**
  - Full Windows agent suite (`windows_agent/`, Slices F–O): **`78 passed in 5.02s`** (exit `0`; added `NaN`, `+inf`, and `-inf` rejection tests for `max_reconciliation_age_seconds`).
  - Cross-implementation compatibility (`backend/tests/test_agent_batch_05_compat.py`): **`1 passed, 4 warnings in 2.97s`** (exit `0`).
  - `python -m pip check` → `No broken requirements found.` (exit `0`).
  - `git diff --check` → clean (exit `0`).
  - Backend suite not re-run (zero backend files touched; last full backend regression run is Run #39: `580 passed, 1294 warnings in 219.58s`).
- **Migrations / Dependencies:** Zero backend migrations, zero local agent SQLite migrations (`agent.db` remains v1), zero new runtime dependencies (`cryptography==51.0.1`).

## Run #43 — PR #40 Large-Integer `OverflowError` Hardening (`2026-12-26`, Local)

- **Branch:** `feat/m3-stage-3-4-clock-accounting-pair-no` (defensive hardening for `PR #40` after Run #42 review).
- **Execution Environment:** Windows `.venv`, Python `3.12.13`, `cryptography 51.0.1`, `pytest 9.2.0`, SQLite `3.53.1`. **No GitHub Actions CI is configured.**
- **Commands Executed:**
  ```powershell
  Push-Location windows_agent; ..\.venv\Scripts\python.exe -m pytest -v; Pop-Location
  .\.venv\Scripts\python.exe -m pytest -v backend/tests/test_agent_batch_05_compat.py
  .\.venv\Scripts\python.exe -m pip check
  git diff --check
  ```
- **Outcome:**
  - Full Windows agent suite (`windows_agent/`, Slices F–O): **`78 passed in 5.11s`** (exit `0`; guarded `float(max_reconciliation_age_seconds)` against `OverflowError` before `math.isfinite()` and added regression assertions for `10**400` and `-(10**400)`).
  - Cross-implementation compatibility (`backend/tests/test_agent_batch_05_compat.py`): **`1 passed, 4 warnings in 2.58s`** (exit `0`).
  - `python -m pip check` → `No broken requirements found.` (exit `0`).
  - `git diff --check` → clean (exit `0`).
  - Backend suite not re-run (zero backend files touched; last full backend regression run is Run #39: `580 passed, 1294 warnings in 219.58s`).
- **Migrations / Dependencies:** Zero backend migrations, zero local agent SQLite migrations (`agent.db` remains v1), zero new runtime dependencies (`cryptography==51.0.1`).
