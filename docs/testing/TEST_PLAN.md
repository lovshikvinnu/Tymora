# Tymora Test Plan (v0.1)

> **Status:** Active (`v0.1` Milestone 2, Milestone 3 Stage 3.1, and Milestone 3 Stage 3.2 Verified; Stages 3.3–3.5 Pending) — Milestone 2, Stage 3.1, and Stage 3.2 test evidence is recorded in [TEST_RESULTS.md](TEST_RESULTS.md). Remaining Milestone 3 (`Stage 3.3` controlled entertainment lifecycle/agent leases, `FEAT-103`) and `FEAT-007` suites remain specified below for later authorized stages.

---

## 1. Unit Testing Expectations (`backend/tests/unit/`)

- **Reward Engine (`FEAT-004`, Milestone 2 Stage 4 — Implemented & Tested in `backend/tests/test_reward_engine.py`):**
  - `< min_earning_interval_seconds` (default `60s`, e.g., `0s`, `1s`, `59s`) → `raw_reward_seconds = 0`, `threshold_met = False`.
  - `>= min_earning_interval_seconds` (`60s` → `120s`, `90s` → `180s`, `1800s` → `3600s`, `14400s` → `28800s`, `86400s` → `172800s`) and integer floor truncation for non-divisible ratios (`1:3`, `1:2`, `3:2`, `5:4`) plus arbitrary large Python integers (`> 2,147,483,647`) for `total_active_seconds`.
  - Strict non-boolean integer validation rejecting `bool`, `float`, `str`, `None`, negative `total_active_seconds`, and rule fields outside `1..2,147,483,647`.
  - Frozen dataclass immutability and AST/import proof of zero SQLAlchemy/database dependency or mutation (wallet cap clamping `10,800s` remains tested cleanly in `test_wallet.py`).
- **Segment & Live Entitlement Math (`FEAT-003`, `FEAT-005`, `FEAT-006`):**
  - Focus/entertainment segment integer-second duration calculation (`paused` intervals excluded).
  - FIFO allocation across multiple credit lots with exact expiry boundaries.
  - Reservation arithmetic (`spendable = remaining - active_reserved`), no reservation overdraw, and reserved/unused release reconciliation.
  - Lease authorization never exceeds 30 seconds or crosses the next applicable credit-lot expiry boundary.
  - Agent usage reports are bounded by lease allowance/window and are idempotent; duplicate, stale, out-of-order, and missing reports cannot double-spend or create debt.

---

## 2. Integration Testing Expectations (`backend/tests/integration/`)

Executed against real SQLite (`WAL` mode, `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout`, Alembic migrations applied):

