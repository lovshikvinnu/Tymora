# Tymora Troubleshooting Guide

---

## 1. Python 3.14 Installed Globally Instead of Python 3.12

- **Symptom:** Dependency wheel build failures (e.g., `pydantic-core` or C extensions) when creating `.venv` with `python -m venv .venv`.
- **Cause:** Host system defaults to Python `3.14.5`, while Tymora's supported baseline is **Python 3.12** ([ADR-002](../decisions/ADR/ADR-002-synchronous-sqlalchemy-sqlite-wal.md)).
- **Fix:** Create the virtual environment explicitly with Python 3.12:
  ```powershell
  py -3.12 -m venv .venv
  .\.venv\Scripts\Activate.ps1
  python --version
  ```

---

## 2. SQLite `database is locked` (`SQLITE_BUSY`)

- **Check:** Verify `PRAGMA journal_mode = WAL;` and `PRAGMA busy_timeout = 5000;` are applied on every SQLAlchemy connection, and that `GET` endpoints are strictly read-only without holding open write transactions.

---

## 3. Foreign Key Constraints Not Enforced in SQLite

- **Check:** SQLite disables foreign keys per connection by default. Confirm the SQLAlchemy `connect` event listener executes `PRAGMA foreign_keys = ON;`.

---

## 4. `403 Forbidden` on Local Dashboard API Requests

- **Check:**
  - Verify frontend dev requests go through Vite's `/api` proxy (`http://localhost:5173/api/...` → `http://127.0.0.1:8000/api/...`).
  - Confirm `Host` and `Origin` headers match `TYMORA_CORS_ORIGINS` and allowed loopback hosts.
  - Confirm the required CSRF header/token (`PD-004`) is attached on `POST`/`PUT`/`PATCH`/`DELETE`.
