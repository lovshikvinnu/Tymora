# Tymora — Milestone 3 Stage 3.2 Architecture & Implementation Plan
# Debt Accounting, Explicit Extensions & Focus Reward Settlement (`FEAT-006` Foundation)

> **Status:** Implemented (`T1`–`T5` Merged via PRs `#14`–`#18`; `T6` Verification & Closeout Pending Review)  
> **Repository:** `lovshikvinnu/Tymora`  
> **Baseline / `main` Head at T6 Closeout:** `7b3a471217df81b22e67087eb11a2961266ba28fd12d6393348e392dafcc1629` (`PR #18` Stage 3.2 T5 merged)  
> **Stage 3.2 Delivery History:**
> - **T1 — Migration `0006` & ORM Models:** Merged via PR `#14` (`e0dfeba8f1ccf6d6014d4f56f08c5781c7d7513fb8388714c346918dd99a1737`)
> - **T2 — Entertainment Policy Service & Lifespan Bootstrap:** Merged via PR `#15` (`c3f7cf3ddd3a4a8c5c06fdb3eca733fc777d356b0968ac63a20219684e408889`)
> - **T3 — Debt Repository, Extension Accounting & Services:** Merged via PR `#16` (`8ac3ccede7ffb0e222a3a2e931fbfb931e82a49e90c324f0fb00d75aaf428404`)
> - **T4 — FIFO Debt Repayment & Atomic Focus Settlement:** Merged via PR `#17` (`a0368786b993f805dbafcebdbdccd4a49784302c58e90884c59643a0077df1b5`)
> - **T5 — Extension & Read-Only Debt HTTP APIs:** Merged via PR `#18` (`7b3a471217df81b22e67087eb11a2961266ba28fd12d6393348e392dafcc1629`)
> - **T6 — Final Verification & Documentation Closeout:** Verified locally on `docs/m3-stage-3-2-t6-closeout` (`324` passing backend tests, `62` focused Stage 3.2 tests, full temp-DB Alembic `0006` lifecycle); closeout PR open for independent review.
> **Authorization Boundary:** Stage 3.2 implementation (`T1`–`T6`) covers explicit extension quotes/confirmations, debt ledger accounting, atomic focus reward FIFO repayment, and read-only `/api/v1/debt*` APIs only. **Stage 3.3 (Controlled Entertainment Lifecycle & Agent Leases)**, **Stage 3.4 (Windows Enforcement Agent)**, and **Stage 3.5 (Dashboard)** remain **unimplemented** and gated on separate architecture/planning review and owner authorization.

---

## 1. Objective, Verified Baseline & Strict Scope Boundary

Stage 3.2 implements the **explicit extension consent, non-expiring debt ledger, FIFO debt repayment at focus settlement, and read-only debt APIs** mandated by [ADR-012](../adr/ADR-012-explicit-extension-debt-accounting.md), [API_SPEC.md](../api/API_SPEC.md), and [DATABASE.md §5.2/§5.4/§5.6](../database/DATABASE.md), building directly on the merged Stage 3.1 baseline (`PR #12` @ `ebeda64d52`).

### Verified Baseline Findings From Merged Code (`main` @ `ebeda64d52`)

Inspecting the actual merged codebase confirms four critical facts that shape Stage 3.2:

1. **`focus_service._settle_completion_reward_in_tx()`** (`backend/app/services/focus_service.py`) is the single shared reward-settlement hook invoked inside `BEGIN IMMEDIATE` by both `complete_focus_session()` and `review_focus_session(action="adjust_and_complete")`. Today it calls `reward_service.calculate_reward()` and passes `raw_reward_seconds` directly to `wallet_service.earn_credits_in_tx()`, then sets `focus_session.reward_seconds_granted = earn_result.credited_seconds`. Stage 3.2 inserts overflow guardrails and FIFO debt repayment between `reward_service.calculate_reward()` and `wallet_service.earn_credits_in_tx()` inside that exact atomic transaction.
2. **`EntertainmentSessionLease`** (`backend/app/models/entertainment.py`) already permits `entitlement_type IN ('wallet', 'extension')` and `status IN ('active', 'unsettled_missing', 'settled', 'cancelled')`, with `uq_entertainment_lease_single_unsettled` (`WHERE status IN ('active', 'unsettled_missing')`), `uq_entertainment_lease_session_seq`, and trusted server `utc_now()` clock resolution via `wallet_service._resolve_trusted_lease_issuance_time()`. However, `extension_authorization_id` FK was intentionally deferred from Migration `0005`.
3. **`EntertainmentLeaseReport`** (`0005_wallet_fifo_and_lease_reservations.py` & `backend/app/models/entertainment.py`) currently enforces:
   - `ck_lease_reports_outcome`: `settlement_outcome IN ('settled_spend', 'settled_zero')`
   - `ck_lease_reports_outcome_consistency`: `reported_active_seconds > 0` requires `wallet_transaction_id IS NOT NULL`.
   Because an accepted positive extension lease report creates a `DebtLot` and **never** a `WalletTransaction` (`wallet_transaction_id IS NULL`), Migration `0006` MUST update both constraints on `entertainment_lease_reports` to permit `settlement_outcome = 'settled_debt'` with `reported_active_seconds > 0 AND wallet_transaction_id IS NULL`.
4. **No GitHub Actions CI is configured;** `262` backend tests passed locally on Stage 3.1 (`PR #12`).

### Strict In-Scope vs. Deferred Boundaries

