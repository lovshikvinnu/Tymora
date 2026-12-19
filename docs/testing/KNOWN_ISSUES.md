# Tymora Known Issues & Environment Notes

**Last Updated:** 2026-12-19

---

## Active Environment Notes & Limitations

1. **Global Host Python vs Target Baseline (`ENV-001`):**
   - The owner's laptop currently has `Python 3.14.5` installed globally, whereas Tymora's approved baseline is **Python 3.12** ([ADR-002](../adr/ADR-002-synchronous-sqlalchemy-sqlite-wal.md)).
   - **Mitigation:** Create virtual environments explicitly with `py -3.12 -m venv .venv` during `FEAT-001` setup.
2. **Unpinned Dependency Specs Pending Python 3.12 Validation (`ENV-002`):**
   - [backend/requirements.txt](../../backend/requirements.txt) and [backend/requirements-dev.txt](../../backend/requirements-dev.txt) are separated cleanly, but exact `==` version pins have not yet been locked because no Python `3.12` venv has been created or installed yet ([ADR-009](../adr/ADR-009-dependency-management-and-lockfiles.md)).
3. **Backend Placeholder Only (`IMPL-001`):**
   - [backend/app/main.py](../../backend/app/main.py) contains only a minimal `GET /api/v1/health` stub; no database engine, models, Alembic config, security middleware, or domain endpoints exist yet.
4. **Dashboard Not Scaffolded (`IMPL-002`):**
   - [dashboard/.gitkeep](../../dashboard/.gitkeep) is currently a placeholder; `package-lock.json` will be generated and committed when `FEAT-007` begins.
