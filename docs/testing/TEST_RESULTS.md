# Tymora Test Results

> **Policy:** Record only test runs actually executed after the latest edit, with exact command, scope, and observed output.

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
