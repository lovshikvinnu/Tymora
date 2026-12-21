# Tymora Implementation Status

**Last Updated:** 2026-12-21  
**Current Release Target:** Tymora v0.1 (`Unreleased`)  
**Current Phase:** Milestone 2 Stages 1–6, Milestone 3 Stage 0 (`PR #11`, `0da86a5`), and **Milestone 3 Stage 3.1 (`PR #12`, `ebeda64`) complete and merged (`262` local passing backend tests; no GitHub Actions CI configured)**; **Stage 3.2 (Debt Accounting & Reward Settlement) in architecture planning gate (Stages 3.2+ unimplemented)**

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
| Database Foundation, Dependencies, 14 ORM Models & Migrations (`89e152c6d99e`, `0002`–`0005`) | `FEAT-001` | Approved (`ADR-002`–`008`, `ADR-011`) | **Implemented** *(PR `#12` merged)* | **Tested** (24 DB/migration + 11 lifespan/dep tests) | Unreleased | `WAL`, `foreign_keys=ON`, `busy_timeout`, `BEGIN IMMEDIATE`, `app.state` deps, Migrations `0003`–`0004`, plus `Migration 0005` (`entertainment_session_leases`, `credit_lot_reservations`, `entertainment_lease_reports`, partial `uq_wallet_tx_entertainment_lease`) |
| Localhost Security & CSRF Middleware (`Host`, `Origin`, `Sec-Fetch-Site`, `X-Tymora-Request`, CORS, deny-by-default methods) | `FEAT-002` | Approved (`ADR-006`) | **Implemented** | **Tested** (22 API/security tests) | Unreleased | Browser vs non-browser local service separation; `405` on unsupported methods |
| Focus Sessions, Segments & Audited Recovery Review | `FEAT-003` | Approved (`ADR-004`, `ADR-008`, `ADR-010`, [Stage 5 Architecture Decision Record](../planning/MILESTONE_2_STAGE_5_ARCHITECTURE.md), `Q1`–`Q6`) | **Implemented** *(PR `#8` merged)* | **Tested** (29 focus lifecycle + 6 Milestone 2 cross-stage integration + DB/audit tests) | Unreleased | 9 `/api/v1/sessions*` endpoints, lifespan recovery (`FocusRecoveryIntegrityError`), Commit-Before-409 `>14,400s` guard (`pause`/`complete`/`cancel`), `ADR-010` exclusion, `reward_service` + `wallet_service` + 7d idempotency closing zero-credit replay gap, `0..POSTGRES_INT32_MAX` duration bounds |
| Reward Calculation Engine & Policy Config | `FEAT-004` | Approved (`ADR-003`, Stage 4 Architecture) | **Implemented** *(PR `#6` merged)* | **Tested** (40 reward engine + 34 policy + 6 cross-stage integration tests) | Unreleased | Pure `calculate_reward()`, `GET`/`PUT /api/v1/policy`, identical no-op (`Q3`), immediate non-terminal reassignment (`Q1`), cap lowering allowed (`Q2`), monotonic `focus_session_policy_audits` (`Q4`), `POSTGRES_INT32_MAX` bounds |
| Ledger Wallet, Credit Lots, Idempotency & FIFO Spending/Reservations | `FEAT-005` | Approved (`ADR-003`, `ADR-011`) | **Implemented** *(Stages 1–3 & Stage 3.1 PR `#12` merged @ `ebeda64`)* | **Tested** (24 DB + 16 idempotency + 32 wallet + 12 FIFO/reservation + 6 cross-stage integration tests) | Unreleased | Earning, `S + A + O_unreserved` cap headroom, trusted-clock FIFO lease reservations (no expiry clamping), partial reservation accounting, durable `0s` settlement, overdue reservation reconciliation, read-only `/api/v1/wallet` (`reserved_balance_seconds` + per-lot `reserved_seconds`/`spendable_seconds`) |
| Controlled Entertainment, Live Entitlements & Explicit Extensions | `FEAT-006` | Approved (`ADR-010`–`ADR-012`) | **Planned** | Not Run | Unreleased | M3 stages 3.2–3.3; sequential 30s max leases, lot reservations, one spend transaction per positive lease report, explicit extension only, separate FIFO debt repayment; not implemented |
| Basic Web Dashboard UI (`dashboard/`) | `FEAT-007` | Approved (`ADR-009`) | **Planned** | Not Run | Unreleased | `dashboard/` holds `.gitkeep` only |
| Windows Desktop App Enforcement Agent | `FEAT-103` | Approved (`ADR-013`) | **Planned** | Not Run | Unreleased | M3 stage 3.4; user-space, least privilege, owner-generated one-time enrollment tokens, per-device auth and bounded leases; website blocking deferred |
| Activity tracking / browser extension / Android / server analytics | `FEAT-101`, `FEAT-102`, `FEAT-104`, `FEAT-105`, `FEAT-106` | Deferred | **Deferred** | N/A | Post-Milestone 3 | Not part of current M3 scope |


## Milestone 3 Architecture Status

- **Stage 0:** Architecture accepted `2026-12-20`; documented in [Stage 0 Architecture Record](../planning/MILESTONE_3_STAGE_0_ARCHITECTURE_REVIEW.md) and accepted `ADR-011` through `ADR-013`. PR `#11` merged into `main` at `0da86a5`.
- **Stage 3.1 (Merged at `ebeda64` via PR `#12`):** Wallet FIFO spending, reservation accounting, trusted server issuance timestamps, `S + A + O_unreserved` cap headroom, durable `0s`/nonzero lease settlement, `Migration 0005`, and read-only `/api/v1/wallet` extensions verified locally (`262` passing backend tests; no GitHub Actions CI configured).
- **Stage 3.2 (Next Planning Gate — Unimplemented):** Explicit extension authorizations (`900s`/`3,600s`, mutually consistent `active`/`consumed`/`released`/`revoked` invariants, fail-closed reconciliation), non-expiring debt lots, atomic FIFO debt repayment from focus rewards (durable `FocusRewardSettlement` retry protection, `POSTGRES_INT32_MAX` overflow rollback), and read-only `/api/v1/debt*` APIs — finalized implementation plan in [MILESTONE_3_STAGE_2_ARCHITECTURE.md](../planning/MILESTONE_3_STAGE_2_ARCHITECTURE.md); awaiting independent follow-up review and explicit owner authorization.
- **Stage 3.3:** Controlled entertainment session lifecycle & lease endpoints — planned, subject to stage-by-stage review and authorization, not started.
- **Stage 3.4:** Windows desktop enforcement agent — planned, subject to stage-by-stage review and authorization, not started.
- **Stage 3.5:** Dashboard — planned, subject to stage-by-stage review and authorization, not started.
