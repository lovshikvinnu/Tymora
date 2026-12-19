# Tymora Troubleshooting Guide

---

## 1. Python 3.14 Installed Globally Instead of Python 3.12

- **Symptom:** Dependency wheel build failures when creating `.venv` with bare `python -m venv .venv`.
- **Cause:** Host system defaults to Python `3.14.5`, while Tymora's approved baseline is **Python 3.12** ([ADR-002](../adr/ADR-002-synchronous-sqlalchemy-sqlite-wal.md)).
- **Fix:** Create the virtual environment explicitly with Python 3.12 (note: on hosts where `uv` manages Python 3.12, use `py -V:Astral/CPython3.12.13` if `py -3.12` reports no runtime):
  ```powershell
  py -V:Astral/CPython3.12.13 -m venv .venv
  .\.venv\Scripts\Activate.ps1
  python --version
  ```

---

## 2. SQLite `database is locked` (`SQLITE_BUSY`)

- **Check:** Verify `PRAGMA journal_mode = WAL;` and `PRAGMA busy_timeout = 5000;` are applied on every SQLAlchemy connection, and that `GET` endpoints are strictly read-only without holding open write transactions.

---

## 3. Foreign Key Constraints Not Enforced in SQLite

- **Check:** Confirm the SQLAlchemy `connect` event listener executes `PRAGMA foreign_keys = ON;`.

---

## 4. `403 Forbidden` on Local Dashboard API Requests

- **Check:**
  - Verify frontend dev requests go through Vite's `/api` proxy (`http://localhost:5173/api/...` → `http://127.0.0.1:8000/api/...`).
  - Confirm `Host` and `Origin` headers match allowed loopback hosts and `TYMORA_CORS_ORIGINS`.
  - Confirm `Sec-Fetch-Site` is not `cross-site` and that the required `X-Tymora-Request` header is included on `POST`/`PUT`/`PATCH`/`DELETE`.
