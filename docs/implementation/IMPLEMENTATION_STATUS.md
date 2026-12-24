# Tymora Implementation Status

**Last Updated:** 2026-12-24  
**Current Release Target:** Tymora v0.1 (`Unreleased`)  
**Current Phase:** Milestones 1–2 (`PR #9`), Stage 0 (`PR #11`), Stage 3.1 (`PR #12`), Stage 3.2 `T1`–`T6` (`PRs #14`–`#19`), Stage 3.3 architecture baseline (`PR #20`), PR A (`#21`), and **PR B (`#22` @ `a230614`) merged**; **PR C (T2 + T3 — Enrollment & Cryptographic Security) implemented pending review/merge** (`371/371` local backend tests passing; **no GitHub Actions CI configured**); **PR D–H, Stage 3.4, and Stage 3.5 remain gated**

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
| Backend Core (`config`, `time`, `ids`, `logging`, `exceptions`, FastAPI lifespan, `/api/v1/health`) | `FEAT-001` | Approved (`ADR-002`, `ADR-009`) | **Implemented** | **Tested** (36 unit + 11 lifespan + 10 ent-policy lifespan/bootstrap tests) | Unreleased | Sync SQLite only (`sqlite`, `sqlite+pysqlite`), single engine per app startup, engine disposal on shutdown/error; `_lifespan` bootstraps both reward and entertainment policies |
| Database Foundation, Dependencies, ORM Models & Migrations (`89e152c6d99e`, `0002`–`0007`) | `FEAT-001` | Approved (`ADR-002`–`008`, `ADR-011`, `ADR-012`) | **Implemented** *(PR `#14` merged; Stage 3.3 PR B T1 pending review)* | **Tested** (Python `3.12.13`: 336/336 backend tests passed in single-process `pytest -q`, incl. 24 DB + 19 Migration 0006 + 12 Migration 0007 tests) | Unreleased | `WAL`, `foreign_keys=ON`, `busy_timeout`, `BEGIN IMMEDIATE`, `app.state` deps, `Migration 0005`, plus `Migration 0006` debt/extension tables and `Migration 0007` Stage 3.3 device enrollment, target snapshots, command/event, recovery audit and nonce schema; lowercase 64-char hex CHECKs; entity-existence FKs (cross-row consistency deferred to T4–T7); historical session/lease rows remain NULL-compatible |
| Localhost Security & CSRF Middleware (`Host`, `Origin`, `Sec-Fetch-Site`, `X-Tymora-Request`, CORS, deny-by-default methods) | `FEAT-002` | Approved (`ADR-006`) | **Implemented** | **Tested** (22 security + Stage 3.2 API security tests) | Unreleased | Browser vs non-browser local service separation; `405` on unsupported methods |
| Focus Sessions, Segments & Audited Recovery Review | `FEAT-003` | Approved (`ADR-004`, `ADR-008`, `ADR-010`, [Stage 5 ADR](../planning/MILESTONE_2_STAGE_5_ARCHITECTURE.md), Stage 3.2 `Q5`) | **Implemented** *(PR `#8` & PR `#17` merged)* | **Tested** (29 focus lifecycle + 12 focus-debt settlement + 6 Milestone 2 cross-stage integration + DB/audit tests) | Unreleased | 9 `/api/v1/sessions*` endpoints, lifespan recovery (`FocusRecoveryIntegrityError`), Commit-Before-409 `>14,400s` guard, `ADR-010` exclusion, atomic FIFO debt repayment + overflow `422` rollback + wallet earn + 7d/durable settlement guard (`Q5` outcome fields) |
| Reward & Entertainment Policy Config (`RewardPolicy` + internal `EntertainmentPolicy`) | `FEAT-004` | Approved (`ADR-003`, Stage 4 Architecture, Stage 3.2 `Q1`) | **Implemented** *(PR `#6` & PR `#15` merged)* | **Tested** (40 reward engine + 34 policy + 10 entertainment-policy + 6 cross-stage integration tests) | Unreleased | Pure `calculate_reward()`, `GET`/`PUT /api/v1/policy`, internal `EntertainmentPolicy` (`900/3600/30` defaults bootstrapped in `_lifespan`; no public entertainment-policy APIs per `Q1`) |
| Ledger Wallet, Credit Lots, Idempotency & FIFO Spending/Reservations | `FEAT-005` | Approved (`ADR-003`, `ADR-011`) | **Implemented** *(Stages 1–3 & Stage 3.1 PR `#12` merged @ `ebeda64`)* | **Tested** (24 DB + 16 idempotency + 32 wallet + 12 FIFO/reservation + 6 cross-stage integration tests) | Unreleased | Earning, `S + A + O_unreserved` cap headroom, trusted-clock FIFO lease reservations, partial reservation accounting, durable `0s` settlement, overdue reservation reconciliation, read-only `/api/v1/wallet` |
| Explicit Extensions, Debt Accounting & FIFO Focus Repayment (**Stage 3.2 Subset of `FEAT-006`**) | `FEAT-006` | Approved (`ADR-012`, Stage 3.2 `Q1`–`Q5`) | **Implemented** *(PRs `#14`–`#19` merged @ `be07da5`)* | **Tested** (19 migration `0006` + 10 ent-policy + 16 debt-ext + 12 focus-debt + 5 debt API tests = 62 focused tests) | Unreleased | `300s` quotes, empty `{}` confirms, cumulative `active`/`consumed`/`released`/`revoked` auths, internal extension lease/report primitives, fail-closed reconciliation, atomic FIFO focus repayment, read-only `/api/v1/debt*` |
| Controlled Entertainment Session HTTP Lifecycle & Agent Leases (**Stage 3.3 Subset of `FEAT-006`**) | `FEAT-006` | Approved (`ADR-010`–`ADR-012`, `ADR-014`–`ADR-018`; **D1–D7** frozen in PR A) | **In Progress** *(PR B merged; PR C T2/T3 implemented pending review; PR D–H unimplemented)* | **Tested (PR C)** (`371/371` backend tests incl. 26 crypto/JCS/key-custody + 9 enrollment/CLI/HMAC/isolation tests) | Unreleased | `POST /api/v1/agent/enrollments`, `GET /api/v1/devices`, `POST /api/v1/devices/{id}/revoke`, local owner CLI, JCS/AES-GCM/Ed25519/DPAPI/POSIX/HMAC primitives implemented in PR C. Targets, entertainment sessions, leases, commands, and recovery (**PR D–H**) remain unimplemented. |
| Basic Web Dashboard UI (`dashboard/`) | `FEAT-007` | Approved (`ADR-009`) | **Planned** | Not Run | Unreleased | `dashboard/` holds `.gitkeep` only |
| Windows Desktop App Enforcement Agent | `FEAT-103` | Approved (`ADR-013`) | **Planned** | Not Run | Unreleased | M3 stage 3.4; user-space, least privilege, owner-generated one-time enrollment tokens, per-device auth and bounded leases; website blocking deferred |
| Activity tracking / browser extension / Android / server analytics | `FEAT-101`, `FEAT-102`, `FEAT-104`, `FEAT-105`, `FEAT-106` | Deferred | **Deferred** | N/A | Post-Milestone 3 | Not part of current M3 scope |


