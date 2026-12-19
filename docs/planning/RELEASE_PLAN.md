# Tymora Release Plan

---

## 1. Documentation & Quality Release Gate

Per Tymora's engineering policy, no milestone or release is considered complete until:

1. Implementation is complete for all targeted features.
2. Automated tests are executed and recorded honestly in [TEST_RESULTS.md](../testing/TEST_RESULTS.md).
3. Architecture, API, database, implementation status, and feature log documentation are synchronized.
4. Known issues are recorded in [KNOWN_ISSUES.md](../testing/KNOWN_ISSUES.md).
5. [CURRENT_HANDOFF.md](../handoffs/CURRENT_HANDOFF.md) is updated.

---

## 2. Release v0.1 — Personal Manual Core & Dashboard

### Scope Included
- `FEAT-001` through `FEAT-007` (see [FEATURE_BACKLOG.md](FEATURE_BACKLOG.md))

### Scope Explicitly Excluded
- Automatic Windows/browser tracking, app/site blocking, Android app, full offline sync, advanced analytics.

### Entry Criteria to Start Implementation
- Approval of pending edge decisions (`PD-001` through `PD-005` in [PENDING_DECISIONS.md](../decisions/PENDING_DECISIONS.md)).

### Exit Criteria for v0.1 Tag
- All v0.1 acceptance criteria pass automated tests.
- Clean Alembic migration from empty SQLite DB (`alembic upgrade head`).
- Dashboard builds cleanly (`npm run build`) with Vite dev proxy and zero embedded secrets.
- `127.0.0.1:8000` security checks verified.
- [IMPLEMENTATION_STATUS.md](../implementation/IMPLEMENTATION_STATUS.md) and [CHANGELOG.md](../implementation/CHANGELOG.md) finalized for `v0.1.0`.
