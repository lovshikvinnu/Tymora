# Tymora Test Results

> **Policy:** Record only test runs actually executed after the latest edit, with exact command, scope, and observed output.

---

## Run #1 — Milestone 1 Full Suite (`2026-12-19`)

- **Branch / Interpreter:** `feat/001-backend-foundation` · Python `3.12.13` (`.venv`)
- **Command Executed:**
  ```powershell
  cd backend
  ..\.venv\Scripts\pytest.exe -v
  ```
- **Outcome:** **38 passed, 0 failed** (5 warnings) in `3.64s`
  - `tests/test_core.py`: **22 passed** (settings defaults, env/CSV parsing, invalid host/port/log-level/DB URL/wildcard rejections, UTC utilities, UUID utilities)
  - `tests/test_database.py`: **5 passed** (Alembic `upgrade head` + `alembic check` + `sqlite_master` table/index verification, SQLite `WAL` / `foreign_keys` / `busy_timeout` pragmas, commit & rollback, 4-thread concurrent `BEGIN IMMEDIATE` serialization, FK & partial unique constraint enforcement across all domain tables)
  - `tests/test_security.py`: **11 passed** (`GET /api/v1/health`, valid/invalid `Host`, valid/invalid `Origin`, missing `X-Tymora-Request`, invalid `Sec-Fetch-Site`, allowed/rejected CORS preflight & response headers, non-browser safe `GET`, non-browser `POST` rejection in v0.1 default mode, trusted local service mode separation)

## Run #2 — Live Server & Alembic CLI Verification (`2026-12-19`)

- **Alembic Verification:**
  - `alembic upgrade head`, `alembic check` (`No new upgrade operations detected.`), `alembic downgrade base`, and `alembic upgrade head` against a temporary SQLite DB (`backend/data/tymora_mig_check.db`, subsequently removed) exited with code `0`.
- **Live FastAPI/Uvicorn Verification:**
  - Started `uvicorn app.main:app --host 127.0.0.1 --port 8000` and queried `GET http://127.0.0.1:8000/api/v1/health` → `{"status":"ok","service":"tymora","version":"0.1.0"}` (`200 OK`).
- **Dependency Integrity Check:**
  - `pip check` → `No broken requirements found.`