- **Database & Migrations (`FEAT-001`, Milestone 2 Stages 1 & 4):**
  - `alembic upgrade head`, `alembic check`, and reversible `downgrade`/`upgrade` checks.
  - Synchronous SQLite URL validation (`sqlite`, `sqlite+pysqlite` accepted; `sqlite+aiosqlite` and non-SQLite backends rejected).
  - Runtime pragma verification (`WAL`, `PRAGMA foreign_keys = 1`, `PRAGMA busy_timeout`) and `BEGIN IMMEDIATE` serialization.
  - Migration `0002_wallet_tx_sign_invariant` populated upgrade/downgrade verification across `reward_policies`, `focus_sessions`, `entertainment_sessions`, `wallet_transactions` (`earn`/`spend`/`expire`), `credit_lots`, and `wallet_allocations`: preserving rows, `PRAGMA foreign_key_check` == `0`, all partial unique/standard indexes, FKs, `ck_wallet_transactions_nonzero`, and `ck_wallet_transactions_sign`.
  - Migration `0003_focus_policy_reassignment_audit` populated upgrade, downgrade (`0003` -> `0002`), and re-upgrade verification preserving `reward_policies` rows and `uq_reward_policies_single_active` (`WHERE is_active = 1`), creating `focus_session_policy_audits` (`uq_focus_policy_audit_session_seq`, `sequence_number >= 1`, `previous_policy_id != new_policy_id`, `length(trim(reason)) >= 1`, FK parent-delete protection), validating/rejecting invalid historical `reward_policies` bounds (`> 2147483647`) cleanly without partial mutation, and rejecting offline `--sql` mode explicitly.
  - Migration `0004_focus_persisted_duration_bounds` populated upgrade, downgrade (`0004` -> `0003`), and re-upgrade verification preserving rows, `NULL` on open `FocusSessionSegment.duration_seconds`, and exact partial unique indexes `uq_focus_sessions_single_open` (`WHERE status IN ('active', 'paused', 'needs_review')`) and `uq_focus_segment_single_open` (`WHERE ended_at IS NULL`); rejecting `> 2147483647` values across all 4 focus duration columns; failing cleanly on invalid historical data without mutation; and rejecting offline `--sql` mode explicitly.
  - Invalid historical `wallet_transactions` failure test ensuring clear error message, full rollback without modifying/deleting historical rows, and `PRAGMA foreign_keys` restoration (plus failure safeguard invalidating/disposing engine if FK restoration fails).
  - Offline SQL generation (`alembic upgrade head --sql`) test verifying Migrations `0002`, `0003`, `0004`, and `0005` explicitly refuse offline generation with an actionable `RuntimeError` explaining historical-data/index validation rather than skipping preflight or raising an opaque error.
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
- **Focus Sessions & Recovery (`FEAT-003`, Milestone 2 Stage 5 — Implemented & Tested in `backend/tests/test_focus_sessions.py`):**
  - Full state machine (`start`, `pause`, `resume`, `complete` from `active` & `paused`, `cancel`, `review/adjust_and_complete`, `review/discard_session`), segment accumulation excluding paused intervals, single non-terminal session enforcement (`409 ACTIVE_SESSION_EXISTS`), `2,000`-char `notes` limit, `session_mode` defaulting, and all invalid transition rejections.
  - Lifespan startup recovery moving open-segment `active` sessions to `needs_review` (`server_restart_open_segment`), preserving `paused` and existing clean `needs_review` sessions, and failing cleanly with `FocusRecoveryIntegrityError` when `paused`/`needs_review`/`completed` has an open segment or `active` lacks one.
  - Four-hour (`14,400`s vs `14,401`s) guard committing bounded `needs_review` + closed segment BEFORE raising `409 SESSION_NEEDS_REVIEW` across `pause`, `complete`, AND `cancel`; extreme-jump `POSTGRES_INT32_MAX` baseline clamping vs valid-segment cumulative overflow rollback (`422 VALIDATION_ERROR`).
  - Audited recovery review (`review_note` mandatory, `approved_active_seconds <= raw_elapsed_seconds`, `discard_session` forbidding `approved_active_seconds`, FK deletion block), mid-session `PUT /policy` integration, `ADR-010` mutual exclusion vs `EntertainmentSession` (`409 CONFLICTING_ACTIVE_SESSION`), `threading.Barrier(4)` start/complete concurrency, 7-day start idempotency & post-expiry behavior, permanent zero-credit completion protection after 7d cache pruning, strictly read-only GETs (`/current` registered before `/{session_id}`), pre-tx UUIDv4 validation, and localhost security.
