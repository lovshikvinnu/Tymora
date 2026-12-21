# Tymora Current Engineering Handoff

**Handoff Date:** 2026-12-21  
**Current Development Phase:** Tymora — **Milestone 3 Stage 3.1 Complete & Merged (`PR #12`); Stage 3.2 (Debt Accounting & Reward Settlement) In Architecture Planning Gate (No Stage 3.2+ Code Implemented)**  
**Latest Merged `main` Commit:** `ebeda64d523b1c5700c0d8f4cf1680477d2cb8a5aebb6cacb9320f926e5c24b8` (`PR #12` Stage 3.1 merged)  
**Active Development Branch:** `docs/010-milestone3-stage2-architecture-and-closeout` — documentation-only PR closing out Stage 3.1 and proposing the Stage 3.2 architecture/implementation plan (`unmerged / awaiting review`).  
**Authorization Boundary:** Milestone 2 Stages 1–6, Milestone 3 Stage 0 (`PR #11`), and Milestone 3 Stage 3.1 (`PR #12`) are merged into `main`. **Stage 3.2** (debt accounting, explicit extensions, focus reward settlement, and debt read APIs) is at the **architecture review and owner authorization gate**; **no Stage 3.2 or later application code, migration, or test has been implemented yet**. No GitHub Actions CI is configured; all reported tests ran locally.

---

## 1. Project Overview

Tymora is a personal time-intelligence and productivity reward system built around **Work → Earn → Enjoy**. Users complete manual productive focus sessions to earn entertainment credits into a server-authoritative SQLite ledger wallet. Stage 3.1 completes reservation-aware FIFO wallet spending, credit-lot reservation accounting, `S + A + O_unreserved` cap headroom enforcement, and `GET /api/v1/wallet` reservation visibility; Stages 3.2–3.5 will add extension/debt accounting, entertainment lease routes, the Windows enforcement agent, and the dashboard. The backend remains an independent service inside **Lovshik Hub** (`127.0.0.1:8000`).

---

## 2. Approved Architecture & Implemented Progress (`Option B: Focus-to-Earn`)

- **Approved Core ADRs:** `ADR-001` through `ADR-013`, with ADR-005 and ADR-007 superseded by ADR-011/012 ([docs/adr/](../adr/README.md)).
- **Milestone 2 Staged Implementation Sequence (All Merged):**
  1. **Stage 1 (Merged at `3843e94`):** Synchronous SQLite driver hardening, `FocusSession.review_audits` `delete-orphan` removal, `env.py` SQLite FK migration lifecycle, and online-only Migration `0002_wallet_tx_sign_invariant`.
  2. **Stage 2 (Merged at `e14a5dc`):** FastAPI `lifespan`, `app.state` DB dependencies (`dependencies.py`), atomic default `RewardPolicy` startup bootstrap (`BEGIN IMMEDIATE`), and reusable transaction-scoped 7-day `IdempotencyRecord` infrastructure.
  3. **Stage 3 (Merged at `788a98f` via PR `#4`):** Wallet repositories (`wallet_repository.py`), write-path overdue lot expiry materialization (`materialize_expired_lots`), atomic earning (`earn_credits` / `earn_credits_in_tx`), and strictly read-only `GET /api/v1/wallet` + `GET /api/v1/wallet/transactions`.
  4. **Stage 4 (Merged at `b0b3912` via PR `#6`):** Pure reward engine (`reward_service.py`), `GET`/`PUT /api/v1/policy`, immediate non-terminal policy reassignment, monotonic `focus_session_policy_audits`, `POSTGRES_INT32_MAX`, and Migration `0003`.
  5. **Stage 5 (Merged at `2868078` via PR `#8`):** Focus lifecycle endpoints, `Q1`–`Q6`, 4-hour Commit-Before-409 recovery guard, lifespan startup recovery, `ADR-010` exclusion, JSON-safe `error_envelope()`, and Migration `0004`.
  6. **Stage 6 (Merged at `dd6355f` via PR `#9`):** Cross-stage integration suite (`test_milestone2_integration.py`), full temporary-DB Alembic verification, full regression (`245` tests), and documentation synchronization.