| In Scope (Stage 3.2) | Explicitly Deferred (Stages 3.3–3.5) |
|---|---|
| `EntertainmentPolicy` model & `_lifespan` default bootstrap (`900s` / `3600s` / `30s`) | `GET`/`PUT /api/v1/entertainment-policy` HTTP routes (explicitly excluded by `Q1`) |
| `POST /api/v1/extension-requests` & `POST /api/v1/extension-requests/{request_id}/confirm` | Controlled entertainment HTTP lifecycle (`/entertainment-sessions`, `/pause`, `/resume`, `/stop`) *(Stage 3.3)* |
| `ExtensionAuthorization` (cumulative usage/exposure tracking) + `DebtLot` + `DebtRepaymentAllocation` + `FocusRewardSettlement` | Agent lease HTTP routes (`/agent/leases/renew`, `/agent/leases/{lease_id}/report`) *(Stage 3.3)* |
| Strictly service-internal extension lease issuance & settlement primitives (mirroring Stage 3.1) | Device enrollment, revocation, and app targets (`enforcement_devices`, `/agent/enrollments`, `/devices/{id}/revoke`) *(Stage 3.3–3.4)* |
| Atomic focus settlement (overflow check -> FIFO debt repayment -> wallet remainder -> cap) + `FocusSessionRewardOutcomeResponse` additive fields | Audited missing-report recovery endpoints for `unsettled_missing` leases *(Stage 3.3)* |
| Strictly read-only `GET /api/v1/debt` & `GET /api/v1/debt/transactions` | Windows desktop-app enforcement agent binary *(Stage 3.4)* & Web UI (`dashboard/`) *(Stage 3.5)* |
| Online-only Alembic `Migration 0006_debt_accounting_and_extensions` | Multi-device schema evolution (`device_id` FK on leases) *(Stage 3.3)* |

---

## 2. Critical Invariants (Non-Negotiable)

1. **Separate accounting domains:** Debt lives exclusively in `debt_lots` and `debt_repayment_allocations`; it never creates negative `wallet_transactions` rows or allows a negative wallet balance.
2. **Explicit confirmation & actual accepted use only:** Quotes create zero exposure and zero debt. Confirmed authorizations reserve debt capacity (`exposure`), not debt. Unused extension seconds create zero debt upon release/revocation. Late stops, `unsettled_missing` lease reports, agent delays, or backend outages never create debt.
3. **Hard numerical limits:** Default `max_extension_seconds = 900` per authorization and `max_outstanding_debt_seconds = 3600` (`outstanding_debt + active_unconsumed_exposure + newly_approved <= 3600`). Over-limit requests are **rejected**, never silently shortened.
4. **Debt permanence:** Debt never expires, and debt repayments are never reversed by 48-hour credit-lot expiry.
5. **Focus settlement ordering & overflow safety:** `gross_reward = calculate_reward(...)` -> validate `gross_reward <= POSTGRES_INT32_MAX` (reject atomically with `422` if exceeded; never truncate or clamp gross rewards) -> FIFO debt repayment (`min(gross_reward, outstanding_debt)`) -> wallet earn (`wallet_requested = gross_reward - debt_repaid`) -> existing `S + A + O_unreserved` wallet cap clamping. `focus_sessions.reward_seconds_granted` **continues to equal actual wallet credit granted (`wallet_granted_seconds`)**.
6. **Zero-gross completions & retries:** Zero-gross reward completions write a `0/0/0/0/0` `FocusRewardSettlement` row, zero `DebtRepaymentAllocation` rows, and zero `WalletTransaction` / `CreditLot` rows; terminal `completed` state + `UNIQUE (focus_session_id)` block duplicate repayment or double credit after 7-day cache pruning.
7. **Atomicity & strict read-only GETs:** All mutations run under `BEGIN IMMEDIATE`; repositories flush only and never commit; GET endpoints perform zero writes, zero expiry materialization, and zero idempotency pruning.
8. **No client-controlled debt creation:** No public HTTP route or caller parameter may create a `DebtLot` or supply an issuance timestamp.

---

## 3. Resolving the Stage 3.2 vs. Stage 3.3 Boundary

**The Boundary:** `ADR-012` specifies that `DebtLot` grants originate solely from accepted positive usage reports against valid extension leases (`debt_lots.lease_report_id` FK UNIQUE + `debt_lots.extension_authorization_id` FK), while Stage 3.3 owns the entertainment session lifecycle (`/entertainment-sessions*`) and agent lease HTTP endpoints (`/agent/leases/*`).

**Strict Service-Internal Primitives (Consistent with Stage 3.1):**
Just as Stage 3.1 kept lease reservation and settlement internal to `wallet_service` (`reserve_credits_for_lease[_in_tx]`, `settle_lease_reservation[_in_tx]`, `mark_lease_unsettled_missing[_in_tx]`) with zero lease/entertainment HTTP endpoints, Stage 3.2 places extension lease primitives strictly in the backend service layer (`debt_service`):

- **Strictly Service-Internal Only:** `issue_extension_lease[_in_tx]`, `settle_extension_lease_report[_in_tx]`, and `release_extension_authorization[_in_tx]` have **no FastAPI router, no public HTTP route, and no client-callable debt endpoint**. No alternative "test-only debt shortcut" or direct `create_debt_lot` helper is added.
- **Who May Invoke Them:** Only trusted backend orchestration (future Stage 3.3 lease/entertainment services) and controlled Stage 3.2 backend service/integration tests exercising the real schema and constraints (with deterministic timestamps injected only via the existing module `utc_now` test seam).
- **Stage 3.3 Boundary Preserved:** Stage 3.3 continues to own entertainment session HTTP lifecycle (`start`/`pause`/`resume`/`stop`), device authentication, `device_id` FK binding, agent lease renewal/reporting routes, and owner-audited recovery of `unsettled_missing` leases.

---

## 4. Detailed Component & Lifecycle Design

### 4.1 Versioned `EntertainmentPolicy` (`backend/app/models/policy.py`, `entertainment_policy_service.py`)

Model **`EntertainmentPolicy`** (`entertainment_policies`):
- `id: Uuid` PK (`new_uuid`)
- `max_extension_seconds: Integer` (`>= 1`, `<= POSTGRES_INT32_MAX`, default `900`)
- `max_outstanding_debt_seconds: Integer` (`>= 1`, `<= POSTGRES_INT32_MAX`, default `3600`, `CheckConstraint("max_outstanding_debt_seconds >= max_extension_seconds")`)
- `max_lease_seconds: Integer` (`>= 1`, `<= POSTGRES_INT32_MAX`, default `30`)
- `is_active: Boolean` (default `True`, partial unique `uq_entertainment_policies_single_active` `WHERE is_active = 1`)
- `created_at: DateTime(timezone=True)`

