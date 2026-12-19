# Tymora Known Issues & Environment Notes

**Last Updated:** 2026-12-19

---

## Active Environment Notes & Limitations

1. **Global Host Python vs Target Baseline (`ENV-001`):**
   - The owner's laptop currently has `Python 3.14.5` installed globally, whereas Tymora's approved baseline is **Python 3.12** ([ADR-002](../decisions/ADR/ADR-002-synchronous-sqlalchemy-sqlite-wal.md)).
   - **Impact:** Creating `.venv` with bare `python -m venv .venv` would use 3.14.5 and risk dependency wheel incompatibility.
   - **Mitigation:** Use `py -3.12 -m venv .venv` (verify Python 3.12 is installed before dependency installation).
2. **Backend Placeholder Only (`IMPL-001`):**
   - [backend/app/main.py](../../backend/app/main.py) contains only a minimal `GET /api/v1/health` stub; no database engine, models, Alembic config, security middleware, or domain endpoints exist yet.
3. **Dashboard Not Scaffolded (`IMPL-002`):**
   - [dashboard/](../../dashboard/.gitkeep) currently contains only `.gitkeep`.
4. **Open Edge Decisions (`PD-001`–`PD-005`):**
   - Five implementation-edge questions remain open in [PENDING_DECISIONS.md](../decisions/PENDING_DECISIONS.md) and block starting `FEAT-002`, `FEAT-003`, and `FEAT-006`.
