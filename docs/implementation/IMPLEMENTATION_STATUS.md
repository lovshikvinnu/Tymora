# Tymora Implementation Status

**Last Updated:** 2026-12-19  
**Current Release Target:** Tymora v0.1 (`Unreleased`)  
**Current Phase:** Milestone 2 Stage 4 Complete (`FEAT-004`: Reward Calculation Engine, Versioned Policy APIs, Immediate Non-Terminal Reassignment & `Migration 0003`) on `feat/005-milestone2-stage4-reward-policy` (Awaiting Stage 4 PR Review)

---

## Status Legend
- **Planned:** Approved in specifications/backlog; implementation not started.
- **Implemented:** Code written; awaiting test completion.
- **Tested:** Automated tests executed and recorded in [TEST_RESULTS.md](../testing/TEST_RESULTS.md).
- **Released:** Verified and included in a tagged release.

---

## Component & Feature Matrix

| Area / Feature | Backlog ID | Decision Status | Implementation Status | Test Status | Release Status | Notes |
| --- | --- | --- | --- | --- | --- | --- |
| Backend Core (`config`, `time`, `ids`, `logging`, `exceptions`, FastAPI lifespan, `/api/v1/health`) | `FEAT-001` | Approved (`ADR-002`, `ADR-009`) | **Implemented** | **Tested** (36 unit + 11 lifespan/dependency tests) | Unreleased | Sync SQLite only (`sqlite`, `sqlite+pysqlite`), single engine per app startup, engine disposal on shutdown/error |
| Database Foundation, Dependencies, 11 ORM Models & Migrations (`89e152c6d99e`, `0002`, `0003`) | `FEAT-001` | Approved (`ADR-002`–`008`) | **Implemented** | **Tested** (16 DB/migration + 11 lifespan/dep tests) | Unreleased | `WAL`, `foreign_keys=ON`, `busy_timeout`, `BEGIN IMMEDIATE`, `app.state` deps, `Migration 0003` policy bounds & reassignment audit |
| Localhost Security & CSRF Middleware (`Host`, `Origin`, `Sec-Fetch-Site`, `X-Tymora-Request`, CORS, deny-by-default methods) | `FEAT-002` | Approved (`ADR-006`) | **Implemented** | **Tested** (22 API/security tests) | Unreleased | Browser vs non-browser local service separation; `405` on unsupported methods |
| Focus Sessions, Segments & Audited Recovery Review | `FEAT-003` | Approved (`ADR-004`, `ADR-008`, `ADR-010`) | **Planned** *(ORM guard + Stage 4 policy audit table only)* | ORM FK/cascade & audit constraint tested | Unreleased | Services, repos & `/sessions*` APIs + Stage 5 persisted duration bounds pending Milestone 2 Stage 5 |
| Reward Calculation Engine & Policy Config | `FEAT-004` | Approved (`ADR-003`, Stage 4 Architecture) | **Implemented** | **Tested** (40 reward engine + 34 policy tests) | Unreleased | Pure `calculate_reward()`, `GET`/`PUT /api/v1/policy`, identical no-op (`Q3`), immediate non-terminal reassignment (`Q1`), cap lowering allowed (`Q2`), monotonic `focus_session_policy_audits` (`Q4`), `POSTGRES_INT32_MAX` bounds |
| Ledger Wallet, Credit Lots, Idempotency & FIFO Expiry | `FEAT-005` | Approved (`ADR-003`) | **Partially Implemented** *(Stage 1 sign constraint, Stage 2 `idempotency_service`, Stage 3 earn/expiry/read APIs)* | **Tested** (DB constraint + 16 idempotency + 32 wallet tests) | Unreleased | `wallet_repository`, `wallet_service` (`earn_credits`, `materialize_expired_lots`), `GET /api/v1/wallet`, and `GET /api/v1/wallet/transactions` implemented & tested locally; zero-credit replay relies on 7d cache + Stage 5 terminal state; FIFO spending deferred to Milestone 3 |
| Timed Entertainment Sessions & Overdraft Settlement | `FEAT-006` | Approved (`ADR-005`, `ADR-007`, `ADR-010`) | **Planned** | Not Run | Unreleased | Deferred to Milestone 3 alongside FIFO spending |
| Basic Web Dashboard UI (`dashboard/`) | `FEAT-007` | Approved (`ADR-009`) | **Planned** | Not Run | Unreleased | `dashboard/` holds `.gitkeep` only |
| Windows Agent / Extension / Android / Enforcement / Sync | `FEAT-101`–`105` | Deferred | **Deferred** | N/A | Post-v0.1 (`v0.2`–`v1.0`) | Explicitly excluded from v0.1 |