**Lifespan Initialization (`Q1`):** `_lifespan` (`backend/app/main.py`) invokes `entertainment_policy_service.initialize_default_policy(engine)` inside `BEGIN IMMEDIATE` immediately after `initialize_default_policy(engine)` (seeding `900 / 3600 / 30` when empty; failing startup cleanly if only inactive or multiple active rows exist). Per **Q1**, Stage 3.2 exposes **no** HTTP `GET`/`PUT` `/api/v1/entertainment-policy` endpoints.

### 4.2 Extension Quote & Confirmation Semantics

#### Quote: `POST /api/v1/extension-requests` (`201 Created`)
- **Security & Idempotency:** Protected by `LocalhostSecurityMiddleware` (`X-Tymora-Request`); requires `Idempotency-Key` (`UUIDv4 <= 64` chars, 7-day cache under `OP_EXTENSION_REQUEST`).
- **Payload (`extra="forbid"`):** `entertainment_session_id: UUIDv4`, `requested_seconds: StrictInt` (`>= 1`, `<= POSTGRES_INT32_MAX`).
- **Quote Rules & Snapshot (`BEGIN IMMEDIATE`):**
  1. Resolve active `EntertainmentPolicy` & active `RewardPolicy` (`500 INTERNAL_ERROR` if missing/corrupted).
  2. Call `wallet_service.materialize_expired_lots(session, now_utc=resolved_now)`.
  3. Validate `entertainment_session` exists (`404`) and `status IN ('active', 'paused')` (**Q3**; `409 INVALID_STATE_TRANSITION` if `completed`). Note: quoting/confirming on a `paused` session does **not** resume the session or issue a lease.
  4. Enforce zero unsettled leases (`get_unsettled_lease_for_session is None`, else `409 LEASE_UNRECONCILED`), `available_balance_seconds == 0`, `reserved_balance_seconds == 0`, and zero `'active'` `ExtensionAuthorization` for the session (`409 EXTENSION_NOT_AVAILABLE`).
  5. Reject `requested_seconds > active_ent_policy.max_extension_seconds` (`900s`) with `409 DEBT_LIMIT_EXCEEDED` (never shorten).
  6. Compute `outstanding_debt = SUM(debt_lots.amount_seconds) - SUM(debt_repayment_allocations.seconds_repaid)` and `active_exposure = SUM(approved_seconds - consumed_seconds WHERE status = 'active')`. Reject if `outstanding_debt + active_exposure + requested_seconds > active_ent_policy.max_outstanding_debt_seconds` (`3600s`) with `409 DEBT_LIMIT_EXCEEDED`.
  7. **Resulting-Debt Repayment Estimate (`Q2`):** Compute `quoted_outstanding_debt_seconds = outstanding_debt + requested_seconds` (resulting debt if extension is fully used) and `quoted_productive_repayment_seconds = max(reward_policy.min_earning_interval_seconds, (quoted_outstanding_debt_seconds * reward_policy.earn_ratio_denominator + reward_policy.earn_ratio_numerator - 1) // reward_policy.earn_ratio_numerator)`.
  8. **Immutable Policy Snapshot & TTL (`Q2`):** Store `policy_id = active_ent_policy.id`, `reward_policy_id = active_reward_policy.id`, `expires_at = resolved_now + timedelta(seconds=300)` (`300`-second fixed quote TTL). Quotes create zero exposure and zero debt.

#### Confirmation: `POST /api/v1/extension-requests/{request_id}/confirm` (`201 Created` / replay `200 OK`)
- **Security & Idempotency:** Protected by `LocalhostSecurityMiddleware` (`X-Tymora-Request`); requires `Idempotency-Key` (`UUIDv4 <= 64` chars).
- **Payload (`Q2`):** Empty JSON body `{}` (`ConfigDict(extra="forbid")`, schema accepts `{}` only — the client **cannot** supply a replacement duration or alter quoted terms).
- **Atomic Verification & Confirmation (`BEGIN IMMEDIATE`):**
  1. Check durable permanent idempotency FIRST via `ExtensionAuthorization` (`uq_extension_authorizations_idempotency` and `uq_extension_authorizations_request`): same `(request_id, idempotency_key)` replays stored authorization even after 7-day cache expiry (`replayed=True`); same `request_id` + different key raises `409 INVALID_STATE_TRANSITION`; same key + different `request_id` raises `409 IDEMPOTENCY_KEY_CONFLICT`.
  2. Look up `EntertainmentExtensionRequest` (`404 EXTENSION_REQUEST_NOT_FOUND`).
  3. Reject expired quote (`resolved_now >= coerce_utc(ext_req.expires_at)` -> `409 EXTENSION_QUOTE_EXPIRED`).
  4. Resolve active `EntertainmentPolicy` & `RewardPolicy`: reject policy-version drift (`ext_req.policy_id != active_ent_policy.id` OR `ext_req.reward_policy_id != active_reward_policy.id` -> `409 POLICY_CHANGED` / `INVALID_STATE_TRANSITION`).
  5. Run `wallet_service.materialize_expired_lots(session, now_utc=resolved_now)` and re-validate: session still `'active'` or `'paused'` (does not resume or issue lease), zero unsettled leases (`409 LEASE_UNRECONCILED`), `available_balance_seconds == 0`, `reserved_balance_seconds == 0`, zero `'active'` unconsumed `ExtensionAuthorization` (`409 EXTENSION_NOT_AVAILABLE`), and `outstanding_debt + active_exposure + ext_req.requested_seconds <= active_ent_policy.max_outstanding_debt_seconds` (`409 DEBT_LIMIT_EXCEEDED`).
  6. Insert immutable `ExtensionAuthorization` (`approved_seconds = ext_req.requested_seconds`, `consumed_seconds = 0`, `released_seconds = 0`, `status = 'active'`, `resolved_at = None`, `confirmed_at = resolved_now`). `approved_seconds` is immutable and never altered by later settlements or releases.

### 4.3 Partial Extension Authorization Accounting & Lifecycle

`ExtensionAuthorization` (`extension_authorizations`) tracks cumulative usage explicitly rather than inferring completion from a single report:

- **Columns:** `id`, `request_id` (`FK UNIQUE`), `entertainment_session_id` (`FK`), `policy_id` (`FK`), `approved_seconds` (immutable), `consumed_seconds` (default `0`), `released_seconds` (default `0`), `status` (`'active' | 'consumed' | 'released' | 'revoked'`), `idempotency_key` (`UNIQUE`), `confirmed_at`, `released_at` (nullable), `resolved_at` (nullable), `revocation_reason` (nullable `Text` / `String(500)`), `created_at`.
- **Mutually Consistent State & Database `CHECK` Invariants:**
  - `approved_seconds > 0 AND approved_seconds <= POSTGRES_INT32_MAX`
  - `consumed_seconds >= 0 AND consumed_seconds <= approved_seconds`
  - `released_seconds >= 0 AND released_seconds <= approved_seconds`
  - `status IN ('active', 'consumed', 'released', 'revoked')`
  - **`active`:** `(status != 'active') OR (consumed_seconds < approved_seconds AND released_seconds = 0 AND released_at IS NULL AND resolved_at IS NULL AND revocation_reason IS NULL)`
  - **`consumed`:** `(status != 'consumed') OR (consumed_seconds = approved_seconds AND released_seconds = 0 AND released_at IS NULL AND resolved_at IS NOT NULL AND revocation_reason IS NULL)`
  - **`released`:** `(status != 'released') OR (consumed_seconds < approved_seconds AND released_seconds = approved_seconds - consumed_seconds AND released_at IS NOT NULL AND resolved_at IS NOT NULL AND revocation_reason IS NULL)`
  - **`revoked`:** `(status != 'revoked') OR (consumed_seconds < approved_seconds AND released_seconds = approved_seconds - consumed_seconds AND released_at IS NOT NULL AND resolved_at IS NOT NULL AND revocation_reason IS NOT NULL AND length(trim(revocation_reason)) >= 1)`
  - Partial unique `uq_ext_auth_single_active_per_session` (`entertainment_session_id`) `WHERE status = 'active'`.
- **Cumulative-Used Accounting Invariant & Reconciliation Behavior:**
  - Exact cumulative-used identity:
    `consumed_seconds = SUM(debt_lots.amount_seconds WHERE extension_authorization_id = auth.id)` (treating zero rows as `0`).
  - Remaining authorization exposure while `status = 'active'` is `approved_seconds - consumed_seconds` (`> 0`), and `0` in all terminal states (`consumed`, `released`, `revoked`).
  - **Fail-closed reconciliation rule:** Every `BEGIN IMMEDIATE` operation touching an authorization (`issue_extension_lease_in_tx`, `settle_extension_lease_report_in_tx`, `release_extension_authorization_in_tx`, `revoke_extension_authorization_in_tx`) and internal reconciliation helpers verify `auth.consumed_seconds == SUM(debt_lots.amount_seconds for auth.id)`.
    - If a mismatch is detected (`InternalError`), the service MUST **fail closed** (rejecting further lease issuance, authorization release, or revocation inside that transaction), **preserve all existing `debt_lots`, `entertainment_lease_reports`, and `extension_authorizations` audit evidence**, and **never silently overwrite counters (`consumed_seconds`/`released_seconds`) or fabricate synthetic debt** to repair the mismatch.
    - Future audited recovery (out of Stage 3.2 scope; **no public recovery endpoint is introduced in Stage 3.2**) must inspect immutable `entertainment_lease_reports` and `debt_lots` with an explicit audit record before any corrective state repair.
