# Tymora Current Engineering Handoff

**Handoff Date:** 2026-12-19  
**Current Development Phase:** Tymora `v0.1` — **Milestone 2 Stage 4 Merged (`b0b3912`); Stage 5 Owner Decisions `Q1`–`Q6` Approved & Review Corrections Applied in PR `#7` (Pending Final Clearance & Implementation Authorization)**  
**Latest Verified `main` Commit:** `b0b391235336fda78ff0d05a2827c1c33d757ccbbada7b934f9f45e4c85ba8a3` (Stage 4 PR `#6` merged)  
**Active Proposal Branch:** `docs/006-milestone2-stage5-architecture` (**PR `#7`**, documentation-only PR into `main`, open and unmerged)  
**Stage 5 Implementation Authorization:** **Not Authorized** — Revised Stage 5 architecture specification (`FEAT-003`) awaits final review clearance and explicit implementation authorization before any code or migration changes begin.

---

## 1. Project Overview

Tymora is a personal time-intelligence and productivity reward system built around **Work → Earn → Enjoy**. Users complete manual productive focus sessions to earn entertainment credits into a server-authoritative SQLite ledger wallet and spend them via manually controlled timed entertainment sessions, operated as an independent service inside **Lovshik Hub** (`127.0.0.1:8000`).

---

## 2. Approved Architecture & Milestone 2 Progress (`Option B: Focus-to-Earn`)

- **Approved Core ADRs:** `ADR-001` through `ADR-010` ([docs/adr/](../adr/README.md)).
- **Milestone 2 Staged Implementation Sequence:**
  1. **Stage 1 (Merged at `3843e94`):** Synchronous SQLite driver hardening, `FocusSession.review_audits` `delete-orphan` removal, `env.py` SQLite FK migration lifecycle, and online-only Migration `0002_wallet_tx_sign_invariant`.
  2. **Stage 2 (Merged at `e14a5dc`):** FastAPI `lifespan`, `app.state` DB dependencies (`dependencies.py`), atomic default `RewardPolicy` startup bootstrap (`BEGIN IMMEDIATE`), and reusable transaction-scoped 7-day `IdempotencyRecord` infrastructure.
  3. **Stage 3 (Merged at `788a98f` via PR `#4`):** Wallet repositories (`wallet_repository.py`), write-path overdue lot expiry materialization (`materialize_expired_lots`), atomic earning (`earn_credits` / `earn_credits_in_tx`), and strictly read-only `GET /api/v1/wallet` + `GET /api/v1/wallet/transactions`.
  4. **Stage 4 (Merged at `b0b3912` via PR `#6`):** Pure reward calculation engine (`reward_service.py`), `GET`/`PUT /api/v1/policy` (`policy.py`, `policy_service.py`), immediate non-terminal policy reassignment (`Q1`), permitted cap reduction (`Q2`), identical zero-write no-op (`Q3`), append-only monotonic `focus_session_policy_audits` (`Q4`), shared `POSTGRES_INT32_MAX`, and online-only Migration `0003_focus_policy_reassignment_audit`.
  5. **Stage 5 (Decisions `Q1`–`Q6` Approved & Review Corrections Applied in PR `#7` — Implementation Not Authorized):** Focus session lifecycle (`POST/GET /api/v1/sessions*`, `pause`, `resume`, `complete`, `cancel`, `review`), lifespan startup recovery (enforcing zero-open-segment invariant for `paused`/`needs_review`/terminal sessions), `> 14,400s` Commit-Before-409 `needs_review` across `pause`/`complete`/`cancel`, `ADR-010` mutual exclusion inside `BEGIN IMMEDIATE`, atomic `reward_service` + `wallet_service` + 7-day idempotency integration closing zero-credit replay gaps, bounded `POSTGRES_INT32_MAX` duration handling, and Migration `0004_focus_persisted_duration_bounds` specified in [MILESTONE_2_STAGE_5_ARCHITECTURE.md](../planning/MILESTONE_2_STAGE_5_ARCHITECTURE.md).
  6. **Stage 6 (Not yet authorized):** Final regression suite, security & migration checks, and complete Milestone 2 sign-off.

---

## 3. Merged Stage 4 Verification Baseline (Local Execution on `main` @ `b0b3912`)

