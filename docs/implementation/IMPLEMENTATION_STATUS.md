# Tymora Implementation Status

**Last Updated:** 2026-12-19  
**Current Release Target:** Tymora v0.1 (`Unreleased`)  
**Current Phase:** Milestone 2 Stage 1 (DB Hardening, ORM Audit/Sign Guards & Migration `0002`) Complete on `feat/002-milestone2-stage1-db-hardening` (Awaiting Stage 1 Review)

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
| Backend Core (`config`, `time`, `ids`, `logging`, `exceptions`, `/api/v1/health`) | `FEAT-001` | Approved (`ADR-002`, `ADR-009`) | **Implemented** | **Tested** (36 unit tests + live uvicorn) | Unreleased | Sync SQLite driver enforcement (`sqlite`, `sqlite+pysqlite` only) |
| Database Foundation, 10 ORM Models & Migrations (`89e152c6d99e`, `0002_wallet_tx_sign_invariant`) | `FEAT-001` | Approved (`ADR-002`–`008`) | **Implemented** | **Tested** (12 DB/migration tests + `alembic check`) | Unreleased | `WAL`, `foreign_keys=ON`, `busy_timeout`, `BEGIN IMMEDIATE`, migration-safe FK lifecycle in `env.py` |
| Localhost Security & CSRF Middleware (`Host`, `Origin`, `Sec-Fetch-Site`, `X-Tymora-Request`, CORS, deny-by-default methods) | `FEAT-002` | Approved (`ADR-006`) | **Implemented** | **Tested** (22 API/security tests) | Unreleased | Browser vs non-browser local service separation; `405` on unsupported methods |
| Focus Sessions, Segments & Audited Recovery Review | `FEAT-003` | Approved (`ADR-004`, `ADR-008`, `ADR-010`) | **Planned** *(Stage 1 ORM guard only)* | ORM FK/cascade tested | Unreleased | `FocusSession.review_audits` `delete-orphan` removed in Stage 1; services/APIs pending Stages 2–5 |
| Reward Calculation Engine & Policy Config | `FEAT-004` | Approved (`ADR-003`) | **Planned** | Not Run | Unreleased | `reward_policies` table ready; calculator & policy APIs scheduled for Milestone 2 Stage 4 |
| Ledger Wallet, Credit Lots & FIFO Expiry | `FEAT-005` | Approved (`ADR-003`) | **Partially Implemented** *(DB `ck_wallet_transactions_sign` + `0002`)* | DB constraint & migration tested | Unreleased | Service/API earning/expiry/reads in Milestone 2 Stage 3; FIFO spend deferred to Milestone 3 |
| Timed Entertainment Sessions & Overdraft Settlement | `FEAT-006` | Approved (`ADR-005`, `ADR-007`, `ADR-010`) | **Planned** | Not Run | Unreleased | Deferred to Milestone 3 alongside FIFO spending |
| Basic Web Dashboard UI (`dashboard/`) | `FEAT-007` | Approved (`ADR-009`) | **Planned** | Not Run | Unreleased | `dashboard/` holds `.gitkeep` only |
| Windows Agent / Extension / Android / Enforcement / Sync | `FEAT-101`–`105` | Deferred | **Deferred** | N/A | Post-v0.1 (`v0.2`–`v1.0`) | Explicitly excluded from v0.1 |