- **Wallet Ledger & Expiry (`FEAT-005`, Milestone 2 Stage 3 + Milestone 3):**
  - **Stage 3 Implemented & Tested (`backend/tests/test_wallet.py`):**
    - Earning issuance (`earn_credits`, `earn_credits_in_tx`) validating `focus_session_id` and `policy_id` as UUIDv4 prior to DB access (`422 VALIDATION_ERROR`), creating positive `earn` transaction and active `credit_lot`, verifying policy provenance (`focus_session.policy_id == policy_id`), partial & full cap clamping, zero-credit omission (no zero-value rows), negative & boolean reward rejection (`422 VALIDATION_ERROR`), missing valid-UUIDv4 session/policy `404`, and atomic rollback.
    - Permanent positive-earning idempotency surviving 7-day `idempotency_records` cache pruning: same session + same key replay (preserving `credited_seconds` from ledger with `requested_reward_seconds=None` and `forfeited_seconds=None` even if retried with a different requested amount), same key + different session (`409 IDEMPOTENCY_KEY_CONFLICT`), same session + different key (`409 INVALID_STATE_TRANSITION`), `threading.Barrier(4)` concurrent duplicate & cross-session attempts, selective duplicate-constraint `IntegrityError` translation, and unrelated `IntegrityError` propagation.
    - Expiry materialization (`materialize_expired_lots`): exact/`-1s`/`+1s` boundary checks, partially consumed lots, zero-remaining active lots marked expired without zero-value entries, distinct `expire` tx (`lot.expires_at`) vs `WalletAllocation` (`now_utc`) timestamps, repeated materialization idempotence, `threading.Barrier(4)` concurrent materialization, atomic rollback, expiry freeing cap headroom, and full pre/post-materialization ledger reconciliation.
    - Strictly read-only `GET /api/v1/wallet` and `GET /api/v1/wallet/transactions`: excluding overdue unmaterialized lots, omitting `status` from `CreditLotResponse`, deterministic sorting (`expires_at ASC, created_at ASC, id ASC` / `created_at DESC, id DESC`), filtering, pagination, exact total count, zero `idempotency_key` exposure, zero DB writes or idempotency pruning, `500 INTERNAL_ERROR` on missing active policy, and security middleware protection.
  - **Stage 3.1 Implemented & Tested (`backend/tests/test_wallet_fifo_reservations.py` + `test_wallet.py` + `test_database.py`):**
    - Multi-lot FIFO allocation (`expires_at ASC, created_at ASC, id ASC`), deterministic `created_at` and UUID tie-breaking, partial consumption (`partially_consumed`), exact depletion (`depleted`/`consumed`), exact `expires_at == now_utc` exclusion, trusted server issuance clock rejection of backdated timestamps (`TypeError`) with single-timestamp consistency, and strict rejection (never clamping) when requested lease duration crosses earliest reserved lot expiry.
    - `threading.Barrier(4)` concurrent reservation exclusivity and concurrent lease settlement serialization, reservation & durable `0s`-report idempotency/conflict tests surviving `idempotency_records` deletion, multiple spend transactions per `entertainment_session_id`, and atomic rollback.
    - Overdue `100s` lot / `30s` active reservation cases (`0s`, `20s`, `30s`, `unsettled_missing` blocking new leases until late valid report), `S + A + O_unreserved` wallet cap headroom blocking artificial headroom until settlement + expiry materialization, read-only `GET /api/v1/wallet` (`reserved_balance_seconds` + per-lot `reserved_seconds`/`spendable_seconds`), and Migration `0005` populated upgrade, `downgrade()` safety refusals, mismatched partial-index rejection (columns, uniqueness, order, `WHERE` predicate), historical preflight failure, and offline rejection.
- **Controlled Entertainment Session HTTP Lifecycle (`FEAT-006`, Milestone 3 Stage 3.3 — Contract Frozen in PR A; PR B–H Not Yet Implemented):**
  - Single non-terminal entertainment session (`active` or `paused`) enforced (`HTTP 409`); ADR-010 active-session exclusion remains atomic in `BEGIN IMMEDIATE`.
  - `start` requires positive unexpired spendable credit and an active enrolled device; configured app-process use is counted once across all targets.
  - `pause` and `stop` on an active session create durable commands returning `202` (`session_status: "active"`, `transition_pending: true`) until atomic agent completion (`POST /api/v1/agent/commands/{command_id}/complete`) settles the lease and finalizes the session; clean `stop` on a paused session returns `200` synchronously.
  - `resume` accepts optional `device_id`, mandates it when resuming a historical paused session with `device_id IS NULL`, rejects mismatch with `409 INVALID_STATE_TRANSITION`, and binds atomically inside `BEGIN IMMEDIATE` (**D1**).
  - `POST /api/v1/agent/leases/renew` commits eligible prior settlement and returns HTTP `200` with `next_lease: null`, `cutoff_required: true`, and `denial_reason` (`INSUFFICIENT_CREDITS` or `EXTENSION_NOT_AVAILABLE`, **D2**) when the next lease cannot be issued.
  - Command-less owner recovery waiver requires explicit `target_action: "pause" | "stop"` (**D3**); DB checks enforce `ck_lease_recovery_audits_action`, `ck_lease_recovery_audits_target_action`, and `ck_lease_recovery_audits_action_target_consistency`; contradiction with an active command returns `409`.
  - Late stop never creates debt; legacy `overdraft_seconds` remains zero for new sessions. Extensions require a separate explicit confirmation under ADR-012.
