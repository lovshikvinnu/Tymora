# Tymora Implementation Status

**Last Updated:** 2026-12-19  
**Current Release Target:** Tymora v0.1 (`Unreleased`)  
**Current Phase:** Milestone 2 Stage 3 (PR #4 Review Corrections Complete) on `feat/004-milestone2-stage3-wallet-ledger` (Awaiting Fresh Stage 3 Review)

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
| Database Foundation, Dependencies, 10 ORM Models & Migrations (`89e152c6d99e`, `0002_wallet_tx_sign_invariant`) | `FEAT-001` | Approved (`ADR-002`–`008`) | **Implemented** | **Tested** (13 DB/migration + 11 lifespan/dep tests) | Unreleased | `WAL`, `foreign_keys=ON`, `busy_timeout`, `BEGIN IMMEDIATE`, `app.state` deps (`dependencies.py`) |
| Localhost Security & CSRF Middleware (`Host`, `Origin`, `Sec-Fetch-Site`, `X-Tymora-Request`, CORS, deny-by-default methods) | `FEAT-002` | Approved (`ADR-006`) | **Implemented** | **Tested** (22 API/security tests) | Unreleased | Browser vs non-browser local service separation; `405` on unsupported methods |
| Focus Sessions, Segments & Audited Recovery Review | `FEAT-003` | Approved (`ADR-004`, `ADR-008`, `ADR-010`) | **Planned** *(ORM guard only)* | ORM FK/cascade tested | Unreleased | Services, repos & `/sessions*` APIs pending Milestone 2 Stage 5 |
| Reward Calculation Engine & Policy Config | `FEAT-004` | Approved (`ADR-003`) | **Planned** *(startup default seed only)* | Startup seeding tested | Unreleased | `policy_repository`/`policy_service` startup seeding complete; reward math & `GET`/`PUT /policy` pending Stage 4 |
| Ledger Wallet, Credit Lots, Idempotency & FIFO Expiry | `FEAT-005` | Approved (`ADR-003`) | **Partially Implemented** *(Stage 1 sign constraint, Stage 2 `idempotency_service`, Stage 3 earn/expiry/read APIs — PR #4 review fixes)* | **Tested** (DB constraint + 16 idempotency + 31 wallet tests) | Unreleased | `wallet_repository`, `wallet_service` (`earn_credits`, `materialize_expired_lots`), `GET /api/v1/wallet`, and `GET /api/v1/wallet/transactions` implemented & tested locally; zero-credit replay relies on 7d cache + Stage 5 terminal state; FIFO spending deferred to Milestone 3 |
| Timed Entertainment Sessions & Overdraft Settlement | `FEAT-006` | Approved (`ADR-005`, `ADR-007`, `ADR-010`) | **Planned** | Not Run | Unreleased | Deferred to Milestone 3 alongside FIFO spending |
| Basic Web Dashboard UI (`dashboard/`) | `FEAT-007` | Approved (`ADR-009`) | **Planned** | Not Run | Unreleased | `dashboard/` holds `.gitkeep` only |
| Windows Agent / Extension / Android / Enforcement / Sync | `FEAT-101`–`105` | Deferred | **Deferred** | N/A | Post-v0.1 (`v0.2`–`v1.0`) | Explicitly excluded from v0.1 |