- **Milestone 3 Staged Implementation Sequence:**
  1. **Stage 0 (Merged at `0da86a5` via PR `#11`):** Accepted `ADR-011`–`ADR-013` and Stage 0 architecture specification ([MILESTONE_3_STAGE_0_ARCHITECTURE_REVIEW.md](../planning/MILESTONE_3_STAGE_0_ARCHITECTURE_REVIEW.md)).
  2. **Stage 3.1 (Merged at `ebeda64` via PR `#12`):**
     - `backend/app/models/entertainment.py`, `backend/app/models/wallet.py`, `backend/app/models/__init__.py`, & `backend/migrations/versions/0005_wallet_fifo_and_lease_reservations.py`: Added `EntertainmentSessionLease` (`entertainment_session_leases`), `CreditLotReservation` (`credit_lot_reservations` preserving `consumed_seconds`, `released_seconds`, `status`, and `resolved_at` with `CHECK` invariants), `EntertainmentLeaseReport` (`entertainment_lease_reports` providing durable `settled_zero` & `settled_spend` idempotency), nullable `wallet_transactions.entertainment_lease_id` + partial unique `uq_wallet_tx_entertainment_lease` (replacing `uq_wallet_tx_entertainment_session`), and online-only Migration `0005` with non-destructive `downgrade()` safety guards plus strict preflight/post-rebuild verification of SQLite index table, `unique=True`, exact column list & order, and normalized `WHERE` predicates for both upgrade and downgrade. Deferred `enforcement_devices` (`device_id`) and `extension_authorizations` (`extension_authorization_id`) to Stages 3.2–3.3.
     - `backend/app/schemas/wallet.py`, `backend/app/repositories/wallet_repository.py`, & `backend/app/services/wallet_service.py`: Added internal lease-backed FIFO reservation (`reserve_credits_for_lease[_in_tx]`, deriving trusted server `issued_at` / `expires_at` via `_resolve_trusted_lease_issuance_time()` using `utc_now` without caller-supplied timestamps, rejecting lot-expiry boundary crossings without clamping), accepted lease settlement (`settle_lease_reservation[_in_tx]`, private `_allocate_and_consume_reserved_lots`, durable `0s` `EntertainmentLeaseReport` settlement, post-settlement overdue expiry materialization), fail-closed missing-report state (`mark_lease_unsettled_missing[_in_tx]` with no cancellation shortcut), `reconcile_wallet_state` (`S + A + O_unreserved == ledger == total_lot_remaining`), owner-approved `S + A + O_unreserved` cap headroom in `earn_credits_in_tx`, and strictly read-only `GET /api/v1/wallet` exposing `reserved_balance_seconds` + per-lot `reserved_seconds` and `spendable_seconds`.

---

## 3. Latest Stage 3.1 Verification Summary (Local Execution Only)