- **Focus & Entertainment Mutual Exclusion (`ADR-010`):**
  - Running focus session blocks entertainment `start` and `resume` (`HTTP 409`); running entertainment session blocks focus `start` and `resume` (`HTTP 409`).
  - Paused session of one type coexists with running session of the other type, and cannot resume until the conflicting active session is paused/stopped/completed.

- **Milestone 2 Cross-Stage Integration (`test_milestone2_integration.py`, Stage 6 — Implemented & Verified):**
  - End-to-end Focus → Reward → Wallet HTTP + lifespan workflow with `Idempotency-Key` replay/`409` conflict, paused interval exclusion, and strictly read-only GET snapshots.
  - Mid-session `PUT /api/v1/policy` reassignment of active/paused/`needs_review` sessions, cap-clamped completion under new policy, and `Q2` cap reduction below live balance without confiscating existing credits.
  - Multi-boot lifespan startup recovery (`active` → `needs_review` with `server_restart_open_segment`, `paused` survival across restart), audited `/review` (`adjust_and_complete` and `discard_session` with zero reward/ledger writes), and post-7d cache-expiry terminal state protection.
  - Multi-lot wallet expiry materialization, read-only overdue lot exclusion on `GET /api/v1/wallet`, and time-aware accounting reconciliation distinguishing ledger balance, spendable unexpired balance (`expires_at > now_utc`), and overdue-unmaterialized gaps.
  - `ADR-010` mutual exclusion (`409 CONFLICTING_ACTIVE_SESSION`) on focus `start` and `resume` when an active `EntertainmentSession` exists.
  - Systematic localhost security & CSRF verification (`INVALID_HOST`, `CSRF_FAILED`, `ORIGIN_NOT_ALLOWED`, `LOCAL_SERVICE_NOT_ENABLED`) across all 7 Milestone 2 mutation routes (`PUT /api/v1/policy`, `POST /api/v1/sessions`, `/pause`, `/resume`, `/complete`, `/cancel`, `/review`) with zero DB mutation.

---

## 3. Security Testing Expectations (`backend/tests/test_security.py`)

- Verify every safe method (`GET`, `HEAD`, `OPTIONS`) succeeds with valid `Host`.
- Reject spoofed `Host` headers (`403`) across safe and mutating methods to prevent DNS rebinding.
- Deny-by-default method handling: verify `POST`, `PUT`, `PATCH`, `DELETE`, and unknown/custom HTTP methods all undergo Origin, `Sec-Fetch-Site`, and `X-Tymora-Request` checks (`403` on missing `Origin`, invalid `Origin`, `cross-site`/`none` `Sec-Fetch-Site`, or missing `X-Tymora-Request`), and reject unsupported methods with `405 Method Not Allowed` once security checks pass.
- Verify strict CORS allowlist headers on allowed vs disallowed preflight (`OPTIONS`) and `GET` requests, and verify browser vs trusted local service separation (`TYMORA_ALLOW_TRUSTED_LOCAL_SERVICES`).

---

## 4. End-to-End Testing Expectations