- **Reward Engine (`tests/test_reward_engine.py`):** `40 passed, 0 failed` (`0.29s`).
- **Policy API & Service (`tests/test_policy.py`):** `34 passed, 0 failed` (`69` expected warnings, `3.30s`).
- **Database & Migration `0003` (`tests/test_database.py`):** `16 passed, 0 failed` (`36` expected warnings, `1.57s`).
- **Full Backend Suite (`pytest -v`):** `207 passed, 0 failed` (`195` expected warnings) in `8.93s` (`test_core`: 36, `test_database`: 16, `test_idempotency`: 16, `test_lifespan_and_dependencies`: 11, `test_policy`: 34, `test_reward_engine`: 40, `test_security`: 22, `test_wallet`: 32). No GitHub Actions CI configured; all checks ran locally.
- **Dependencies & Alembic:** `pip check` → `No broken requirements found.`; temporary-DB `alembic upgrade head` → `check` → `downgrade -1` → `upgrade head` → `check` → `No new upgrade operations detected.` (`exit 0`).

---

## 4. Approved Stage 5 Owner Decisions & Review Corrections ([MILESTONE_2_STAGE_5_ARCHITECTURE.md](../planning/MILESTONE_2_STAGE_5_ARCHITECTURE.md))

1. **`Q1` (`Option A` — OWNER APPROVED):** Allow completing a `paused` session directly via `POST /sessions/{id}/complete`.
2. **`Q2` (`Option A` — OWNER APPROVED):** Disallow raw `cancel` from `needs_review`; recovery/discard must use audited `POST /sessions/{id}/review` (`discard_session` + mandatory `review_note`).
3. **`Q3` (`Option B` — OWNER APPROVED):** Enforce the 4-hour (`> 14,400`s) open-segment guard uniformly across `complete`, `pause`, and `cancel` (preserving `ADR-008`).
4. **`Q4` (`Option A` — OWNER APPROVED):** Idle `GET /sessions/current` returns `200 OK` with `{"session": null, "as_of": "...Z"}`.
5. **`Q5` (`Option A` — OWNER APPROVED):** `session_mode` defaults to `"manual_online"` and accepts `"manual_online" | "manual_offline"` (mode label only, not offline sync).
6. **`Q6` (`Option A` — OWNER APPROVED):** Honor optional `Idempotency-Key` on `POST /sessions` using the 7-day `idempotency_records` cache (no permanent start-key guarantee after expiry).
7. **Review Corrections Incorporated:** Reconciled bounded persisted baseline (`POSTGRES_INT32_MAX`) vs exact measured elapsed time and segment-sum divergence rules; standardized exact `2,000`-character `notes` limit; specified deterministic startup integrity failure (`FocusRecoveryIntegrityError`) when `paused`/`needs_review`/terminal sessions have an open segment or `active` lacks one; specified atomic rollback + `422 VALIDATION_ERROR` when valid segment accumulation exceeds `POSTGRES_INT32_MAX`.

---

## 5. Relevant File Paths

- Stage 5 Architecture Proposal: [MILESTONE_2_STAGE_5_ARCHITECTURE.md](../planning/MILESTONE_2_STAGE_5_ARCHITECTURE.md)
- Existing Stage 4 / Core Code: [constants.py](../../backend/app/core/constants.py) · [focus.py](../../backend/app/models/focus.py) · [entertainment.py](../../backend/app/models/entertainment.py) · [reward_service.py](../../backend/app/services/reward_service.py) · [wallet_service.py](../../backend/app/services/wallet_service.py) · [idempotency_service.py](../../backend/app/services/idempotency_service.py) · [policy_service.py](../../backend/app/services/policy_service.py) · [main.py](../../backend/app/main.py) · [session.py](../../backend/app/database/session.py)
- Accepted ADRs & Specs: [ADR-004](../adr/ADR-004-focus-session-segments-and-recovery-review.md) · [ADR-008](../adr/ADR-008-interrupted-focus-recovery-and-audit.md) · [ADR-010](../adr/ADR-010-focus-entertainment-mutual-exclusion.md) · [API_SPEC.md](../api/API_SPEC.md) · [DATABASE.md](../database/DATABASE.md) · [REQUIREMENTS.md](../planning/REQUIREMENTS.md) · [FEATURE_BACKLOG.md](../planning/FEATURE_BACKLOG.md) · [IMPLEMENTATION_STATUS.md](../implementation/IMPLEMENTATION_STATUS.md) · [TEST_RESULTS.md](../testing/TEST_RESULTS.md) · [KNOWN_ISSUES.md](../testing/KNOWN_ISSUES.md)

---

## 6. Known Issues & Next Step

- `ENV-001`, `DB-001`, `TEST-001`, `IMPL-001`, `IMPL-002`, and `GIT-001` are documented in [KNOWN_ISSUES.md](../testing/KNOWN_ISSUES.md).
- **Next Authorized Step:** **Await final architecture review clearance of PR `#7` and explicit Stage 5 implementation authorization.**