- **Concrete Partial-Usage Walkthrough (Multiple Leases & Reports):**
  1. Confirmation approves `900s` -> `approved_seconds=900, consumed_seconds=0, released_seconds=0, status='active', released_at=NULL, resolved_at=NULL, revocation_reason=NULL`. Exposure = `900s`; Debt = `0s`.
  2. Extension Lease #1 issued for `30s` (`requested_seconds <= min(policy.max_lease_seconds, approved_seconds - consumed_seconds)`), using `wallet_service._resolve_trusted_lease_issuance_time()`. Exposure stays `900s`; Debt stays `0s`.
  3. Lease #1 settled with accepted report `reported_active_seconds = 18`:
     - Inside `BEGIN IMMEDIATE`, `settle_extension_lease_report_in_tx` verifies `auth.consumed_seconds == SUM(debt_lots)` (`0 == 0`), inserts `EntertainmentLeaseReport(lease_id=L1, reported_active_seconds=18, settlement_outcome='settled_debt', wallet_transaction_id=None)`, inserts **one** `DebtLot(extension_authorization_id=auth.id, lease_report_id=report.id, amount_seconds=18)`, increments `auth.consumed_seconds += 18` (`18 < 900`, keeping `auth.status = 'active'`, `released_seconds = 0`, `released_at = NULL`, `resolved_at = NULL`), and sets Lease #1 `status = 'settled'`.
     - Result: Debt created = `18s`; remaining authorization exposure = `900 - 18 = 882s`. A single report NEVER marks a partial authorization consumed.
  4. Multiple subsequent leases (#2, #3, ...) reference the same `extension_authorization_id`:
     - An accepted `0s` report writes `EntertainmentLeaseReport(reported_active_seconds=0, settlement_outcome='settled_zero', wallet_transaction_id=None)`, writes **zero** `DebtLot`s, and leaves `consumed_seconds` (`18`) and exposure (`882`) unchanged.
     - Only when cumulative `consumed_seconds == approved_seconds` (`900 == 900`) does `auth.status` transition `'active' -> 'consumed'` with `resolved_at = now_utc` (`released_seconds = 0`, `released_at = NULL`, exposure = `0s`), allowing a fresh extension quote/confirm in the same session if debt cap allows.
  5. When unused exposure is closed (`consumed_seconds < approved_seconds`):
     - `release_extension_authorization_in_tx` (on session end) sets `released_seconds = approved_seconds - consumed_seconds` (`882s`), `status = 'released'`, `released_at = now_utc`, `resolved_at = now_utc`, `revocation_reason = NULL`.
     - `revoke_extension_authorization_in_tx` sets `released_seconds = approved_seconds - consumed_seconds`, `status = 'revoked'`, `released_at = now_utc`, `resolved_at = now_utc`, with mandatory non-empty `revocation_reason`.
     - In both cases `approved_seconds` (`900`) and `consumed_seconds` (`18`) stay intact, zero debt is created for the `882s` unused exposure, and remaining exposure drops to `0s`.
- **Serialization:** All lease issuances, report settlements, releases, and revocations execute inside `BEGIN IMMEDIATE`; SQLite single-writer locking + `uq_entertainment_lease_single_unsettled` + `uq_entertainment_lease_reports_lease` + `uq_debt_lots_lease_report` prevent concurrent double-counting or lost updates.

### 4.4 Durable Lease Report Idempotency & `EntertainmentLeaseReport` Evolution

Stage 3.2 preserves the Stage 3.1 durable per-lease settlement receipt model cleanly:

- `entertainment_lease_reports` keeps `UNIQUE (lease_id)` (`uq_entertainment_lease_reports_lease`), `UNIQUE (idempotency_key)` (`uq_entertainment_lease_reports_idempotency`), and `UNIQUE (wallet_transaction_id)` (`uq_entertainment_lease_reports_tx`), while `debt_lots` enforces `UNIQUE (lease_report_id)` (`uq_debt_lots_lease_report`).
- **Outcome rules (`Migration 0006` evolution of Stage 3.1 `CHECK` constraints):**
  - `ck_lease_reports_outcome`: `settlement_outcome IN ('settled_spend', 'settled_zero', 'settled_debt')`
  - `ck_lease_reports_outcome_consistency`:
    - `(reported_active_seconds = 0 AND settlement_outcome = 'settled_zero' AND wallet_transaction_id IS NULL)`
    - `OR (reported_active_seconds > 0 AND settlement_outcome = 'settled_spend' AND wallet_transaction_id IS NOT NULL)`
    - `OR (reported_active_seconds > 0 AND settlement_outcome = 'settled_debt' AND wallet_transaction_id IS NULL)`
- **Domain segregation (`wallet` vs `extension` leases):**
  - Wallet lease reports produce `'settled_spend'` + `WalletTransaction` (`spend`) or `'settled_zero'`, never a `DebtLot`.
  - Extension lease reports produce `'settled_debt'` (`wallet_transaction_id = NULL`) + exactly one `DebtLot`, or `'settled_zero'` (`wallet_transaction_id = NULL`, zero `DebtLot`s).
- **Permanent Idempotent Replay Beyond 7-Day Cache:**
  - `settle_extension_lease_report_in_tx` checks `entertainment_lease_reports` by `lease_id` and `idempotency_key` directly (not relying on `idempotency_records`, so replays survive arbitrary pruning/deletion of the 7-day cache!):
    - Identical `(lease_id, idempotency_key, reported_active_seconds)` -> returns original report + `debt_lot_id` (or `None` if `settled_zero`) with `replayed=True`.
    - Matching `lease_id` + matching `idempotency_key` + mismatched `reported_active_seconds` -> `409 IDEMPOTENCY_KEY_CONFLICT`.
    - Matching `lease_id` + different `idempotency_key` -> `409 INVALID_STATE_TRANSITION`.
    - Different `lease_id` + already-used `idempotency_key` -> `409 IDEMPOTENCY_KEY_CONFLICT`.

### 4.5 Focus Reward Settlement, FIFO Debt Repayment & Overflow Protection

#### Models (`backend/app/models/debt.py`)
- **`DebtLot` (`debt_lots`):** `id`, `extension_authorization_id` (`FK`), `lease_report_id` (`FK UNIQUE`), `amount_seconds` (`1 .. POSTGRES_INT32_MAX`), `created_at` (FIFO index `(created_at, id)`). Never expires.
- **`FocusRewardSettlement` (`focus_reward_settlements`):** `id`, `focus_session_id` (`FK UNIQUE uq_focus_reward_settlements_session`), `gross_reward_seconds`, `debt_repaid_seconds`, `wallet_requested_seconds`, `wallet_granted_seconds`, `cap_forfeited_seconds`, `created_at` (all `0 .. POSTGRES_INT32_MAX`; CHECK `gross = debt_repaid + wallet_requested` and `wallet_requested = wallet_granted + cap_forfeited`).
- **`DebtRepaymentAllocation` (`debt_repayment_allocations`):** `id`, `settlement_id` (`FK`), `debt_lot_id` (`FK`), `seconds_repaid` (`1 .. POSTGRES_INT32_MAX`), `created_at`, `UniqueConstraint("settlement_id", "debt_lot_id")`. Append-only.

#### Reward Integer Overflow Protection
`reward_service.calculate_reward(total_active_seconds, rules)` uses unbounded Python integers, whereas persisted SQLite/PostgreSQL integer columns in `focus_reward_settlements`, `wallet_transactions`, `credit_lots`, and `focus_sessions.reward_seconds_granted` enforce signed 32-bit bounds (`<= 2,147,483,647`).

- **Explicit Rule (No Truncation or Silent Clamping):** Immediately after `reward_calc = reward_service.calculate_reward(active_seconds, rules)` inside `_settle_completion_reward_in_tx()`, verify:
  `if reward_calc.raw_reward_seconds > POSTGRES_INT32_MAX: raise ValidationError(...)` (`422 VALIDATION_ERROR`).
- Because this check executes **before** creating `FocusRewardSettlement`, `DebtRepaymentAllocation`, `WalletTransaction`, or finalizing `focus_session.status = 'completed'`, the enclosing `BEGIN IMMEDIATE` transaction rolls back atomically (matching Stage 5's `422` valid-segment overflow rollback semantics) with zero debt repayment, zero wallet writes, and preserved session/segment state.

#### Atomic Settlement Order (`focus_service._settle_completion_reward_in_tx`)
Inside one `BEGIN IMMEDIATE` transaction on `POST /sessions/{id}/complete` and `POST /sessions/{id}/review` (`adjust_and_complete`):
1. Look up durable settlement authority (`debt_repository.get_settlement_by_focus_session(session, focus_session.id)`): if a committed `FocusRewardSettlement` already exists (including `0/0/0/0/0` zero-gross settlements), **never** re-run FIFO debt repayment or `wallet_service.earn_credits_in_tx()`.
2. Calculate `reward_calc = reward_service.calculate_reward(...)`; enforce `reward_calc.raw_reward_seconds <= POSTGRES_INT32_MAX` (`422` rollback if exceeded).
3. Plan FIFO debt repayment (`debt_service.plan_fifo_repayment_in_tx(session, gross_reward_seconds=...)`): selects unpaid `debt_lots` (`amount_seconds - repaid > 0`) ordered deterministically `(created_at ASC, id ASC)`, allocating up to `min(gross, total_outstanding_debt)`. Yields `debt_repaid_seconds`, `alloc_slices`, and `wallet_requested_seconds = gross_reward_seconds - debt_repaid_seconds`.
4. Call `wallet_service.earn_credits_in_tx(session, ..., requested_reward_seconds=wallet_requested_seconds, now_utc=resolved_now)`: atomically materializes overdue unreserved wallet expiry (`materialize_expired_lots`) and applies `S + A + O_unreserved` cap clamping to `wallet_requested_seconds`.
5. Persist **one** `FocusRewardSettlement` row (`0/0/0/0/0` when `gross_reward_seconds = 0`, zero allocations/wallet rows) and flush, then persist all `DebtRepaymentAllocation` rows and flush.
6. Set `focus_session.status = "completed"`, `paused_at = None`, `ended_at = resolved_now`, **`focus_session.reward_seconds_granted = earn_result.credited_seconds`**, `updated_at = resolved_now`, flush, and save the 7-day idempotency response (`OP_FOCUS_COMPLETE` / `OP_FOCUS_REVIEW`).

#### Durable Settlement Retry & Replay Protection (`complete` & `review`)
Both `POST /api/v1/sessions/{session_id}/complete` and `POST /api/v1/sessions/{session_id}/review` (`adjust_and_complete`) share identical protection in `focus_service.py`:
- **Committed authority:** The first successful completion writes `FocusRewardSettlement`, any `DebtRepaymentAllocation` rows, any `WalletTransaction` + `CreditLot`, terminal `focus_sessions.status = 'completed'`, and the 7-day `IdempotencyRecord` atomically in one `BEGIN IMMEDIATE` transaction. Zero-gross completions (`0/0/0/0/0`) receive this exact same durable protection.
- **Retries within 7-day cache (same `Idempotency-Key` + matching target/payload):** `idempotency_service.lookup_cached_response` returns the original persisted response immediately without touching debt repayment or wallet earning; reusing the same `Idempotency-Key` with a different payload/target raises `409 IDEMPOTENCY_KEY_CONFLICT`.
- **Retries after 7-day cache expiry or with a different `Idempotency-Key`:** Because `focus_session.status` is already terminal (`'completed'`), both `_complete_in_tx()` and `review_focus_session()` reject the request with **`409 INVALID_STATE_TRANSITION`** (preserving the established Stage 5 HTTP API contract without inventing a new retry endpoint) and never invoke FIFO debt repayment or `wallet_service.earn_credits_in_tx()`.
- **Service & database defense-in-depth:** `_settle_completion_reward_in_tx()` checks `FocusRewardSettlement` directly as durable authority (failing closed with `409 INVALID_STATE_TRANSITION` rather than settling twice if invoked on an already-settled session), and `uq_focus_reward_settlements_session` (`UNIQUE (focus_session_id)`) + `uq_wallet_tx_focus_session` guarantee at the SQLite constraint layer that duplicate settlement, duplicate debt repayment, or double wallet credit is impossible.

### 4.6 Read-Only Debt APIs (`backend/app/api/v1/debt.py`)
- **`GET /api/v1/debt`:** Strictly read-only (`Host` check only; `500 INTERNAL_ERROR` + error log if active `EntertainmentPolicy` missing/corrupted). Returns `outstanding_debt_seconds`, `active_extension_exposure_seconds`, `max_outstanding_debt_seconds`, `remaining_debt_capacity_seconds`, open `debt_lots` ordered oldest-first `(created_at ASC, id ASC)`, and UTC `as_of`.
- **`GET /api/v1/debt/transactions` (`Q4`):** Strictly read-only paginated union of `debt_lots` (`transaction_type = "grant"`, positive `+amount_seconds`) and `debt_repayment_allocations` joined to `focus_reward_settlements` (`transaction_type = "repay"`, negative `-seconds_repaid`), ordered newest-first (`created_at DESC, id DESC`), supporting `transaction_type: "grant" | "repay" | None`, `limit: 1..100`, `offset: >= 0`, omitting all `idempotency_key` fields.

---

## 5. Migration `0006` Strategy & Comprehensive Downgrade Safeguards

Create online-only `backend/migrations/versions/0006_debt_accounting_and_extensions.py` (`down_revision = "0005_wallet_fifo_and_lease_reservations"`, embedding `_FROZEN_INT32_MAX = 2147483647`):

1. **Online-only preflight (`upgrade()`):** Reject `--sql` offline generation (`RuntimeError`); verify `entertainment_session_leases` / `entertainment_lease_reports` partial unique indexes and ensure no historical lease already holds `entitlement_type = 'extension'`.
2. **Schema creation & evolution:**
   - Create `entertainment_policies`, `entertainment_extension_requests`, `extension_authorizations`, `debt_lots`, `focus_reward_settlements`, `debt_repayment_allocations` with all foreign keys (no cascade deletes on accounting/audit tables), bounds checks (`0..2147483647`), partial unique indexes (`uq_entertainment_policies_single_active`, `uq_ext_auth_single_active_per_session`), and unique constraints.
   - Batch-alter `entertainment_session_leases` to add nullable `extension_authorization_id` FK (`ck_entertainment_leases_entitlement_auth`) and preserve/re-verify `uq_entertainment_lease_single_unsettled`, `uq_entertainment_lease_res_idempotency`, and `uq_entertainment_lease_session_seq`.
   - Batch-alter `entertainment_lease_reports` to update `ck_lease_reports_outcome` and `ck_lease_reports_outcome_consistency` with `'settled_debt'` (`reported_active_seconds > 0 AND wallet_transaction_id IS NULL`).
   - Do **not** retroactively fabricate `focus_reward_settlements` rows for pre-`0006` `completed` focus sessions.
3. **Zero-Loss `downgrade()` Safety Refusal Guard:**
   - Reject `--sql` offline mode cleanly.
   - Count **every durable Stage 3.2 artifact** and refuse (`raise RuntimeError`) if **any** count `> 0`:
     - `entertainment_policies` rows
     - `entertainment_extension_requests` rows
     - `extension_authorizations` rows (whether `active`, `consumed`, `released`, OR `revoked`)
     - `debt_lots` rows
     - `focus_reward_settlements` rows (including `0/0/0/0/0` zero-gross settlements)
     - `debt_repayment_allocations` rows
     - `entertainment_session_leases` rows with `entitlement_type = 'extension'` OR `extension_authorization_id IS NOT NULL`
     - `entertainment_lease_reports` rows linked to extension leases OR with `settlement_outcome = 'settled_debt'` (protecting both `'settled_zero'` and `'settled_debt'` extension usage reports!)
   - Only a database containing zero Stage 3.2 policy/consent/lease/report/debt/settlement evidence may downgrade cleanly back to `0005`.

---

## 6. Concurrency, Idempotency & Failure-Mode Matrix

| Scenario | Mechanism / Guard | Outcome |
|---|---|---|
| Concurrent quote/confirm (`threading.Barrier(4)`) | `BEGIN IMMEDIATE` + `uq_ext_auth_single_active_per_session` + `uq_extension_authorizations_request` | Strictly 1 confirms within `3600s`; losers fail `409` or idempotently replay |
| Sequential partial extension reports on one `900s` auth | `BEGIN IMMEDIATE` + `uq_entertainment_lease_reports_lease` + `uq_debt_lots_lease_report` + `auth.consumed_seconds` check constraint | Each positive report creates 1 `DebtLot` and increments `consumed_seconds`; `'active'` stays open until cumulative `consumed == approved` or `release`/`revoke` |
| Replay of `0s` / `>0s` extension report after 7d cache deletion | Permanent `entertainment_lease_reports` (`UNIQUE (lease_id)`, `UNIQUE (idempotency_key)`) + `debt_lots` lookup | Returns original report/debt outcome (`replayed=True`); conflicting payload fails `409` |
| Wallet credit or policy change between quote & confirm | Re-verify `available == 0`, `reserved == 0`, no unsettled lease, `policy_id` & `reward_policy_id` match | Fails `409 EXTENSION_NOT_AVAILABLE` / `POLICY_CHANGED`; zero debt/exposure created |
| Gross reward exceeding `POSTGRES_INT32_MAX` | Check `raw_reward_seconds > POSTGRES_INT32_MAX` before settlement/wallet writes | Atomic rollback (`422 VALIDATION_ERROR`); never truncated or clamped |
| Retry of `complete` / `review` after 7d cache expires | Terminal `focus_session.status == 'completed'` + `uq_focus_reward_settlements_session` + `uq_wallet_tx_focus_session` | Fails `409 INVALID_STATE_TRANSITION`; zero double repayment or wallet credit |

---

## 7. Task Breakdown, Dependencies & Acceptance Criteria

| Task | Scope | Depends On | Acceptance Criteria |
|---|---|---|---|
| **T1** | Alembic `Migration 0006` + ORM models (`EntertainmentPolicy`, `EntertainmentExtensionRequest`, `ExtensionAuthorization`, `DebtLot`, `FocusRewardSettlement`, `DebtRepaymentAllocation`, lease/report updates) | Merged `0005` (`ebeda64`) | `upgrade head -> check -> downgrade -1 -> upgrade head -> check` passes; all 8 `downgrade()` refusal checks, partial-index verifications, and `CHECK` constraints pass |
| **T2** | `entertainment_policy_service` + `_lifespan` bootstrap (`Q1`) | T1 | Fresh DB seeds `900/3600/30`; invalid inactive/multi-active fails startup clearly; zero policy HTTP APIs exposed |
| **T3** | `debt_repository` + `debt_service` quotes, immutable confirms (`{}`), cumulative partial-auth accounting, trusted `utc_now()` extension lease/report primitives | T1, T2 | Enforces `0s` spendable/reserved wallet balance, `<= 900s`, `debt + exposure <= 3600s` (`Q2`/`Q3`), permanent report replay past 7d, partial `900s -> 18s / 882s` accounting, and zero debt on unused/`unsettled_missing` |
| **T4** | FIFO repayment + `focus_service._settle_completion_reward_in_tx` atomic integration + `POSTGRES_INT32_MAX` overflow rollback + `Q5` outcome response | T1, T3 | Oldest debt repaid first; `focus_sessions.reward_seconds_granted == wallet_granted_seconds`; overflow rolls back atomically with `422`; zero-gross creates `0/0/0/0/0` settlement |
| **T5** | Extension quote/confirm HTTP routes + strictly read-only `GET /api/v1/debt` & `GET /api/v1/debt/transactions` (`Q4`) | T3, T4 | Protected by `LocalhostSecurityMiddleware`; `GET` routes pass zero-write table-snapshot tests, signed `+`/`-` history, and omit `idempotency_key` |
| **T6** | Full Stage 3.2 unit, concurrency (`threading.Barrier`), migration, security & regression suite + doc closeout | T1–T5 | All new Stage 3.2 suites + full Milestone 1–3.1 regression pass locally (`0` failures); clean temp-DB Alembic checks and `pip check` pass |

---

## 8. Future Stage 3.2 Verification & Test Plan

- **Database & Migration `0006`:** Empty & populated `0005 -> 0006` preservation, `downgrade()` safety refusals for **every** Stage 3.2 artifact (policies, requests, active/consumed/released/revoked authorizations, extension leases, zero-use extension reports, positive debt reports, debt lots, settlements, repayment allocations), offline `--sql` rejection, partial-index integrity, and all DB `CHECK`/`UNIQUE` constraints.
- **Partial Authorization Accounting & Durable Reports:** Explicit multi-lease scenario (`900s` approved -> `30s` lease -> `18s` debt lot + `882s` remaining exposure -> `0s` report leaving `18s`/`882s` intact -> `release` marking `released_seconds=882` without mutating `approved_seconds=900` or creating extra debt, plus `revoked` with mandatory `revocation_reason`); fail-closed rejection without mutating counters or fabricating debt if `consumed_seconds != SUM(debt_lots.amount_seconds)` mismatch is detected; full `900s` consumption transitioning `active -> consumed` (`released_at IS NULL`) and permitting subsequent extension within `3600s`; `settled_zero` & `settled_debt` permanent replay surviving `DELETE FROM idempotency_records`; conflict `409` on mismatched payload/key; zero debt on `unsettled_missing` and late valid report settlement; `threading.Barrier(4)` concurrent lease/confirm serialization.
- **Quote/Confirm & Cap Semantics:** `300s` TTL expiration, resulting-debt repayment estimate, empty `{}` confirm body rejecting client overrides, policy drift (`RewardPolicy` or `EntertainmentPolicy` change -> `409`), newly earned wallet credits/reservations/unsettled leases invalidating confirm, `paused` session allowed without resuming or issuing a lease, `> 900s` and `> 3600s` rejected without truncation.
- **Focus Reward Settlement & Overflow:** `gross < debt`, multi-lot FIFO debt clearing (`(created_at ASC, id ASC)`) + partial wallet remainder + cap clamping across both `/complete` and `/review` (`adjust_and_complete`), zero-gross `0/0/0/0/0` settlement, `reward_seconds_granted == wallet_granted_seconds`, **reward integer overflow (`raw_reward_seconds > 2,147,483,647`) raising `422` and rolling back atomically with zero partial debt/wallet/session writes**, post-7d cache-expiry replay blocking double repayment/earning.
- **Read-Only Debt APIs & Security:** `GET /api/v1/debt` (oldest-first lots, exposure, remaining capacity) and `GET /api/v1/debt/transactions` (signed `+`/`-`, `"grant"`/`"repay"` filter, pagination, zero writes via full table snapshot), plus `LocalhostSecurityMiddleware` enforcement across all new endpoints.

---

## 9. Owner-Reviewed Design Decision Register (`Q1`–`Q5`)

> **Implementation Note (`Q2` clarification applied in T3 PR `#16`):** `quoted_productive_repayment_seconds` uses **resulting outstanding debt** (`outstanding_debt + requested_seconds`) while global debt-cap validation checks `projected_debt_and_exposure = outstanding_debt + active_exposure + requested_seconds <= max_outstanding_debt_seconds`. Permanent extension lease report replays preserve the immutable report and `DebtLot` identity/outcome while returning current authorization/ledger totals (`authorization_status`, `authorization_consumed_seconds`, `remaining_exposure_seconds`, `outstanding_debt_seconds`).

| ID | Topic | Owner-Reviewed Stage 3.2 Design Decision |
|---|---|---|
| **Q1** | **`EntertainmentPolicy` API Surface** | Keep `EntertainmentPolicy` database-backed (`entertainment_policies`, defaults `900s` / `3600s` / `30s`) and initialized idempotently through `_lifespan`. Do **not** expose `GET` or `PUT` policy endpoints in Stage 3.2. *(Implemented in T2 PR `#15`.)* |
| **Q2** | **Quote & Confirmation Semantics** | Validate `outstanding_debt + active_exposure + requested_seconds <= max_outstanding_debt_seconds` for the debt cap, and use **resulting outstanding debt** (`outstanding_debt + requested_seconds`) for `quoted_outstanding_debt_seconds` and `quoted_productive_repayment_seconds`; set quote TTL to **300 seconds**; snapshot both `EntertainmentPolicy` and `RewardPolicy` versions on the quote; confirmation accepts an **empty JSON body `{}`** confirming the exact immutable quote with zero client override of duration. *(Implemented in T3 PR `#16` & T5 PR `#18`.)* |
| **Q3** | **Allowed Session States for Extension** | Allow both `active` and `paused` non-terminal entertainment sessions for extension quotes and confirmations, subject to all zero-balance, zero-reservation, and zero-unsettled-lease checks. Confirmation creates authorization only and must **not** resume a paused session or issue a lease (Stage 3.3 owns session resume and lease issuance). *(Implemented in T3 PR `#16` & T5 PR `#18`.)* |
| **Q4** | **Debt Transaction History Representation** | Expose signed `amount_seconds` on `GET /api/v1/debt/transactions` (**positive `+` seconds** for `"grant"`, **negative `-` seconds** for `"repay"`) alongside explicit `transaction_type` (`"grant" | "repay"`) and immutable source foreign keys, mirroring wallet transaction history. *(Implemented in T5 PR `#18`.)* |
| **Q5** | **Focus Completion Outcome Schema** | Add `debt_repaid_seconds` and `remaining_outstanding_debt_seconds` to `FocusSessionRewardOutcomeResponse`. Preserve `raw_reward_seconds` as gross reward, `requested_reward_seconds` as post-debt wallet-requested remainder (`gross - debt_repaid`), `credited_seconds` as actual wallet credit, and `focus_sessions.reward_seconds_granted` strictly as actual wallet credit (`wallet_granted_seconds`). *(Implemented in T4 PR `#17`.)* |

---

## 10. Delivered Stage 3.2 Files (`T1`–`T6`)

- **New application & migration files:** `backend/app/models/debt.py`, `backend/app/repositories/debt_repository.py`, `backend/app/services/debt_service.py`, `backend/app/services/entertainment_policy_service.py`, `backend/app/schemas/debt.py`, `backend/app/api/v1/debt.py`, `backend/app/api/v1/extensions.py`, `backend/migrations/versions/0006_debt_accounting_and_extensions.py`
- **Modified application files:** `backend/app/models/__init__.py`, `backend/app/models/policy.py`, `backend/app/models/entertainment.py`, `backend/app/main.py`, `backend/app/api/v1/router.py`, `backend/app/schemas/focus.py`, `backend/app/services/focus_service.py`
- **New & updated test files:** `backend/tests/test_migration_0006.py`, `backend/tests/test_entertainment_policy.py`, `backend/tests/test_debt_extensions.py`, `backend/tests/test_focus_debt_settlement.py`, `backend/tests/test_debt_api.py`, plus historical Migration `0005`/DB updates in `backend/tests/test_database.py` and `backend/tests/test_lifespan_and_dependencies.py`.