- Full local workflow (after Milestone 3 implementation):
  - Start/pause/resume/complete focus session → verify gross reward, FIFO debt repayment, wallet remainder, and lot expiry → start controlled entertainment session → verify normal lease FIFO consumption/reservations/cutoff → explicitly quote and confirm an extension → verify actual extension use creates debt → repay debt with later focus rewards → stop/lease reconciliation → update policy → test `needs_review` recovery flow.
- Frontend checks: `tsc --noEmit` and `npm run build` succeed cleanly.

---

## 5. Milestone 3 Architecture Acceptance Test Expectations

### 5.1 Wallet FIFO, Reservations, and Expiry (`FEAT-005`, Stage 3.1 — Merged via PR `#12`)

- Spend multiple lots strictly earliest-expiring-first, with deterministic tie-breakers; exact `expires_at == now_utc` is expired.
- Reserve only unreserved remaining seconds; concurrent leases and other wallet mutations cannot reserve/spend the same seconds.
- Wallet GET reports spendable and reserved amounts correctly and causes zero writes, expiry materialization, or lease reconciliation.
- A normal lease is at most 30 seconds and ends no later than the relevant lot expiry.
- Valid lease reports consume only the reserved seconds actually used, release unused reservations, and reconcile before expiry materialization.
- Each positive normal-credit lease report creates exactly one negative spend transaction linked to that lease and its entertainment session, with FIFO wallet allocations; zero-use reports create no wallet transaction. Multiple leases in one session create multiple spend transactions without duplicate lease settlement.
- Milestone 3 migration drops the v0.1 unique-per-entertainment-session spend index, adds unique-per-lease spend identity, preserves historical rows, sign/nonzero constraints, the focus earn unique index, and all foreign-key checks.
- A lot expiring during a paused session is unavailable on resume; pause consumes zero.
- Validate ledger = spendable + active reservations + overdue-unmaterialized gap before materialization and full reconciliation after settlement/materialization.

### 5.2 Explicit Extension, Debt, and Focus Settlement (`FEAT-006` Stage 3.2 Subset — Implemented & Verified; Stage 3.3 HTTP Lifecycle Deferred)

- Verified locally across `test_migration_0006.py` (`19`), `test_entertainment_policy.py` (`10`), `test_debt_extensions.py` (`16`), `test_focus_debt_settlement.py` (`12`), and `test_debt_api.py` (`5`):
- **Migration `0006` & Constraints:** Online-only `0005 -> 0006` upgrade/downgrade, metadata parity, offline `--sql` rejection, partial-index verification, 32-bit bounds, and downgrade refusals across all 8 Stage 3.2 artifact categories (`policy`, `request`, `active`/`consumed`/`released`/`revoked` authorizations, `debt_lot`, `settlement_zero_gross`, `repayment_allocation`, `extension_lease`, zero/debt `extension_report`).
- **Policy Bootstrap (`Q1`):** `_lifespan` seeds default `900s / 3600s / 30s` cleanly (including `threading.Barrier(4)` concurrent bootstrap), rejects historical-inactive/multi-active DB states with state cleanup + engine disposal, and exposes zero public entertainment-policy endpoints.
- **Extension Quotes, Confirmations & Partial Accounting:** `300s` quote TTL without creating exposure/debt; zero spendable/reserved balance & no unsettled lease requirements; immutable empty `{}` confirm; `> 900s` / `> 3600s` (`debt + active_exposure + requested`) rejection; `resulting_outstanding_debt` repayment estimate; partial usage (`900s -> 18s -> 882s`), release/revocation without creating debt for unused seconds (`revocation_reason` required on revoke), fail-closed `consumed_seconds == SUM(debt_lots.amount_seconds)` reconciliation and over-repayment checks, zero debt on `0s` / `unsettled_missing`, durable report replay after 7d cache pruning, and `threading.Barrier(4)` concurrent confirm/lease/settlement serialization.
- **Atomic Focus Settlement & Overflow (`Q5`):** Multi-lot FIFO `(created_at ASC, id ASC)` repayment before wallet cap clamping across both `/complete` and `/review` (`adjust_and_complete`), zero-gross `0/0/0/0/0` settlement, `reward_seconds_granted == wallet_granted_seconds`, `raw_reward_seconds > 2,147,483,647` atomic `422` rollback, post-7d durable guard, and `threading.Barrier` concurrency between competing focus completions and authorization release.
- **HTTP APIs & Security (`Q4`):** `POST /api/v1/extension-requests`, `POST /api/v1/extension-requests/{request_id}/confirm` (`201`/`200` replay, `{}` only, `paused` session without auto-resume/lease), strictly read-only `GET /api/v1/debt` & signed `GET /api/v1/debt/transactions` (full 20-table snapshot zero-write proof, omitted `idempotency_key`), end-to-end Stage 3.2 HTTP flow, and `LocalhostSecurityMiddleware` enforcement.
- **Remaining Stage 3.3 Deferred Coverage:** Controlled entertainment session HTTP lifecycle (`/api/v1/entertainment-sessions*`), public agent lease routes (`/api/v1/agent/leases/*`), and audited `unsettled_missing` recovery flows.

