# Tymora Coding Standards & Permanent Documentation Rules

---

## 1. Permanent Documentation Governance (Definition of Done)

These rules apply to all Tymora development:

1. Update documentation alongside implementation.
2. Every significant architectural decision gets an ADR in [docs/adr/](../adr/README.md).
3. Every feature must have requirements and acceptance criteria in [FEATURE_BACKLOG.md](../planning/FEATURE_BACKLOG.md).
4. API changes require updating [API_SPEC.md](../api/API_SPEC.md).
5. Database changes require updating [DATABASE.md](../database/DATABASE.md).
6. Every meaningful implementation milestone requires updating [FEATURE_LOG.md](../implementation/FEATURE_LOG.md) (and [CHANGELOG.md](../implementation/CHANGELOG.md) when user-facing).
7. Every milestone requires actual test results recorded in [TEST_RESULTS.md](../testing/TEST_RESULTS.md).
8. Update [CURRENT_HANDOFF.md](../handoffs/CURRENT_HANDOFF.md) whenever the active task or project state changes.
9. Clearly distinguish **planned**, **implemented**, **tested**, and **released** functionality in [IMPLEMENTATION_STATUS.md](../implementation/IMPLEMENTATION_STATUS.md).
10. Documentation must explain **WHY** important decisions were made, not just **WHAT** changed.
11. Never claim something works unless it has been tested.
12. Never silently change approved architecture; supersede via a new ADR instead.

---

## 2. Python Backend Standards (`backend/`)

- **Python Baseline:** Write code compatible with **Python 3.12** (`list[str]`, `dict[str, Any]`, `X | None`).
- **Layer Separation:** `api/v1/` (HTTP only) → `services/` (business rules & atomic `BEGIN IMMEDIATE` transactions) → `repositories/` (SQLAlchemy 2.x queries) → `models/` + `database/`.
- **Time & Numeric Precision:** Always use timezone-aware UTC (`datetime.now(timezone.utc)`) and integer `int` seconds. Never use `float` for wallet/reward math or naive `datetime.utcnow()`.
- **Read-Only GETs:** Never mutate DB rows inside `GET` endpoints.
- **Dependencies:** Keep runtime deps in `backend/requirements.txt` and dev/test deps in `backend/requirements-dev.txt`; pin exact versions after Python 3.12 validation.

---

## 3. Frontend Standards (`dashboard/`)

- **Stack:** Vite + React + TypeScript (strict mode) + Tailwind CSS.
- **Security:** Attach `X-Tymora-Request` on state-changing API calls; never embed permanent API secrets in `VITE_*` variables or frontend code.
- **Dependencies:** Avoid unnecessary libraries; always commit `dashboard/package-lock.json`.
