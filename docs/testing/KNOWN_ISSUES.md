# Tymora Known Issues & Environment Notes

**Last Updated:** 2026-12-19

---

## Active Environment Notes & Limitations

1. **Windows Python Launcher Tag for Python 3.12 (`ENV-001`):**
   - The host has Python `3.14.5` as default (`py -3.14`) and `uv`-managed Python `3.12.13` registered under `-V:Astral/CPython3.12.13` (`py -3.12` returns "No suitable Python runtime found").
   - **Mitigation:** `.venv` was created using `py -V:Astral/CPython3.12.13 -m venv .venv` and confirmed as `Python 3.12.13`. Documented in [DEVELOPMENT_SETUP.md](../engineering/DEVELOPMENT_SETUP.md) and [TROUBLESHOOTING.md](../engineering/TROUBLESHOOTING.md).
2. **Alembic Expression-Index Reflection Warning (`DB-001`):**
   - `alembic check` / `--autogenerate` emits `UserWarning` / `SAWarning` skipping reflection of the two constant-expression partial unique indexes (`uq_focus_sessions_single_open` and `uq_entertainment_sessions_single_open`) because SQLite expression indexes cannot be reflected by SQLAlchemy.
   - **Mitigation:** Both indexes are explicitly included in `89e152c6d99e_initial_v0_1_schema.py` and verified directly against `sqlite_master` and `IntegrityError` tests in [test_database.py](../../backend/tests/test_database.py).
3. **Starlette `httpx` Deprecation Warning (`TEST-001`):**
   - `fastapi 0.168.3` / `starlette 1.11.1` emits `StarletteDeprecationWarning: Using httpx with starlette.testclient is deprecated; install httpx2 instead` when running `TestClient`. Tests run cleanly with `httpx==0.29.0`.
4. **Domain Services & Dashboard Not Yet Implemented (`IMPL-001`):**
   - Milestone 1 covers core, security, DB infrastructure, ORM models, and migrations only. Domain services (`FEAT-003`–`FEAT-006`) and `dashboard/` (`FEAT-007`) await Milestone 2+ authorization.
5. **Git Remote Default Branch & Hash Format (`GIT-001`):**
   - The GitHub repository uses `object-format=sha256` (local repo was converted from initial SHA-1 `3c11fea` to SHA-256 `754b81d` per owner instruction). `origin/main` is not yet pushed because Milestone 1 was pushed directly to `feat/001-backend-foundation`, causing GitHub to set `feat/001-backend-foundation` as the temporary default branch until `main` (`a3cc621`) is pushed and set as default.