- **RFC 8785 JCS & Cryptography (`D5`, `D6`):** Deterministic JCS test vectors for UTF-16 code-unit property ordering, unpaired surrogate rejection, canonical string escaping, raw UTF-8 output, no insignificant whitespace, unescaped `/`, rejection of floats/`Decimal`/`NaN`/±Infinity, and integer bounds `-(2^53 - 1)`..`+(2^53 - 1)`. Exact LF-terminated domain separators verified (`16`/`22`/`24` bytes). Dedicated temporary key fixtures used in tests; prod/dev fail closed on missing/corrupted/mismatched keys.
- **Enrollment, Provenance & Devices (`D4`, `D7`):** `POST /api/v1/agent/enrollments` verified without mandatory `Idempotency-Key` or HMAC auth, single-use atomic `BEGIN IMMEDIATE` redemption, plaintext secret only in initial `201`, never cached in `idempotency_records`, duplicate redemption cannot create a device or replay the secret. Re-enrollment creates a new `device_id` preserving `replaces_device_id` / `replaced_device_id`. `GET /api/v1/devices` verified read-only (`created_at DESC, id DESC`), exact non-secret fields, excluding secrets/`credential_ciphertext`/`credential_key_id`/tokens. Local owner CLI `token_id` inspection returns `redeemed_device_id` for lost-response recovery.

### 5.3 Agent, Authentication, and Enforcement (`FEAT-103`, Stage 3.4)

- One-time enrollment, unique per-device 256-bit HMAC-SHA256 secret (AES-256-GCM encrypted at rest at backend per ADR-018; DPAPI-protected local storage on Windows), revoke-and-re-enroll replacement (**D4**), and revocation (`decommission` vs `compromise`).
- `X-Tymora-Request` alone cannot authenticate agent writes; revoked/unknown devices receive no leases.
- Agent observes only configured process identities/running state; no content, titles, screenshots, keystrokes, or messages are collected.
- Multiple configured apps share one clock; overlapping processes do not multiply usage.
- Backend outage: only remaining valid lease is honored; apps block at expiry; no offline extension.
- Agent restart requires server reconciliation; missing reports block further leases/sessions until audited recovery and never create debt.
- Graceful close then blocked state; force termination is off by default and opt-in per app; document best-effort user-space limitation.

### 5.4 API, Concurrency, and Read Semantics

- Extension quote/confirm, pause/stop, recovery waiver, lease report/renewal, command completion, and revocation writes require idempotency and execute atomically inside `BEGIN IMMEDIATE`. Initial enrollment (`POST /api/v1/agent/enrollments`) has no mandatory `Idempotency-Key` and relies on atomic single-use token consumption (**D7**).
- Lease sequence and report replay protection are checked inside the same transaction as reservation/debt settlement.
- Debt and wallet GET APIs are strictly read-only and do not reconcile leases, materialize expiry, or prune idempotency records.
- ADR-010 active focus/entertainment mutual exclusion remains race-safe under concurrent start/resume and lease operations.

