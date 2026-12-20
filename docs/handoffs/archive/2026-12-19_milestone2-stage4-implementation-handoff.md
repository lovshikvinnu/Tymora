# Archived Tymora Engineering Handoff — 2026-12-19

> Historical snapshot from before Stage 4 implementation PR `#6` was merged and before Stage 5 decisions `Q1`–`Q6` were approved. Preserved for project history only; its branch, authorization, and next-step statements are superseded by [the current handoff](../CURRENT_HANDOFF.md). Do not treat this snapshot as current project status.


**Handoff Date:** 2026-12-19  
**Current Development Phase:** Tymora `v0.1` — **Milestone 2 Stage 4 Implemented (`FEAT-004`: Reward Calculation Engine, Policy Configuration APIs, Immediate Non-Terminal Reassignment & `Migration 0003`) — PR Open & Awaiting Architecture Review**  
**Base Verified `main` Commit:** `16a7a43dad0b7b017bbd9048682f2ec59a0d508f8ca114b1fb2fa8ef100deba2` (Stage 4 Architecture PR #5 merged)  
**Active Implementation Branch:** `feat/005-milestone2-stage4-reward-policy`  
**Stage 5 Authorization:** **Not Authorized** — Stage 4 PR awaits review and owner merge approval; Stage 5 must not start yet.

---

## 1. Project Overview

Tymora is a personal time-intelligence and productivity reward system built around **Work → Earn → Enjoy**. Users complete manual productive focus sessions to earn entertainment credits into a server-authoritative SQLite ledger wallet and spend them via manually controlled timed entertainment sessions, operated as an independent service inside **Lovshik Hub** (`127.0.0.1:8000`).

---

## 2. Approved Architecture & Milestone 2 Progress (`Option B: Focus-to-Earn`)

- **Approved Core ADRs:** `ADR-001` through `ADR-010` ([docs/adr/](../../adr/README.md)).
- **Milestone 2 Staged Implementation Sequence:**
  1. **Stage 1 (Merged at `3843e94`):** Synchronous SQLite driver hardening, `FocusSession.review_audits` `delete-orphan` removal, `env.py` SQLite FK migration lifecycle, and online-only Migration `0002_wallet_tx_sign_invariant`.
  2. **Stage 2 (Merged at `e14a5dc`):** FastAPI `lifespan`, `app.state` DB dependencies (`dependencies.py`), atomic default `RewardPolicy` startup bootstrap (`BEGIN IMMEDIATE`), and reusable transaction-scoped 7-day `IdempotencyRecord` infrastructure.
  3. **Stage 3 (Merged at `788a98f` via PR #4):** Wallet repositories (`wallet_repository.py`), write-path overdue lot expiry materialization (`materialize_expired_lots`), atomic earning (`earn_credits` / `earn_credits_in_tx`), and strictly read-only `GET /api/v1/wallet` + `GET /api/v1/wallet/transactions`.
  4. **Stage 4 (Implemented on `feat/005-milestone2-stage4-reward-policy`, awaiting PR review):**
     - `backend/app/core/constants.py`: Shared runtime constant `POSTGRES_INT32_MAX = 2_147_483_647`.
     - `backend/app/models/policy.py`, `backend/app/models/focus.py`, `backend/migrations/versions/0003_focus_policy_reassignment_audit.py`: `RewardPolicy` portable 32-bit upper-bound `CheckConstraint`s + `FocusSessionPolicyAudit` (`sequence_number >= 1`, `UNIQUE (focus_session_id, sequence_number)`, `previous_policy_id != new_policy_id`, `length(trim(reason)) >= 1`, FK parent-delete protection); online-only Migration `0003` freezing `_FROZEN_INT32_MAX = 2147483647` independently of runtime constants.
     - `backend/app/services/reward_service.py`: Pure, ORM-independent `RewardPolicyRules`, `RewardCalculationResult`, and `calculate_reward(total_active_seconds, policy_rules)` using integer floor division above `min_earning_interval_seconds` (`total_active_seconds` accepts arbitrary non-negative Python `int`s; policy rules enforce `1..POSTGRES_INT32_MAX`; booleans rejected).
     - `backend/app/schemas/common.py`, `schemas/wallet.py`, `schemas/policy.py`: Shared `UtcDateTime`, `PolicyResponse`, and `PolicyUpdateRequest` (`StrictInt`, `extra="forbid"`, `1`/`60 .. POSTGRES_INT32_MAX`).
     - `backend/app/repositories/policy_repository.py`, `backend/app/services/policy_service.py`, `backend/app/api/v1/policy.py`, `backend/app/api/v1/router.py`: Strictly read-only `GET /api/v1/policy` (`500 INTERNAL_ERROR` if missing/corrupted) and atomic `BEGIN IMMEDIATE` `PUT /api/v1/policy` implementing owner decisions `Q1`–`Q4` (immediate reassignment of `active`/`paused`/`needs_review` sessions, cap reduction allowed without altering existing credits/expiries, identical zero-write no-op, and per-session `MAX(sequence_number) + 1` audit insertion).
  5. **Stage 5 (Not yet authorized):** Focus lifecycle (`POST/GET /sessions*`, `pause`, `resume`, `complete`, `cancel`, `review`), `>14,400s` commit-before-409 `needs_review`, startup recovery, `ADR-010` mutual exclusion, terminal zero-credit completion protection, and `0..2,147,483,647` persisted focus-duration enforcement.
  6. **Stage 6 (Not yet authorized):** Final regression suite, security & migration checks, and complete Milestone 2 sign-off.

---

## 3. Latest Stage 4 Verification Summary (Local Execution Only)

- **Reward Engine (`tests/test_reward_engine.py`):** `40 passed, 0 failed` (`0.29s`).
- **Policy API & Service (`tests/test_policy.py`):** `34 passed, 0 failed` (`69` expected warnings, `3.30s`).
- **Database & Migration `0003` (`tests/test_database.py`):** `16 passed, 0 failed` (`36` expected warnings, `1.57s`).
- **Full Backend Suite (`pytest -v`):** `207 passed, 0 failed` (`195` expected warnings) in `8.93s` (`test_core`: 36, `test_database`: 16, `test_idempotency`: 16, `test_lifespan_and_dependencies`: 11, `test_policy`: 34, `test_reward_engine`: 40, `test_security`: 22, `test_wallet`: 32). No GitHub Actions CI configured; all checks run locally.
- **Dependencies & Alembic:** `pip check` → `No broken requirements found.`; temporary-DB `alembic upgrade head` → `check` → `downgrade -1` → `upgrade head` → `check` → `No new upgrade operations detected.` (`exit 0`).

---

## 4. Relevant File Paths

- Architecture Spec: [MILESTONE_2_STAGE_4_ARCHITECTURE.md](../../planning/MILESTONE_2_STAGE_4_ARCHITECTURE.md)
- New / Updated Stage 4 Code: [constants.py](../../../backend/app/core/constants.py) · [policy.py](../../../backend/app/models/policy.py) · [focus.py](../../../backend/app/models/focus.py) · [0003_focus_policy_reassignment_audit.py](../../../backend/migrations/versions/0003_focus_policy_reassignment_audit.py) · [reward_service.py](../../../backend/app/services/reward_service.py) · [common.py](../../../backend/app/schemas/common.py) · [policy.py](../../../backend/app/schemas/policy.py) · [wallet.py](../../../backend/app/schemas/wallet.py) · [policy_repository.py](../../../backend/app/repositories/policy_repository.py) · [policy_service.py](../../../backend/app/services/policy_service.py) · [policy.py](../../../backend/app/api/v1/policy.py) · [router.py](../../../backend/app/api/v1/router.py)
- Stage 4 Tests: [test_reward_engine.py](../../../backend/tests/test_reward_engine.py) · [test_policy.py](../../../backend/tests/test_policy.py) · [test_database.py](../../../backend/tests/test_database.py)
- Docs: [API_SPEC.md](../../api/API_SPEC.md) · [DATABASE.md](../../database/DATABASE.md) · [FEATURE_BACKLOG.md](../../planning/FEATURE_BACKLOG.md) · [FEATURE_LOG.md](../../implementation/FEATURE_LOG.md) · [IMPLEMENTATION_STATUS.md](../../implementation/IMPLEMENTATION_STATUS.md) · [CHANGELOG.md](../../implementation/CHANGELOG.md) · [TEST_PLAN.md](../../testing/TEST_PLAN.md) · [TEST_RESULTS.md](../../testing/TEST_RESULTS.md) · [KNOWN_ISSUES.md](../../testing/KNOWN_ISSUES.md)

---

## 5. Known Issues & Next Step

- `ENV-001` (`py -V:Astral/CPython3.12.13`), `DB-001` (expression-index reflection warnings; Migrations `0002` and `0003` online-only), `TEST-001` (`StarletteDeprecationWarning`), and `IMPL-002` (positive ledger replay null requested/forfeited fields after 7-day cache; zero-credit Stage 5 terminal session requirement) remain documented in [KNOWN_ISSUES.md](../../testing/KNOWN_ISSUES.md).
- **Next Authorized Step:** **Review and approve the open Milestone 2 Stage 4 PR targeting `main`. Do not merge or start Stage 5 until explicitly authorized.**
