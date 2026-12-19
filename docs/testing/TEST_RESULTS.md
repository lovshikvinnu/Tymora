# Tymora Test Results

> **Policy:** Record only test runs actually executed after the latest edit, with exact command, scope, and observed output.

---

## Run #3 — Milestone 1 Review Corrections Regression Suite (`2026-12-19`)

- **Branch / Interpreter:** `feat/001-backend-foundation` · Python `3.12.13` (`.venv`)
- **Command Executed:**
  ```powershell
  cd backend
  ..\.venv\Scripts\pytest.exe -v
  ```
- **Outcome:** **49 passed, 0 failed** (5 warnings) in `2.27s`
  - `tests/test_core.py`: **22 passed** (settings defaults, env/CSV parsing, invalid host/port/log-level/DB URL/wildcard rejections, UTC utilities, UUID utilities)
  - `tests/test_database.py`: **5 passed** (Alembic `upgrade head` + `alembic check` + `sqlite_master` verification, SQLite `WAL` / `foreign_keys` / `busy_timeout` pragmas, commit & rollback, 4-thread concurrent `BEGIN IMMEDIATE` serialization, FK & partial unique constraint enforcement)
  - `tests/test_security.py`: **22 passed** (safe methods `GET`/`HEAD`/`OPTIONS`, invalid `Host` rejection across methods, `POST`/`PUT`/`PATCH`/`DELETE` CSRF & custom header checks, unknown methods `PROPFIND`/`CUSTOM`/`TRACE` security-first `403` then `405 Method Not Allowed`, missing `Origin`, invalid `Origin`, `cross-site`/`none` `Sec-Fetch-Site`, allowed/rejected CORS preflight & `GET`, non-browser safe `GET`, default non-browser rejection, and trusted local service separation)
- **Alembic CLI Verification:**
  - `alembic upgrade head`, `alembic check` (`No new upgrade operations detected.`), `alembic downgrade base`, and `alembic upgrade head` against temporary SQLite DB (`backend/data/tymora_mig_check.db`, cleaned up afterward) exited with code `0`.

---

## Run #2 — Live Server & Alembic CLI Verification (`2026-12-19`)

- Started `uvicorn app.main:app --host 127.0.0.1 --port 8000` and queried `GET http://127.0.0.1:8000/api/v1/health` → `{"status":"ok","service":"tymora","version":"0.1.0"}` (`200 OK`).
- `pip check` → `No broken requirements found.`

## Run #1 — Initial Milestone 1 Suite (`2026-12-19`)

- `pytest -v` → **38 passed, 0 failed** (5 warnings) in `3.64s`.
