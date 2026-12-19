# Tymora Test Plan (v0.1)

> **Status:** Planned — Automated tests will be written alongside each v0.1 implementation milestone and results recorded in [TEST_RESULTS.md](TEST_RESULTS.md).

---

## 1. Unit Testing Expectations (`backend/tests/unit/`)

- **Reward Engine (`FEAT-004`, Milestone 2 Stage 4 — Implemented & Tested in `backend/tests/test_reward_engine.py`):**
  - `< min_earning_interval_seconds` (default `60s`, e.g., `0s`, `1s`, `59s`) → `raw_reward_seconds = 0`, `threshold_met = False`.
  - `>= min_earning_interval_seconds` (`60s` → `120s`, `90s` → `180s`, `1800s` → `3600s`, `14400s` → `28800s`, `86400s` → `172800s`) and integer floor truncation for non-divisible ratios (`1:3`, `1:2`, `3:2`, `5:4`) plus arbitrary large Python integers (`> 2,147,483,647`) for `total_active_seconds`.
  - Strict non-boolean integer validation rejecting `bool`, `float`, `str`, `None`, negative `total_active_seconds`, and rule fields outside `1..2,147,483,647`.
  - Frozen dataclass immutability and AST/import proof of zero SQLAlchemy/database dependency or mutation (wallet cap clamping `10,800s` remains tested cleanly in `test_wallet.py`).
- **Segment & Overdraft Math (`FEAT-003`, `FEAT-006`):**
  - Focus/entertainment segment integer-second duration calculation (`paused` intervals excluded).
  - Overdraft settlement math (`deducted = min(active, available)`, `overdraft_seconds = max(0, active - deducted)`).

---

## 2. Integration Testing Expectations (`backend/tests/integration/`)

Executed against real SQLite (`WAL` mode, `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout`, Alembic migrations applied):

- **Database & Migrations (`FEAT-001`, Milestone 2 Stages 1 & 4):**
  - `alembic upgrade head`, `alembic check`, and reversible `downgrade`/`upgrade` checks.
  - Synchronous SQLite URL validation (`sqlite`, `sqlite+pysqlite` accepted; `sqlite+aiosqlite` and non-SQLite backends rejected).
  - Runtime pragma verification (`WAL`, `PRAGMA foreign_keys = 1`, `PRAGMA busy_timeout`) and `BEGIN IMMEDIATE` serialization.
  - Migration `0002_wallet_tx_sign_invariant` populated upgrade/downgrade verification across `reward_policies`, `focus_sessions`, `entertainment_sessions`, `wallet_transactions` (`earn`/`spend`/`expire`), `credit_lots`, and `wallet_allocations`: preserving rows, `PRAGMA foreign_key_check` == `0`, all partial unique/standard indexes, FKs, `ck_wallet_transactions_nonzero`, and `ck_wallet_transactions_sign`.
  - Migration `0003_focus_policy_reassignment_audit` populated upgrade, downgrade (`0003` -> `0002`), and re-upgrade verification preserving `reward_policies` rows and `uq_reward_policies_single_active` (`WHERE is_active = 1`), creating `focus_session_policy_audits` (`uq_focus_policy_audit_session_seq`, `sequence_number >= 1`, `previous_policy_id != new_policy_id`, `length(trim(reason)) >= 1`, FK parent-delete protection), validating/rejecting invalid historical `reward_policies` bounds (`> 2147483647`) cleanly without partial mutation, and rejecting offline `--sql` mode explicitly.
  - Invalid historical `wallet_transactions` failure test ensuring clear error message, full rollback without modifying/deleting historical rows, and `PRAGMA foreign_keys` restoration (plus failure safeguard invalidating/disposing engine if FK restoration fails).
  - Offline SQL generation (`alembic upgrade head --sql`) test verifying Migrations `0002` and `0003` explicitly refuse offline generation with an actionable `RuntimeError` explaining historical-data validation rather than skipping preflight or raising an opaque error.