- **Focused Stage 3.1 & Migration Suites (`tests/test_wallet_fifo_reservations.py`, `tests/test_wallet.py`, `tests/test_database.py`):** `68 passed, 0 failed` (`141` expected non-blocking warnings) in `34.69s`.
- **Full Backend Suite (`pytest -v`):** `262 passed, 0 failed` (`305` expected non-blocking warnings) in `68.00s` (`test_core`: 36, `test_database`: 24, `test_focus_sessions`: 29, `test_idempotency`: 16, `test_lifespan_and_dependencies`: 11, `test_milestone2_integration`: 6, `test_policy`: 34, `test_reward_engine`: 40, `test_security`: 22, `test_wallet`: 32, `test_wallet_fifo_reservations`: 12). **No GitHub Actions CI is configured**; all checks ran locally on `m3/stage-3-1-wallet-fifo-reservations` prior to merging `PR #12` into `main` at `ebeda64` (only `.md` docs and `graphify-out/` were updated after Run #18 code freeze).
- **Dependencies & Alembic:** `pip check` → `No broken requirements found.` (`exit 0`); clean temporary-DB `alembic upgrade head` → `check` → `downgrade -1` → `upgrade head` → `check` → `downgrade base` → `upgrade head` → `check` → `No new upgrade operations detected.` (`exit 0`), with SQLite `journal_mode=wal`, `foreign_keys=1`, and `fk_check=[]`.

---

## 4. Relevant File Paths

- Stage 3.2 Architecture & Implementation Plan (Revised per PR `#13` Review `6442497009`, Awaiting Authorization): [MILESTONE_3_STAGE_2_ARCHITECTURE.md](../planning/MILESTONE_3_STAGE_2_ARCHITECTURE.md)
- Stage 3.1 Core Code (`PR #12`, merged at `ebeda64`): [entertainment.py](../../backend/app/models/entertainment.py) · [wallet.py](../../backend/app/models/wallet.py) · [0005_wallet_fifo_and_lease_reservations.py](../../backend/migrations/versions/0005_wallet_fifo_and_lease_reservations.py) · [wallet.py (schema)](../../backend/app/schemas/wallet.py) · [wallet_repository.py](../../backend/app/repositories/wallet_repository.py) · [wallet_service.py](../../backend/app/services/wallet_service.py)
- Stage 3.1 Tests: [test_wallet_fifo_reservations.py](../../backend/tests/test_wallet_fifo_reservations.py) · [test_wallet.py](../../backend/tests/test_wallet.py) · [test_database.py](../../backend/tests/test_database.py)
- Docs: [API_SPEC.md](../api/API_SPEC.md) · [DATABASE.md](../database/DATABASE.md) · [FEATURE_BACKLOG.md](../planning/FEATURE_BACKLOG.md) · [FEATURE_LOG.md](../implementation/FEATURE_LOG.md) · [IMPLEMENTATION_STATUS.md](../implementation/IMPLEMENTATION_STATUS.md) · [CHANGELOG.md](../implementation/CHANGELOG.md) · [TEST_PLAN.md](../testing/TEST_PLAN.md) · [TEST_RESULTS.md](../testing/TEST_RESULTS.md) · [KNOWN_ISSUES.md](../testing/KNOWN_ISSUES.md)

---

## 5. Next Step — Independent Review of Stage 3.1 Closeout & Stage 3.2 Architecture Plan

**Next Step:** Independently review the updated documentation-only PR (`#13`, branch `docs/010-milestone3-stage2-architecture-and-closeout`) closing out Stage 3.1 (`PR #12` @ `ebeda64`) and presenting the finalized **Stage 3.2 — Debt Accounting & Reward Settlement** architecture plan ([MILESTONE_3_STAGE_2_ARCHITECTURE.md](../planning/MILESTONE_3_STAGE_2_ARCHITECTURE.md)), incorporating both review `6442497009` and the final invariant/retry clarifications (mutually consistent `active`/`consumed`/`released`/`revoked` constraints with `revocation_reason`, fail-closed cumulative-usage reconciliation, durable `FocusRewardSettlement` retry protection for `/complete` & `/review` including `0/0/0/0/0` settlements, strictly service-internal extension lease primitives, `Q1`–`Q5` owner-reviewed design recommendations, `POSTGRES_INT32_MAX` overflow rollback, and full `Migration 0006` downgrade safety guards). Do not merge PR `#13` or implement Stage 3.2 code/migrations/tests until reviewed and explicitly authorized by the owner. **Stages 3.2 onwards** remain unimplemented and gated stage-by-stage.

---

## 6. Milestone 3 Architecture Handoff

- **Accepted Stage 0 record:** [MILESTONE_3_STAGE_0_ARCHITECTURE_REVIEW.md](../planning/MILESTONE_3_STAGE_0_ARCHITECTURE_REVIEW.md)
- **Accepted decisions:** [ADR-011](../adr/ADR-011-server-authoritative-entertainment-entitlements.md) · [ADR-012](../adr/ADR-012-explicit-extension-debt-accounting.md) · [ADR-013](../adr/ADR-013-windows-enforcement-agent.md)
- **Core rules (Stages 3.2–3.5 scope):** Extension requires explicit quote + confirmation (`<= 900s` per extension, `<= 3,600s` outstanding debt + exposure); unused extension time creates no debt; focus rewards repay oldest debt first before wallet credit/cap handling; Windows desktop apps only, least privilege, per-device credentials, outage blocks at lease expiry, best-effort user-space enforcement.
