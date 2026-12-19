# Tymora Current Engineering Handoff

**Handoff Date:** 2026-12-19  
**Current Development Phase:** Tymora `v0.1` — **Milestone 2 Stage 3 Merged; Stage 4 Architecture Decisions Q1–Q4 & 32-Bit Bounds Approved (PR #5 Pending Final Review & Implementation Authorization)**  
**Latest Verified `main` Commit:** `788a98f162719931a8bfe61305050bc14f6252c75e9f84eb7e7724036076d283` (Stage 3 PR #4 merged)  
**Active Proposal Branch:** `docs/005-milestone2-stage4-architecture` (**PR #5**, documentation-only PR into `main`, open and unmerged)  
**Stage 4 Implementation Authorization:** **Not yet authorized** — implementation begins only after final review of PR #5 and explicit authorization.

---

## 1. Project Overview

Tymora is a personal time-intelligence and productivity reward system built around **Work → Earn → Enjoy**. Users complete manual productive focus sessions to earn entertainment credits into a server-authoritative SQLite ledger wallet and spend them via manually controlled timed entertainment sessions, operated as an independent service inside **Lovshik Hub** (`127.0.0.1:8000`).

---

## 2. Approved Architecture & Milestone 2 Scope (`Option B: Focus-to-Earn`)

- **Approved Core ADRs:** `ADR-001` through `ADR-010` ([docs/adr/](../adr/README.md)).
- **Approved Milestone 2 Scope (Option B):** Implement `FEAT-003` (focus lifecycle, segments, startup/>4h recovery & audit), `FEAT-004` (reward calculation & versioned policy API), and the earning/expiry/`WalletAllocation`/read-only slice of `FEAT-005`. Defer FIFO spending allocation and `FEAT-006` (timed entertainment sessions) to **Milestone 3**.
- **Milestone 2 Staged Implementation Sequence:**
  1. **Stage 1 (Merged at `3843e94`):** Synchronous SQLite driver hardening, `FocusSession.review_audits` `delete-orphan` removal, `env.py` SQLite FK migration lifecycle, and online-only Migration `0002_wallet_tx_sign_invariant`.
  2. **Stage 2 (Merged at `e14a5dc`):** FastAPI `lifespan`, `app.state` DB dependencies (`dependencies.py`), atomic default `RewardPolicy` startup bootstrap (`BEGIN IMMEDIATE`), and reusable transaction-scoped 7-day `IdempotencyRecord` infrastructure.
  3. **Stage 3 (Merged at `788a98f` via PR #4):** Wallet repositories (`wallet_repository.py`), write-path overdue lot expiry materialization (`materialize_expired_lots`), atomic earning (`earn_credits` / `earn_credits_in_tx`) with pre-transaction UUIDv4 validation, policy provenance & permanent positive-earning ledger idempotency, and strictly read-only `GET /api/v1/wallet` + `GET /api/v1/wallet/transactions`.
  4. **Stage 4 (Architecture Decisions Owner-Approved in PR #5 — Awaiting Final Review & Implementation Authorization):** Pure reward calculator (`FEAT-004`), `GET`/`PUT /api/v1/policy`, immediate non-terminal session reassignment, `focus_session_policy_audits` + portable 32-bit policy integer bounds (`Migration 0003`) specified in [MILESTONE_2_STAGE_4_ARCHITECTURE.md](../planning/MILESTONE_2_STAGE_4_ARCHITECTURE.md).
  5. **Stage 5 (Not yet authorized):** Focus lifecycle (`POST/GET /sessions*`, `pause`, `resume`, `complete`, `cancel`, `review`), `>14,400s` commit-before-409 `needs_review`, startup recovery, `ADR-010` mutual exclusion, and terminal zero-credit completion protection.
  6. **Stage 6 (Not yet authorized):** Full regression suite, security & migration checks, and complete documentation update.

---

## 3. Approved Stage 4 Architecture Summary (`docs/planning/MILESTONE_2_STAGE_4_ARCHITECTURE.md`)

All four design decisions and portable bounds are **OWNER APPROVED**:
- **Q1 (Option A — Immediate Policy Application):** Inside `BEGIN IMMEDIATE`, `PUT /api/v1/policy` immediately reassigns all non-terminal focus sessions (`active`, `paused`, `needs_review`) to the newly active policy ID; `completed`/`cancelled` sessions retain historical `policy_id`; existing `wallet_transactions`, `credit_lots`, balances, and `expires_at` remain untouched; new sessions use the new active policy.
- **Q2 (Option 2A — Cap Lowering Allowed):** Lowering `max_balance_seconds` below live wallet balance is allowed; existing credits remain spendable with unchanged expiry; Stage 3 `earn_credits_in_tx` clamps new rewards to `headroom`; `PUT /policy` never materializes expired lots or writes ledger entries; dashboard warning deferred to `FEAT-007`.
- **Q3 (Option 3A — Identical Policy No-Op):** Identical `PUT /api/v1/policy` submissions return `200 OK` with the existing active policy and perform zero DB writes (no new policy row, no session reassignment, no audit records).
- **Q4 (Option 4A — Policy Reassignment Audit via Migration `0003`):** Add append-only `focus_session_policy_audits` (`focus_session_id`, `previous_policy_id`, `new_policy_id`, `reason`, `reassigned_at`, `created_at`) via Alembic Migration `0003_focus_policy_reassignment_audit`, preserving FK parent-delete restriction and ordered multi-hop history (`P1 → P2 → P3`).
- **Portable 32-Bit Integer Bounds:** Enforce `<= 2,147,483,647` (alongside `>= 1` / `>= 60` lower bounds and strict non-boolean `int` validation) across `PolicyUpdateRequest`, `policy_service`, `reward_service`, `RewardPolicy` ORM `CheckConstraint`s, and Migration `0003` (with online preflight and SQLite batch partial-index preservation, leaving Migrations `0001` and `0002` untouched).

---

## 4. Stage 3 Merged Verification Baseline (on `main` at `788a98f`)

- **Focused Wallet Suite (`tests/test_wallet.py`):** `32 passed, 0 failed` (`65` expected warnings) in `3.67s` (local).
- **Full Backend Suite (`pytest -v`):** `130 passed, 0 failed` (`119` expected warnings) in `6.02s` (local; no GitHub Actions CI configured).
- **Dependency & Alembic Checks:** `pip check` clean (`exit 0`); `alembic upgrade head` & `alembic check` → `No new upgrade operations detected.` (`exit 0`).

---

## 5. Relevant File Paths

- Stage 4 Proposal: [MILESTONE_2_STAGE_4_ARCHITECTURE.md](../planning/MILESTONE_2_STAGE_4_ARCHITECTURE.md)
- Existing Policy & Wallet Code: [policy.py](../../backend/app/models/policy.py) · [focus.py](../../backend/app/models/focus.py) · [policy_repository.py](../../backend/app/repositories/policy_repository.py) · [policy_service.py](../../backend/app/services/policy_service.py) · [wallet_service.py](../../backend/app/services/wallet_service.py) · [wallet.py](../../backend/app/api/v1/wallet.py) · [wallet.py](../../backend/app/schemas/wallet.py)
- Core, DB & Migrations: [exceptions.py](../../backend/app/core/exceptions.py) · [ids.py](../../backend/app/core/ids.py) · [time.py](../../backend/app/core/time.py) · [security.py](../../backend/app/core/security.py) · [session.py](../../backend/app/database/session.py) · [dependencies.py](../../backend/app/database/dependencies.py) · [env.py](../../backend/migrations/env.py)
- Docs: [ADR-002](../adr/ADR-002-synchronous-sqlalchemy-sqlite-wal.md) · [ADR-003](../adr/ADR-003-ledger-credit-lots-and-fifo-expiry.md) · [ADR-008](../adr/ADR-008-interrupted-focus-recovery-and-audit.md) · [API_SPEC.md](../api/API_SPEC.md) · [DATABASE.md](../database/DATABASE.md) · [FEATURE_BACKLOG.md](../planning/FEATURE_BACKLOG.md) · [IMPLEMENTATION_STATUS.md](../implementation/IMPLEMENTATION_STATUS.md) · [TEST_RESULTS.md](../testing/TEST_RESULTS.md) · [KNOWN_ISSUES.md](../testing/KNOWN_ISSUES.md)

---

## 6. Known Issues

- `ENV-001`: Host uses `py -V:Astral/CPython3.12.13` instead of `py -3.12`.
- `DB-001`: Alembic emits expected reflection warnings for `uq_focus_sessions_single_open` and `uq_entertainment_sessions_single_open`. Migration `0002` intentionally requires online execution (`--sql` rejected).
- `TEST-001`: `fastapi.testclient` emits `StarletteDeprecationWarning` for `httpx` vs `httpx2`.
- `IMPL-002`: Permanent positive-earning ledger replay returns `requested_reward_seconds = null` and `forfeited_seconds = null` once the 7-day `idempotency_records` cache expires; zero-credit earnings create no permanent ledger rows and rely on the 7-day cache plus Stage 5 terminal `focus_sessions` state.
- See [KNOWN_ISSUES.md](../testing/KNOWN_ISSUES.md) for details.

---

## 7. Next Authorized Step

**Await final architecture review of PR #5 and explicit Stage 4 implementation authorization.**  
Do not modify application code, create Migration `0003`, merge PR #5, or begin Stage 4 implementation until explicitly authorized.