- **Application Lifespan, Policy Bootstrap & Database Dependencies (Milestone 2 Stage 2):**
  - Verify `create_app()` creates zero engines at import/factory time, creates one engine during lifespan, exposes `db_engine`/`db_session_factory`/`default_policy_id` on `app.state`, preserves `/api/v1/health`, isolates separate app instances, and disposes engines on shutdown or startup failure (unmigrated DB / invalid policy state).
  - Verify `initialize_default_policy` inside `BEGIN IMMEDIATE` across empty table, custom active preservation, inactive-only failure, multiple-active failure, concurrent threads, and rollback.
  - Verify `get_db_engine`, `get_session_factory`, `get_db_session` reuse app resources, close sessions cleanly without implicit commits, and raise `DatabaseStateError` when `app.state` is missing.
- **Idempotency Infrastructure (Milestone 2 Stage 2):**
  - Verify UUIDv4 key validation/normalization (`<= 64` chars, rejecting padded/malformed/non-v4), deterministic SHA-256 request hashing across equivalent payloads vs changed payload/target/operation, `409 IDEMPOTENCY_KEY_CONFLICT` on mismatch, 7-day `expires_at <= now_utc` write-only pruning boundary, and caller transaction rollback removing both business writes and cached `IdempotencyRecord`.
  - Application-level append-only audit guard: verify `FocusSession.review_audits` and `FocusSession.policy_audits` exclude `delete-orphan`/`delete` cascades (`save-update, merge`) and SQLite FK blocks parent `FocusSession` or `RewardPolicy` deletion.
- **Policy Configuration, Versioning & Immediate Reassignment (`FEAT-004`, Milestone 2 Stage 4 — Implemented & Tested in `backend/tests/test_policy.py`):**
  - Strictly read-only `GET /api/v1/policy` (DB snapshot before/after identical, `500 INTERNAL_ERROR` + logged error when 0 or >1 active policies exist).
  - Full-replacement `PUT /api/v1/policy` rejecting missing/extra fields, booleans, floats, strings, lower-bound violations (`< 1` / `< 60`), and `> 2,147,483,647` values prior to opening `immediate_transaction` (`422 VALIDATION_ERROR`).
  - `Q3` identical policy submission returning `200 OK` with zero DB writes (`reward_policies` count, `focus_sessions`, `focus_session_policy_audits` untouched).
  - `Q1`/`Q2`/`Q4` policy replacement atomically deactivating prior policy, creating new active policy, immediately reassigning `active`/`paused`/`needs_review` focus sessions with independent contiguous per-session `sequence_number` (`1, 2, 3...`, retrieved via `sequence_number ASC` even with identical timestamps), preserving `completed`/`cancelled` sessions and all wallet transactions/lots/balances/expiries, permitting cap reduction below live balance, rolling back atomically on mid-transaction failures, serializing concurrent `threading.Barrier(4)` policy updates and concurrent `earn_credits()` calls, and enforcing localhost security & CSRF checks.
- **Focus Sessions & Recovery (`FEAT-003`):**
  - `start` creates segment #1; `pause` closes segment; `resume` opens segment #2; `complete` grants reward.
  - Single non-terminal session (`active`, `paused`, `needs_review`) returns `HTTP 409` on second `start`.
  - Server restart recovery sweep moves `active` sessions with open segments to `needs_review` while keeping `paused` sessions `paused`.
  - Active segment open `> 4 hours` (`14,400`s) transitions to `needs_review` and blocks `complete` (`HTTP 409`).
  - `POST /sessions/{id}/review` enforces mandatory `review_note`, supports `adjust_and_complete` & `discard_session`, and inserts immutable `focus_session_review_audits` records.
