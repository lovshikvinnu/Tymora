# Tymora Implementation Status

**Last Updated:** 2026-12-20  
**Current Release Target:** Tymora v0.1 (`Unreleased`)  
**Current Phase:** Milestone 2 Stages 1–6 Complete and merged to `main` (Stage 5 PR `#8`, Stage 6 PR `#9`); accepted Stage 5 architecture decision record integrated at `docs/planning/MILESTONE_2_STAGE_5_ARCHITECTURE.md`; PR `#7` closed after documentation integration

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
| Database Foundation, Dependencies, 11 ORM Models & Migrations (`89e152c6d99e`, `0002`, `0003`, `0004`) | `FEAT-001` | Approved (`ADR-002`–`008`) | **Implemented** | **Tested** (19 DB/migration + 11 lifespan/dep tests) | Unreleased | `WAL`, `foreign_keys=ON`, `busy_timeout`, `BEGIN IMMEDIATE`, `app.state` deps, `Migration 0003` policy bounds/audit, `Migration 0004` focus duration bounds |
| Localhost Security & CSRF Middleware (`Host`, `Origin`, `Sec-Fetch-Site`, `X-Tymora-Request`, CORS, deny-by-default methods) | `FEAT-002` | Approved (`ADR-006`) | **Implemented** | **Tested** (22 API/security tests) | Unreleased | Browser vs non-browser local service separation; `405` on unsupported methods |
| Focus Sessions, Segments & Audited Recovery Review | `FEAT-003` | Approved (`ADR-004`, `ADR-008`, `ADR-010`, [Stage 5 Architecture Decision Record](../planning/MILESTONE_2_STAGE_5_ARCHITECTURE.md), `Q1`–`Q6`) | **Implemented** *(PR `#8` merged)* | **Tested** (29 focus lifecycle + 6 Milestone 2 cross-stage integration + DB/audit tests) | Unreleased | 9 `/api/v1/sessions*` endpoints, lifespan recovery (`FocusRecoveryIntegrityError`), Commit-Before-409 `>14,400s` guard (`pause`/`complete`/`cancel`), `ADR-010` exclusion, `reward_service` + `wallet_service` + 7d idempotency closing zero-credit replay gap, `0..POSTGRES_INT32_MAX` duration bounds |
| Reward Calculation Engine & Policy Config | `FEAT-004` | Approved (`ADR-003`, Stage 4 Architecture) | **Implemented** *(PR `#6` merged)* | **Tested** (40 reward engine + 34 policy + 6 cross-stage integration tests) | Unreleased | Pure `calculate_reward()`, `GET`/`PUT /api/v1/policy`, identical no-op (`Q3`), immediate non-terminal reassignment (`Q1`), cap lowering allowed (`Q2`), monotonic `focus_session_policy_audits` (`Q4`), `POSTGRES_INT32_MAX` bounds |
| Ledger Wallet, Credit Lots, Idempotency & FIFO Expiry | `FEAT-005` | Approved (`ADR-003`) | **Partially Implemented** *(Stages 1–3 merged; Stage 6 cross-stage verified)* | **Tested** (DB constraint + 16 idempotency + 32 wallet + 6 cross-stage integration tests) | Unreleased | `wallet_repository`, `wallet_service` (`earn_credits`, `materialize_expired_lots`), `GET /api/v1/wallet`, and `GET /api/v1/wallet/transactions` implemented & tested locally; zero-credit replay relies on 7d cache + Stage 5 terminal state; FIFO spending deferred to Milestone 3 |
| Timed Entertainment Sessions & Overdraft Settlement | `FEAT-006` | Approved (`ADR-005`, `ADR-007`, `ADR-010`) | **Planned** | Not Run | Unreleased | Deferred to Milestone 3 alongside FIFO spending |
| Basic Web Dashboard UI (`dashboard/`) | `FEAT-007` | Approved (`ADR-009`) | **Planned** | Not Run | Unreleased | `dashboard/` holds `.gitkeep` only |
| Windows Agent / Extension / Android / Enforcement / Sync | `FEAT-101`–`105` | Deferred | **Deferred** | N/A | Post-v0.1 (`v0.2`–`v1.0`) | Explicitly excluded from v0.1 |
