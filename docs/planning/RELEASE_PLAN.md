# Tymora Release Plan

---

## 1. Documentation & Quality Release Gate

Per Tymora's permanent engineering governance, no milestone or release is complete until:

1. Code implementation is complete for all targeted features.
2. Automated tests are executed and actual results are recorded in [TEST_RESULTS.md](../testing/TEST_RESULTS.md).
3. Affected architecture, API, database, implementation status, changelog, and feature log docs are updated.
4. Known issues are recorded in [KNOWN_ISSUES.md](../testing/KNOWN_ISSUES.md).
5. [CURRENT_HANDOFF.md](../handoffs/CURRENT_HANDOFF.md) is updated.

---

## 2. Release v0.1 — Manual Core & Dashboard

### Scope Included (`Approved`)
- `FEAT-001` through `FEAT-007` (see [FEATURE_BACKLOG.md](FEATURE_BACKLOG.md))

### Scope Explicitly Excluded
- Automatic Windows/browser tracking, app/site blocking, Android app, full offline sync, automatic classification, advanced analytics.

### Recommended Implementation Milestones
1. **Milestone 1 (`FEAT-001` + `FEAT-002`):** Python `3.12` venv + pinned `requirements.txt`/`requirements-dev.txt`, SQLite WAL + Alembic initial schema, Host/Origin/Sec-Fetch-Site/`X-Tymora-Request` security middleware.
2. **Milestone 2 (`FEAT-003` + `FEAT-004`):** Focus sessions, segments, restart/>4h recovery review + audit records, reward calculation & policy API.
3. **Milestone 3 (`FEAT-005` + `FEAT-006`):** Wallet ledger, credit lots, FIFO expiry, timed entertainment sessions (`start`/`pause`/`resume`/`stop` + overdraft settlement).
4. **Milestone 4 (`FEAT-007`):** Vite + React + TypeScript + Tailwind dashboard with proxy, committed `package-lock.json`, and E2E verification.

### Exit Criteria for v0.1 Tag
- All v0.1 unit, integration, security, and E2E tests pass and are recorded in [TEST_RESULTS.md](../testing/TEST_RESULTS.md).
- Clean Alembic upgrade from empty SQLite DB (`alembic upgrade head`).
- `dashboard/` builds cleanly (`npm run build`) with `package-lock.json` committed and zero embedded secrets.
- `IMPLEMENTATION_STATUS.md`, `FEATURE_LOG.md`, `CHANGELOG.md`, and `CURRENT_HANDOFF.md` updated for `v0.1.0`.