- **Wallet Ledger & Expiry (`FEAT-005`, Milestone 2 Stage 3 + Milestone 3):**
  - **Stage 3 Implemented & Tested (`backend/tests/test_wallet.py`):**
    - Earning issuance (`earn_credits`, `earn_credits_in_tx`) validating `focus_session_id` and `policy_id` as UUIDv4 prior to DB access (`422 VALIDATION_ERROR`), creating positive `earn` transaction and active `credit_lot`, verifying policy provenance (`focus_session.policy_id == policy_id`), partial & full cap clamping, zero-credit omission (no zero-value rows), negative & boolean reward rejection (`422 VALIDATION_ERROR`), missing valid-UUIDv4 session/policy `404`, and atomic rollback.
    - Permanent positive-earning idempotency surviving 7-day `idempotency_records` cache pruning: same session + same key replay (preserving `credited_seconds` from ledger with `requested_reward_seconds=None` and `forfeited_seconds=None` even if retried with a different requested amount), same key + different session (`409 IDEMPOTENCY_KEY_CONFLICT`), same session + different key (`409 INVALID_STATE_TRANSITION`), `threading.Barrier(4)` concurrent duplicate & cross-session attempts, selective duplicate-constraint `IntegrityError` translation, and unrelated `IntegrityError` propagation.
    - Expiry materialization (`materialize_expired_lots`): exact/`-1s`/`+1s` boundary checks, partially consumed lots, zero-remaining active lots marked expired without zero-value entries, distinct `expire` tx (`lot.expires_at`) vs `WalletAllocation` (`now_utc`) timestamps, repeated materialization idempotence, `threading.Barrier(4)` concurrent materialization, atomic rollback, expiry freeing cap headroom, and full pre/post-materialization ledger reconciliation.
    - Strictly read-only `GET /api/v1/wallet` and `GET /api/v1/wallet/transactions`: excluding overdue unmaterialized lots, omitting `status` from `CreditLotResponse`, deterministic sorting (`expires_at ASC, created_at ASC, id ASC` / `created_at DESC, id DESC`), filtering, pagination, exact total count, zero `idempotency_key` exposure, zero DB writes or idempotency pruning, `500 INTERNAL_ERROR` on missing active policy, and security middleware protection.
  - **Milestone 3 Pending:** Multi-lot FIFO deduction (`spend`) and entertainment settlement reconciliation.
- **Timed Entertainment Sessions (`FEAT-006`):**
  - Single non-terminal entertainment session (`active` or `paused`) enforced (`HTTP 409`).
  - `start` with `0` available unexpired credits returns `HTTP 409`.
  - `pause` / `resume` exclude paused intervals; no `cancel` endpoint exists.
  - `stop` settles consumed credits; when duration exceeds available balance, deducts available unexpired balance, closes `completed`, records `overdraft_seconds`, and keeps wallet balance `>= 0`.
- **Focus & Entertainment Mutual Exclusion (`ADR-010`):**
  - Running focus session blocks entertainment `start` and `resume` (`HTTP 409`); running entertainment session blocks focus `start` and `resume` (`HTTP 409`).
  - Paused session of one type coexists with running session of the other type, and cannot resume until the conflicting active session is paused/stopped/completed.

---

## 3. Security Testing Expectations (`backend/tests/test_security.py`)

- Verify every safe method (`GET`, `HEAD`, `OPTIONS`) succeeds with valid `Host`.
- Reject spoofed `Host` headers (`403`) across safe and mutating methods to prevent DNS rebinding.
- Deny-by-default method handling: verify `POST`, `PUT`, `PATCH`, `DELETE`, and unknown/custom HTTP methods all undergo Origin, `Sec-Fetch-Site`, and `X-Tymora-Request` checks (`403` on missing `Origin`, invalid `Origin`, `cross-site`/`none` `Sec-Fetch-Site`, or missing `X-Tymora-Request`), and reject unsupported methods with `405 Method Not Allowed` once security checks pass.
- Verify strict CORS allowlist headers on allowed vs disallowed preflight (`OPTIONS`) and `GET` requests, and verify browser vs trusted local service separation (`TYMORA_ALLOW_TRUSTED_LOCAL_SERVICES`).

---

## 4. End-to-End Testing Expectations

- Full local workflow (`backend` on `127.0.0.1:8000` + `dashboard` via Vite `/api` proxy):
  - Start/pause/resume/complete focus session → verify wallet balance & lot expiry → start/pause/resume/stop entertainment session → verify FIFO deduction & ledger history → update policy → test `needs_review` recovery flow.
- Frontend checks: `tsc --noEmit` and `npm run build` succeed cleanly.