## Milestone 3 Architecture Status

- **Stage 0:** Architecture accepted `2026-12-20`; documented in [Stage 0 Architecture Record](../planning/MILESTONE_3_STAGE_0_ARCHITECTURE_REVIEW.md) and accepted `ADR-011` through `ADR-013`. PR `#11` merged into `main` at `0da86a5`.
- **Stage 3.1 (Merged at `ebeda64` via PR `#12`):** Wallet FIFO spending, reservation accounting, trusted server issuance timestamps, `S + A + O_unreserved` cap headroom, durable `0s`/nonzero lease settlement, `Migration 0005`, and read-only `/api/v1/wallet` extensions verified locally (`262` passing backend tests; no GitHub Actions CI configured).
- **Stage 3.2 (`T1`–`T6` Merged via PRs `#14`–`#19` @ `be07da5`):** Implemented `Migration 0006`, `EntertainmentPolicy` bootstrap (`900s`/`3600s`/`30s`), explicit extension quotes & `{}` confirmations, cumulative `active`/`consumed`/`released`/`revoked` authorizations, fail-closed usage reconciliation & over-repayment checks, trusted-clock internal extension lease/report primitives, atomic FIFO debt repayment + overflow `422` rollback in focus reward settlement, and strictly read-only `/api/v1/debt*` APIs (`62` focused Stage 3.2 tests / `324` total local backend tests passing; no GitHub Actions CI configured).
- **Stage 3.3:** Architecture baseline (`PR #20`), contract freeze (`PR #21`, `e7026ddd`), and T1 database foundation (`PR #22`, `a230614`) are merged. **PR C (T2 + T3)** implements enrollment, owner CLI, `GET /api/v1/devices`, revoke, RFC 8785 JCS, AES-256-GCM, Ed25519/certs/revocations, DPAPI/POSIX key custody, HMAC-SHA256 auth + pre-handler nonce commit, and route-class isolation (pending review/merge). **PR D–H** remain unimplemented and separately gated on owner authorization.
- **Stage 3.4:** Windows desktop enforcement agent — planned, subject to stage-by-stage review and authorization, not started.
- **Stage 3.5:** Dashboard — planned, subject to stage-by-stage review and authorization, not started.
