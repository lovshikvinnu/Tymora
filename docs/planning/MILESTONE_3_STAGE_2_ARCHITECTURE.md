# Tymora — Milestone 3 Stage 3.2 Architecture & Implementation Plan
# Debt Accounting, Explicit Extensions & Focus Reward Settlement (`FEAT-006` Foundation)

> **Status:** Proposed Architecture & Implementation Plan — **Pending Independent Review & Owner Authorization**  
> **Repository:** `lovshikvinnu/Tymora`  
> **Verified `main` Baseline:** `ebeda64d523b1c5700c0d8f4cf1680477d2cb8a5aebb6cacb9320f926e5c24b8` (`PR #12` Stage 3.1 merged)  
> **Authorization Boundary:** **Planning and documentation only.** No Stage 3.2 code, models, migrations, APIs, or tests have been implemented yet. Stage 3.3+ remains deferred and gated.

---

## 1. Objective, Verified Baseline & Strict Scope Boundary

Stage 3.2 implements the **explicit extension consent, non-expiring debt ledger, FIFO debt repayment at focus settlement, and read-only debt APIs** mandated by [ADR-012](../adr/ADR-012-explicit-extension-debt-accounting.md), [API_SPEC.md](../api/API_SPEC.md), and [DATABASE.md §5.2/§5.4/§5.6](../database/DATABASE.md), building directly on the merged Stage 3.1 baseline (`PR #12` @ `ebeda64d52`).

### Verified Baseline Findings From Merged Code (`main` @ `ebeda64d52`)

Inspecting the actual merged codebase confirms four critical implementation facts that shape Stage 3.2:

1. **`focus_service._settle_completion_reward_in_tx()`** (`backend/app/services/focus_service.py`) is the single shared reward-settlement helper invoked inside `BEGIN IMMEDIATE` by both `complete_focus_session()` and `review_focus_session(action="adjust_and_complete")`. Today it calls `reward_service.calculate_reward()` and passes `raw_reward_seconds` directly to `wallet_service.earn_credits_in_tx()`, then sets `focus_session.reward_seconds_granted = earn_result.credited_seconds`. Stage 3.2 inserts FIFO debt repayment between `reward_service.calculate_reward()` and `wallet_service.earn_credits_in_tx()` inside that exact atomic transaction.
2. **`EntertainmentSessionLease`** (`backend/app/models/entertainment.py`) already allows `entitlement_type IN ('wallet', 'extension')` and `status IN ('active', 'unsettled_missing', 'settled', 'cancelled')`, with `uq_entertainment_lease_single_unsettled` (`WHERE status IN ('active', 'unsettled_missing')`), `uq_entertainment_lease_session_seq`, and trusted server `utc_now()` clock resolution via `wallet_service._resolve_trusted_lease_issuance_time()`. However, `extension_authorization_id` FK was intentionally deferred from `0005`.
3. **`EntertainmentLeaseReport`** (`0005_wallet_fifo_and_lease_reservations.py` & `backend/app/models/entertainment.py`) currently enforces:
   - `ck_lease_reports_outcome`: `settlement_outcome IN ('settled_spend', 'settled_zero')`
   - `ck_lease_reports_outcome_consistency`: `reported_active_seconds > 0` requires `wallet_transaction_id IS NOT NULL`.
   Because an accepted positive extension lease report creates a `DebtLot` and **never** a `WalletTransaction` (`wallet_transaction_id IS NULL`), Migration `0006` MUST update those two constraints on `entertainment_lease_reports` to permit `settlement_outcome = 'settled_debt'` with `reported_active_seconds > 0 AND wallet_transaction_id IS NULL`.
4. **No GitHub Actions CI is configured;** `262` backend tests passed locally on Stage 3.1 (`PR #12`).

### Strict In-Scope vs. Deferred Boundaries

| In Scope (Stage 3.2) | Explicitly Deferred (Stages 3.3–3.5) |
|---|---|
| `EntertainmentPolicy` model, lifespan default bootstrap (`900s` / `3600s` / `30s`) | Controlled entertainment HTTP lifecycle (`/entertainment-sessions`, `/pause`, `/resume`, `/stop`) *(Stage 3.3)* |
| `POST /api/v1/extension-requests` & `POST /api/v1/extension-requests/{request_id}/confirm` | Agent lease HTTP routes (`/agent/leases/renew`, `/agent/leases/{lease_id}/report`) *(Stage 3.3)* |
| `ExtensionAuthorization` + `DebtLot` + `DebtRepaymentAllocation` + `FocusRewardSettlement` persistence | Device enrollment, revocation, and app targets (`enforcement_devices`, `/agent/enrollments`, `/devices/{id}/revoke`) *(Stage 3.3–3.4)* |
| Internal service-only extension lease issuance & settlement primitives (mirroring Stage 3.1's `reserve_credits_for_lease` pattern) | Audited missing-report recovery endpoints for `unsettled_missing` leases *(Stage 3.3)* |
| Atomic focus settlement (FIFO debt repayment -> wallet remainder -> cap) in `focus_service` | Windows desktop-app enforcement agent binary *(Stage 3.4)* |
| Read-only `GET /api/v1/debt` & `GET /api/v1/debt/transactions` | Web dashboard React UI (`dashboard/`) *(Stage 3.5)* |
| Alembic `Migration 0006` + `FocusSessionRewardOutcomeResponse` additive settlement fields | `PUT /api/v1/entertainment-policy` HTTP route (unless owner requests in Stage 3.2 — see §9 Question 1) |

---

## 2. Critical Invariants (Non-Negotiable)

1. **Separate accounting domains:** Debt is stored solely in `debt_lots` and `debt_repayment_allocations`; it never writes negative `wallet_transactions` rows or permits a negative wallet balance.
2. **Explicit confirmation & actual use only:** Quotes create zero exposure and zero debt. Unused authorized extension seconds reserve debt capacity (`exposure`) while active and create zero debt when released. Late stops, `unsettled_missing` lease reports, agent delays, or backend outages never create debt.
3. **Hard numerical limits:** Default `max_extension_seconds = 900` (per authorization) and `max_outstanding_debt_seconds = 3600` (aggregate `outstanding_debt + active_unconsumed_exposure + newly_approved <= 3600`). Over-limit requests are **rejected** (`409` or `422`), never silently truncated.
4. **Debt permanence:** Debt has no expiry (`expires_at` does not exist on `debt_lots`), and debt repayments are never reversed by 48-hour credit-lot expiry.
5. **Focus settlement ordering:** `gross_reward = calculate_reward(...)` -> FIFO debt repayment (`min(gross_reward, outstanding_debt)`) -> wallet earn (`wallet_requested = gross_reward - debt_repaid`) -> existing `S + A + O_unreserved` wallet cap clamping. `focus_sessions.reward_seconds_granted` **continues to equal actual wallet credit granted (`wallet_granted_seconds`)**.
6. **Zero-gross completions & retries:** Zero-gross reward completions create a `0/0/0/0/0` `FocusRewardSettlement` row, zero `DebtRepaymentAllocation` rows, and zero `WalletTransaction` / `CreditLot` rows; terminal `completed` state + `UNIQUE (focus_session_id)` prevent duplicate repayment or double credit after 7-day idempotency cache pruning.
7. **Atomicity & strict read-only GETs:** All mutations execute under `BEGIN IMMEDIATE`; repositories flush only and never commit; GET routes perform zero writes, zero expiry materialization, and zero cache pruning.
8. **No client-controlled debt creation:** No public HTTP route or parameter may directly create a `DebtLot` or supply a backdated timestamp.

---

## 3. Resolving the Stage 3.2 vs. Stage 3.3 Sequencing Question

**The Dependency:** `ADR-012` dictates that a `DebtLot` can only be created from an accepted positive usage report on an explicitly confirmed extension lease (`debt_lots.lease_report_id` FK UNIQUE + `debt_lots.extension_authorization_id` FK). However, the entertainment session lifecycle endpoints and `/api/v1/agent/leases/*` HTTP endpoints belong to **Stage 3.3**.

**Solution (Consistent with Stage 3.1's Approved Pattern):**
In Stage 3.1, wallet spending faced the same boundary: FIFO `WalletTransaction(spend)` rows needed to tie to `entertainment_session_leases` and `entertainment_lease_reports` before Stage 3.3 HTTP routes existed. Stage 3.1 solved this cleanly by creating the lease/report tables and **internal service-layer primitives** (`reserve_credits_for_lease[_in_tx]`, `settle_lease_reservation[_in_tx]`, `mark_lease_unsettled_missing[_in_tx]`) without exposing HTTP routes or shortcuts.

Stage 3.2 follows the identical discipline:
1. **`Migration 0006`** extends `entertainment_session_leases` with nullable `extension_authorization_id` FK (`ck_entertainment_leases_entitlement_auth_consistency`) and updates `entertainment_lease_reports` to support `settlement_outcome = 'settled_debt'` (`wallet_transaction_id IS NULL`).
2. **Stage 3.2 service primitives (`debt_service`):**
   - `issue_extension_lease[_in_tx](...)`: Validates active `EntertainmentSession`, active `EntertainmentPolicy`, `requested_seconds <= policy.max_lease_seconds` (default `30s`), single unsettled lease per session, active `ExtensionAuthorization` with remaining exposure `>= requested_seconds`, and zero spendable/reserved wallet credit (`available_balance_seconds == 0` and no `'wallet'` active reservations — wait: see §9 Question 3 on policy order); issues `EntertainmentSessionLease(entitlement_type='extension', extension_authorization_id=auth.id)` using the **trusted server UTC clock** (`_resolve_trusted_lease_issuance_time()`, no caller-supplied timestamp).
   - `settle_extension_lease_report[_in_tx](...)`: Validates idempotency key and lease status (`active` or `unsettled_missing`), `0 <= reported_active_seconds <= lease.authorized_seconds`, creates durable `EntertainmentLeaseReport` (`'settled_zero'` for `0s`, `'settled_debt'` for `> 0s` with `wallet_transaction_id=None`), creates **one `DebtLot`** (`amount_seconds=reported_active_seconds`) iff `reported_active_seconds > 0`, transitions `ExtensionAuthorization.status` from `'active'` to `'consumed'` iff cumulative debt lots equal `auth.approved_seconds`, and marks the lease `'settled'`.
   - `release_extension_authorization_in_tx(...)`: Internal Stage 3.2/3.3 primitive called when an entertainment session stops cleanly in Stage 3.3 (`'active' -> 'released'`, setting `released_at`), releasing unused exposure with **zero** debt created.
   - `mark_lease_unsettled_missing` (already in `wallet_service.py` for any `'active'` lease) leaves extension leases `'unsettled_missing'` with exposure still locked and **zero** debt created, allowing late valid report settlement via `settle_extension_lease_report[_in_tx]`.
3. **Why this avoids Stage 3.3 duplication & unsafe shortcuts:**
   - Zero Stage 3.3 entertainment HTTP routes (`start`, `pause`, `resume`, `stop`) or `/api/v1/agent/*` routes are added.
   - Zero `POST /api/v1/debt` or direct "grant debt" endpoint exists; the **only** code path in the entire backend that instantiates `DebtLot` is `settle_extension_lease_report_in_tx` backed by an `EntertainmentLeaseReport(settlement_outcome='settled_debt')` and `EntertainmentSessionLease(entitlement_type='extension')` and `ExtensionAuthorization`.
   - Stage 3.3 simply wires `/entertainment-sessions/*` and `/agent/leases/*` authentication + device binding onto these already-tested Stage 3.1 + Stage 3.2 primitives.

---

## 4. Detailed Component Design

### 4.1 Versioned Entertainment Policy (`backend/app/models/policy.py`, `entertainment_policy_service.py`)

Model **`EntertainmentPolicy`** (`entertainment_policies`):
- `id: Uuid` PK (`new_uuid`)
- `max_extension_seconds: Integer` (`>= 1`, `<= POSTGRES_INT32_MAX`, default `900`)
- `max_outstanding_debt_seconds: Integer` (`>= 1`, `<= POSTGRES_INT32_MAX`, default `3600`; plus `CheckConstraint("max_outstanding_debt_seconds >= max_extension_seconds")`)
- `max_lease_seconds: Integer` (`>= 1`, `<= POSTGRES_INT32_MAX`, default `30`)
- `is_active: Boolean` (default `True`, partial unique index `uq_entertainment_policies_single_active` `WHERE is_active = 1`)
- `created_at: DateTime(timezone=True)`

**Lifespan integration (`backend/app/main.py`):**
Inside `_lifespan`, immediately after `initialize_default_policy(engine)` and before `recover_interrupted_focus_sessions(engine)`, call `entertainment_policy_service.initialize_default_policy(engine)` inside `BEGIN IMMEDIATE` (idempotent default creation `900/3600/30`; raises clear `InternalError` / fail-fast on inactive-only or multiple active rows, matching Stage 2 `RewardPolicy` discipline). Note: tests constructing test DBs without lifespan must either call `initialize_default_entertainment_policy(engine)` or boot via `TestClient(create_app(...))`, keeping test isolation deterministic.

### 4.2 Extension Quote & Confirmation Rules

#### Step 1 — Quote: `POST /api/v1/extension-requests` (`201 Created`)
- **Middleware & Headers:** `LocalhostSecurityMiddleware` (`X-Tymora-Request`), `Idempotency-Key` required (`UUIDv4 <= 64` chars, cached 7 days under `OP_EXTENSION_REQUEST`).
- **Payload (`extra="forbid"`):** `entertainment_session_id: UUIDv4`, `requested_seconds: StrictInt` (`>= 1`, `<= POSTGRES_INT32_MAX`).
- **Pre-transaction / DB checks inside `BEGIN IMMEDIATE`:**
  1. Look up 7-day idempotency cache (`lookup_cached_response` with `prune_expired=True`).
  2. Resolve single active `EntertainmentPolicy` & single active `RewardPolicy` (`500 INTERNAL_ERROR` if missing/corrupted).
  3. Materialize overdue unreserved wallet lots (`wallet_service.materialize_expired_lots(session, now_utc=resolved_now)`).
  4. Verify `entertainment_session` exists (`404 ENTERTAINMENT_SESSION_NOT_FOUND`) and `status IN ('active', 'paused')` (`409 INVALID_STATE_TRANSITION` if `completed`).
  5. Verify **zero unsettled leases** (`get_unsettled_lease_for_session` is `None`; else `409 LEASE_UNRECONCILED`), **zero spendable wallet credit** (`available_balance_seconds == 0`), and **zero active reservations** (`reserved_balance_seconds == 0`; else `409 EXTENSION_NOT_AVAILABLE`).
  6. Verify **no `'active'` unconsumed `ExtensionAuthorization`** exists for the session (`409 EXTENSION_NOT_AVAILABLE` / `INVALID_STATE_TRANSITION`: active authorization must be consumed or released first).
  7. Check `requested_seconds <= entertainment_policy.max_extension_seconds` (`900s` default) -> reject (`409 DEBT_LIMIT_EXCEEDED` with `max_extension_seconds`, never shorten).
  8. Compute `outstanding_debt = SUM(debt_lots) - SUM(repayments)` and `active_exposure = SUM(approved - used for active auths)`. Check `outstanding_debt + active_exposure + requested_seconds <= entertainment_policy.max_outstanding_debt_seconds` (`3600s` default) -> reject (`409 DEBT_LIMIT_EXCEEDED` with current debt, exposure, and remaining headroom `max(0, cap - debt - exposure)`, never shorten).
  9. Compute `quoted_outstanding_debt_seconds = outstanding_debt + requested_seconds` and `quoted_productive_repayment_seconds` using exact integer ceiling math under active `RewardPolicy` (`ceil_div(requested_seconds * den, num)` / resulting debt — see §9 Question 2!).
  10. Insert `EntertainmentExtensionRequest` (`expires_at = resolved_now + timedelta(seconds=DEFAULT_QUOTE_TTL_SECONDS)` e.g. `300s`) and cache `201 Created` in `idempotency_records`.

#### Step 2 — Confirm: `POST /api/v1/extension-requests/{request_id}/confirm` (`201 Created` or `200 OK`)
- **Middleware & Headers:** `LocalhostSecurityMiddleware` (`X-Tymora-Request`), `Idempotency-Key` required (`UUIDv4 <= 64` chars).
- **Payload (`extra="forbid"`, optional confirmation verification):** Empty `{}` or explicit `{"confirmed_seconds": int}` matching `request.requested_seconds` (see §9 Question 2).
- **Atomic transaction inside `BEGIN IMMEDIATE`:**
  1. Check permanent idempotency FIRST via `ExtensionAuthorization` (`uq_extension_authorizations_idempotency` and `uq_extension_authorizations_request`):
     - Same `request_id` + same `idempotency_key` -> replay persisted `ExtensionAuthorization` (`replayed=True`) even after 7-day cache pruning!
     - Same `request_id` + different `idempotency_key` -> `409 INVALID_STATE_TRANSITION` ("Extension quote already confirmed").
     - Same `idempotency_key` + different `request_id` -> `409 IDEMPOTENCY_KEY_CONFLICT`.
  2. Look up `EntertainmentExtensionRequest` (`404 EXTENSION_REQUEST_NOT_FOUND`).
  3. Validate `resolved_now < coerce_utc(ext_req.expires_at)` (reject expired quote with `409 INVALID_STATE_TRANSITION` / `EXTENSION_QUOTE_EXPIRED`).
  4. Resolve active `EntertainmentPolicy` & `RewardPolicy`: require `ext_req.policy_id == active_ent_policy.id` and `ext_req.reward_policy_id == active_reward_policy.id` (reject policy drift with `409 POLICY_CHANGED` / `INVALID_STATE_TRANSITION`).
  5. Re-run `materialize_expired_lots`, verify parent `EntertainmentSession` still `'active'`/`'paused'`, zero unsettled leases, `available_balance_seconds == 0`, `reserved_balance_seconds == 0`, zero active unconsumed `ExtensionAuthorization` on the session, and `outstanding_debt + active_exposure + ext_req.requested_seconds <= active_ent_policy.max_outstanding_debt_seconds`.
  6. Insert immutable `ExtensionAuthorization(request_id=ext_req.id, entertainment_session_id=ext_req.entertainment_session_id, policy_id=active_ent_policy.id, approved_seconds=ext_req.requested_seconds, status="active", idempotency_key=normalized_key, confirmed_at=resolved_now, created_at=resolved_now)` and flush (`IntegrityError` on `uq_ext_auth_*` selectively translated to `409`).

### 4.3 Debt Lots, FIFO Repayment & Focus Reward Settlement Integration

#### Models (`backend/app/models/debt.py`)
1. **`DebtLot` (`debt_lots`):**
   - `id: Uuid` PK
   - `extension_authorization_id: Uuid` FK -> `extension_authorizations.id` (NOT NULL)
   - `lease_report_id: Uuid` FK -> `entertainment_lease_reports.id` (NOT NULL, UNIQUE `uq_debt_lots_lease_report`)
   - `amount_seconds: Integer` (`> 0 AND <= POSTGRES_INT32_MAX`)
   - `created_at: DateTime(timezone=True)` (index `ix_debt_lots_fifo` on `(created_at, id)`)
2. **`FocusRewardSettlement` (`focus_reward_settlements`):**
   - `id: Uuid` PK
   - `focus_session_id: Uuid` FK -> `focus_sessions.id` (NOT NULL, UNIQUE `uq_focus_reward_settlements_session`)
   - `gross_reward_seconds: Integer` (`>= 0 AND <= POSTGRES_INT32_MAX`)
   - `debt_repaid_seconds: Integer` (`>= 0 AND <= POSTGRES_INT32_MAX`)
   - `wallet_requested_seconds: Integer` (`>= 0 AND <= POSTGRES_INT32_MAX`)
   - `wallet_granted_seconds: Integer` (`>= 0 AND <= POSTGRES_INT32_MAX`)
   - `cap_forfeited_seconds: Integer` (`>= 0 AND <= POSTGRES_INT32_MAX`)
   - `created_at: DateTime(timezone=True)`
   - `CheckConstraint("gross_reward_seconds = debt_repaid_seconds + wallet_requested_seconds", name="ck_focus_settlement_gross_split")`
   - `CheckConstraint("wallet_requested_seconds = wallet_granted_seconds + cap_forfeited_seconds", name="ck_focus_settlement_wallet_split")`
3. **`DebtRepaymentAllocation` (`debt_repayment_allocations`):**
   - `id: Uuid` PK
   - `settlement_id: Uuid` FK -> `focus_reward_settlements.id` (NOT NULL)
   - `debt_lot_id: Uuid` FK -> `debt_lots.id` (NOT NULL, index `ix_debt_repayment_allocations_lot`)
   - `seconds_repaid: Integer` (`> 0 AND <= POSTGRES_INT32_MAX`)
   - `created_at: DateTime(timezone=True)` (index `ix_debt_repayment_allocations_created_at`)
   - `UniqueConstraint("settlement_id", "debt_lot_id", name="uq_debt_repayment_settlement_lot")`

#### Atomic Focus Settlement Sequence (`focus_service._settle_completion_reward_in_tx`)
Inside the single `BEGIN IMMEDIATE` transaction of `POST /api/v1/sessions/{id}/complete` or `POST /api/v1/sessions/{id}/review` (`adjust_and_complete`):
1. Guard against duplicate settlement via `debt_repository.get_settlement_by_focus_session(session, focus_session.id)` (defense-in-depth alongside 7-day idempotency cache and `focus_session.status != 'completed'` check).
2. Calculate `reward_calc = reward_service.calculate_reward(active_seconds, rules)`. Guard upper bound (`if reward_calc.raw_reward_seconds > POSTGRES_INT32_MAX: raise ValidationError(...)` — prevents overflow in `focus_reward_settlements` when extreme policy ratios amplify valid focus seconds!).
3. Run FIFO debt repayment calculation via `debt_service.allocate_fifo_repayment_plan_in_tx(session, gross_reward_seconds=reward_calc.raw_reward_seconds)`:
   - Queries `debt_lots` left-joined/aggregated with `debt_repayment_allocations`, filtered to `remaining = amount_seconds - repaid > 0`, ordered `(DebtLot.created_at.asc(), DebtLot.id.asc())`.
   - Consumes `take = min(remaining_gross, lot_remaining)` across lots until `remaining_gross == 0` or lots are exhausted.
   - Produces `debt_repaid_seconds` (`<= gross_reward_seconds`), `allocations: list[tuple[UUID, int]]`, and `wallet_requested_seconds = gross_reward_seconds - debt_repaid_seconds`.
4. Call `wallet_service.earn_credits_in_tx(session, focus_session_id=focus_session.id, policy_id=assigned_policy.id, requested_reward_seconds=wallet_requested_seconds, idempotency_key=idempotency_key, description=description, now_utc=resolved_now)`:
   - Executes `materialize_expired_lots(session, now_utc=resolved_now)` and applies `S + A + O_unreserved` cap headroom against `wallet_requested_seconds`.
   - If `wallet_requested_seconds == 0` (either `gross == 0` or 100% consumed by debt), inserts **zero** `wallet_transactions` and **zero** `credit_lots` (`credited_seconds = 0`, `forfeited_seconds = 0`).
5. Insert `FocusRewardSettlement` with `(gross_reward_seconds, debt_repaid_seconds, wallet_requested_seconds, wallet_granted_seconds=earn_result.credited_seconds, cap_forfeited_seconds=earn_result.forfeited_seconds or 0)` and `session.flush()`.
6. Insert all `DebtRepaymentAllocation` rows linked to `settlement.id` and flush.
7. Finalize `focus_session.status = "completed"`, `paused_at = None`, `ended_at = resolved_now`, **`focus_session.reward_seconds_granted = earn_result.credited_seconds`**, `updated_at = resolved_now`, flush, and store 7-day idempotency cache.

### 4.4 Read-Only Debt APIs (`backend/app/api/v1/debt.py`)

1. **`GET /api/v1/debt`** (`200 OK`, strictly read-only, `Host` check only):
   - Reads active `EntertainmentPolicy` (`500 INTERNAL_ERROR` + error log if 0 or >1 active policies exist).
   - Queries open `debt_lots` (where `remaining_seconds > 0`) ordered oldest-first `(created_at ASC, id ASC)`, sums `outstanding_debt_seconds` and `active_extension_exposure_seconds`, computes `remaining_debt_capacity_seconds = max(0, policy.max_outstanding_debt_seconds - outstanding - exposure)`, and returns `{outstanding_debt_seconds, active_extension_exposure_seconds, max_outstanding_debt_seconds, remaining_debt_capacity_seconds, debt_lots: [...], as_of}`.
2. **`GET /api/v1/debt/transactions`** (`200 OK`, strictly read-only paginated ledger history):
   - Query params: optional `transaction_type` (`"grant" | "repay"`), `limit` (`1..100`, default `20`), `offset` (`>= 0`, default `0`).
   - Queries a deterministic SQL `UNION ALL` (or combined view sorted `created_at DESC, id DESC`) of `debt_lots` (`"grant"`, positive `amount_seconds`, `extension_authorization_id`, `lease_report_id`) and `debt_repayment_allocations` joined with `focus_reward_settlements` (`"repay"`, `-seconds_repaid` or positive `seconds_repaid` — see §9 Question 4! `settlement_id`, `focus_session_id`, `debt_lot_id`).
   - Never mutates any table, never exposes `idempotency_key`, and omits lease-creation actions completely.

---

## 5. Migration `0006` Strategy, Integrity Guards & Downgrade Safety

Create self-contained online-only `backend/migrations/versions/0006_debt_accounting_and_extensions.py` (`down_revision = "0005_wallet_fifo_and_lease_reservations"`, embedding `_FROZEN_INT32_MAX = 2147483647`):

1. **Online-only preflight (`upgrade()`):**
   - Reject `context.is_offline_mode()` with a clear `RuntimeError` (`--sql` unsupported).
   - Re-verify `entertainment_session_leases` and `entertainment_lease_reports` pre-existing indexes (`uq_entertainment_lease_single_unsettled`, `uq_entertainment_lease_res_idempotency`, `uq_entertainment_lease_session_seq`) and `wallet_transactions` invariants cleanly before mutating DDL.
   - Verify no historical `entertainment_session_leases` has `entitlement_type = 'extension'` already (since `extension_authorization_id` FK cannot exist yet — fail loudly if corrupted).
2. **DDL Additions & Evolutions:**
   - Create tables: `entertainment_policies`, `entertainment_extension_requests`, `extension_authorizations`, `debt_lots`, `focus_reward_settlements`, `debt_repayment_allocations` with all `CheckConstraint`, `ForeignKeyConstraint` (no cascading deletes on audit/accounting tables), `UniqueConstraint`, and partial unique indexes (`uq_entertainment_policies_single_active`, `uq_ext_auth_single_active_per_session`).
   - Batch-alter `entertainment_session_leases`: add nullable `extension_authorization_id` (`ForeignKey` -> `extension_authorizations.id`), add `CheckConstraint("(entitlement_type = 'wallet' AND extension_authorization_id IS NULL) OR (entitlement_type = 'extension' AND extension_authorization_id IS NOT NULL)", name="ck_entertainment_leases_entitlement_auth")`, and restore/verify `uq_entertainment_lease_single_unsettled` & `uq_entertainment_lease_res_idempotency` (using Stage 3.1 PR #12 strict table/unique/column-order/`WHERE`-predicate inspection!).
   - Batch-alter `entertainment_lease_reports`: update `ck_lease_reports_outcome` (`IN ('settled_spend', 'settled_zero', 'settled_debt')`) and `ck_lease_reports_outcome_consistency` to allow `settled_debt` (`reported_active_seconds > 0 AND wallet_transaction_id IS NULL`).
   - Historical `focus_sessions` (`completed` prior to `0006`) remain untouched without fabricating `focus_reward_settlements` rows.
3. **Non-Destructive `downgrade()` Guard:**
   - Reject `--sql` offline mode cleanly.
   - Check counts across: `entertainment_policies`, `entertainment_extension_requests`, `extension_authorizations`, `debt_lots`, `focus_reward_settlements`, `debt_repayment_allocations`, `entertainment_session_leases WHERE extension_authorization_id IS NOT NULL`, `entertainment_lease_reports WHERE settlement_outcome = 'settled_debt'`.
   - If **any** count `> 0`, raise `RuntimeError` refusing destructive downgrade without mutating anything. Only clean/empty `0006` schemas downgrade back to `0005`.

---

## 6. Concurrency, Idempotency & Failure-Mode Matrix

| Scenario | Mechanism / Guard | Outcome |
|---|---|---|
| Concurrent quote/confirm race (`threading.Barrier(4)`) | `BEGIN IMMEDIATE` + `uq_ext_auth_single_active_per_session` + `uq_extension_authorizations_request` | Strictly 1 succeeds within cap; losers fail with `409 DEBT_LIMIT_EXCEEDED` or replay (`same idempotency_key`) / `409 INVALID_STATE_TRANSITION` |
| Concurrent extension confirm against nearly full debt cap | `BEGIN IMMEDIATE` sums `debt_lots - repayments + active_exposure` atomically | Never exceeds `max_outstanding_debt_seconds` (`3600`) |
| Wallet credit earned between quote & confirm | Confirm re-checks `available_balance_seconds == 0` & `reserved_balance_seconds == 0` inside `BEGIN IMMEDIATE` | Fails with `409 EXTENSION_NOT_AVAILABLE`; quote remains unconfirmed and zero debt/exposure created |
| Reward policy updated between quote & confirm | Confirm checks `ext_req.policy_id == active_ent_policy.id` & `reward_policy_id == active_reward_policy.id` | Fails with `409` requiring fresh quote under new rate/limits |
| Retry of `complete` / `review` after 7d cache expires | `focus_session.status == 'completed'` + `uq_focus_reward_settlements_session` + `uq_wallet_tx_focus_session` | Fails with `409 INVALID_STATE_TRANSITION`; never repays debt twice or grants double wallet credit |
| Unhandled DB error mid-focus completion | Single `BEGIN IMMEDIATE` rollback across `focus_sessions`, `focus_reward_settlements`, `debt_repayment_allocations`, `wallet_transactions`, `credit_lots`, `idempotency_records` | Zero partial commits; debt and wallet balances unchanged |
| Late/missing extension lease report (`unsettled_missing`) | Missing transition preserves authorization exposure and creates **no `DebtLot`**; blocks further leases | Zero debt from missing reports; late valid report can still settle and grant debt for actual used seconds |

---

## 7. Stage 3.2 Task Breakdown, Dependencies & Acceptance Criteria

| Task | Scope | Depends On | Acceptance Criteria |
|---|---|---|---|
| **T1** | Alembic Migration `0006` + ORM models (`EntertainmentPolicy`, `EntertainmentExtensionRequest`, `ExtensionAuthorization`, `DebtLot`, `FocusRewardSettlement`, `DebtRepaymentAllocation`, lease/report FKs & checks) | Merged `0005` (`ebeda64`) | `upgrade head -> check -> downgrade -1 -> upgrade head -> check` passes on empty & populated `0005` DBs; all `downgrade()` safety guards and mismatched-index checks pass |
| **T2** | `entertainment_policy_service` + `_lifespan` bootstrap | T1 | Fresh DB boots default `900/3600/30` policy inside `BEGIN IMMEDIATE`; custom active preserved; corrupted inactive/multi-active fails startup clearly |
| **T3** | `debt_repository` + `debt_service` extension quotes, immutable confirmations, exposure calculation, lease issuance/settlement primitives | T1, T2 | Enforces zero spendable/reserved wallet credit, `<= 900` & `debt + exposure <= 3600` (no clamping), policy/TTL matching, permanent confirmation idempotency, trusted `utc_now()` extension lease issuance, `'settled_debt'` vs `'settled_zero'` reports, `auth.status -> 'consumed'`/`'released'`, and zero debt on unused/missing reports |
| **T4** | FIFO debt repayment + `focus_service._settle_completion_reward_in_tx` atomic integration + `FocusSessionRewardOutcomeResponse` update | T1, T3 | Oldest debt (`created_at ASC, id ASC`) repaid before wallet remainder & cap; `focus_sessions.reward_seconds_granted == wallet_granted_seconds`; zero-gross creates `0/0/0/0/0` settlement and 0 allocations/txs; partial-debt split credits remainder to wallet atomically |
| **T5** | Extension quote/confirm HTTP routes + strictly read-only `GET /api/v1/debt` & `GET /api/v1/debt/transactions` + router registration | T3, T4 | Protected by `LocalhostSecurityMiddleware` (`X-Tymora-Request` on mutations; `Idempotency-Key` enforced); `GET` routes pass DB table-snapshot zero-write guarantees and omit `idempotency_key`; return `500 INTERNAL_ERROR` on missing active `EntertainmentPolicy` |
| **T6** | Full Stage 3.2 unit, integration, concurrency (`threading.Barrier`), migration, security & Milestone 2 regression suite + doc closeout | T1–T5 | All new Stage 3.2 suites + full Milestone 1–3.1 regression (`262+` existing tests) pass locally (`0` failures); clean temp-DB Alembic checks and `pip check` pass |

---

## 8. Test Requirements & Planned Verification Matrix

- **Policy & Migration `0006` Tests (`test_database.py` / `test_debt_extensions.py`):**
  - Fresh upgrade, `alembic check`, populated `0005 -> 0006` preservation (historical focus sessions, wallet transactions, active/resolved reservations, wallet lease reports), clean downgrade, downgrade refusal on every Stage 3.2 record type, partial-index integrity across rebuilds, offline `--sql` rejection, and all DB `CHECK` constraints (`gross = debt_repaid + wallet_requested`, `wallet_requested = granted + forfeited`, `settled_debt` vs `settled_zero`, `entitlement_type <-> extension_authorization_id`).
- **Extension Quote & Confirm Tests:**
  - Quote rejected (`409`) when `available_balance_seconds > 0`, when active wallet reservation / `unsettled_missing` lease exists, when another `'active'` extension authorization has unconsumed seconds, when `requested_seconds > 900` (never clamped), or when `debt + exposure + requested > 3600` (never clamped).
  - Quote accepted across exact `900s` and exact `3600s` boundary; confirm fails on expired quote (`expires_at <= now`), changed `EntertainmentPolicy` or `RewardPolicy`, newly earned wallet credit between quote & confirm, and wrong `Idempotency-Key` (`409`).
  - Permanent confirm idempotency surviving 7-day `idempotency_records` deletion; `threading.Barrier(4)` concurrent confirmations enforcing single `'active'` authorization and strict `3600s` exposure cap.
- **Debt Lot Creation & Lease Settlement Primitives:**
  - Extension lease rejects backdated `issued_at`, rejects duration `> max_lease_seconds` or `> remaining_exposure`, honors single unsettled lease per session, and transitions `'active' -> 'consumed'` cleanly when full `approved_seconds` becomes debt lots (allowing a 2nd extension in the same session within `3600s`).
  - `0s` report -> `'settled_zero'`, zero `DebtLot`s; partial use (e.g., `18s` of `30s`) -> `DebtLot(18s)`, `12s` exposure untouched until session stop/`release`; `unsettled_missing` -> blocks new leases, creates **zero** debt, settles cleanly on valid late report.
- **Focus Reward Settlement & Wallet Remainder Integration:**
  - `gross < debt` (all gross repays oldest debt FIFO; `wallet_requested = 0`; `reward_seconds_granted = 0`; zero `wallet_transactions`/`credit_lots`; overdue wallet lots still expire via `materialize_expired_lots`).
  - `gross > debt` clearing multiple `debt_lots` FIFO (`(created_at ASC, id ASC)` tie-breaking) and forwarding exact remainder to `earn_credits_in_tx` under `S + A + O_unreserved` wallet cap (`reward_seconds_granted == credited_seconds`, `forfeited_seconds` persisted on `focus_reward_settlements`).
  - Works identically via BOTH `POST /api/v1/sessions/{id}/complete` AND `POST /api/v1/sessions/{id}/review` (`adjust_and_complete`), plus zero-gross completions (`0/0/0/0/0` settlement) and `discard_session`/`cancel` (zero settlement row).
  - Expiry of later wallet credit lots never reverses debt repayment; retries after 7d cache pruning fail `409 INVALID_STATE_TRANSITION` without double repayment or double wallet credit; atomic rollback leaves zero partial rows.
- **Read-Only Debt APIs & Security:**
  - `GET /api/v1/debt` (oldest-first open lots, `outstanding_debt_seconds`, `active_extension_exposure_seconds`, `remaining_debt_capacity_seconds`), `GET /api/v1/debt/transactions` (pagination, `"grant" | "repay"` filtering, newest-first ordering, no `idempotency_key` leak, zero DB writes via full table snapshot).
  - `LocalhostSecurityMiddleware` enforcement (`Host`, `Origin`, `Sec-Fetch-Site`, `X-Tymora-Request`) across `/api/v1/extension-requests*` and `/api/v1/debt*`.

---

## 9. Unresolved Architecture Questions Requiring Owner Decision

Before authorizing Stage 3.2 implementation, please confirm the following **5 design decisions**:

1. **Q1 — `EntertainmentPolicy` HTTP configuration APIs (`GET`/`PUT`) vs. DB/lifespan bootstrap only:**
   - `API_SPEC.md` currently defines `/api/v1/policy` for `RewardPolicy` only and does not list `/api/v1/entertainment-policy`.
   - *Recommendation:* Keep `EntertainmentPolicy` versioned at DB/service + `_lifespan` bootstrap (`900/3600/30`) in Stage 3.2 (matching Stage 2's bootstrap of `RewardPolicy` before Stage 4 added policy APIs), or add `GET`/`PUT /api/v1/entertainment-policy` only if explicitly authorized.
2. **Q2 — Quote repayment calculation basis (`requested_seconds` vs. `resulting_outstanding_debt_seconds`) & `min_earning_interval_seconds`:**
   - Should `quoted_productive_repayment_seconds` measure productive focus time required for the **incremental extension** (`requested_seconds`) or **total resulting debt** (`current_outstanding_debt + active_exposure + requested_seconds`), and should it return raw `ceil_div(debt_secs * den, num)` or clamp up to `max(min_earning_interval_seconds, ceil_div(...))` (plus confirm default quote TTL = `300s` / 5 minutes)?
   - Also: should `POST /api/v1/extension-requests/{request_id}/confirm` take an empty JSON body `{}` (confirming the immutable quote by ID) or require echoing `{"confirmed_seconds": int}` as explicit double-confirmation?
   - *Recommendation:* Display repayment focus time for `quoted_outstanding_debt_seconds` (`max(min_earning_interval_seconds, ceil_div(debt * den, num))` when `> 0`), set quote TTL `300s`, and require explicit `{"confirmed_seconds": <exact requested_seconds>}` on `/confirm`.
3. **Q3 — Quote/confirm allowance when entertainment session is `paused` vs. `active`:**
   - If configured apps are blocked and the user pauses the entertainment session before opening the dashboard to request an extension (or stays `active` with `0s` spendable credit), should `extension-requests` allow `status IN ('active', 'paused')` as long as `unsettled_lease is None`, `available_balance_seconds == 0`, and `reserved_balance_seconds == 0`?
   - *Recommendation:* Allow both `active` and `paused` non-terminal states (provided zero spendable/reserved wallet credit and zero unsettled leases).
4. **Q4 — Transaction sign representation & ordering on `GET /api/v1/debt/transactions`:**
   - For wallet ledger, `earn` is `+seconds` and `spend`/`expire` are `-seconds`. For `GET /api/v1/debt/transactions`, should `"grant"` (new debt incurred) be positive `+amount_seconds` and `"repay"` (debt paid down) be negative `-seconds_repaid` (so sum equals `outstanding_debt_seconds`), OR both positive with explicit `transaction_type` (`"grant" | "repay"`)?
   - *Recommendation:* Use signed `amount_seconds` (`+` for `"grant"`, `-` for `"repay"`, matching the wallet sign discipline where sum equals balance), alongside explicit `transaction_type` and source foreign keys (`extension_authorization_id`, `lease_report_id`, `debt_lot_id`, `focus_session_id`, `settlement_id`).
5. **Q5 — Additive fields on `FocusSessionRewardOutcomeResponse`:**
   - Keeping `raw_reward_seconds` = gross reward, `credited_seconds` = actual wallet credit (`== focus_session.reward_seconds_granted`), and setting `requested_reward_seconds` = `wallet_requested_seconds` (`gross - debt_repaid`) while adding `debt_repaid_seconds: int` and `remaining_outstanding_debt_seconds: int` preserves 100% compatibility when debt is `0` and surfaces exact Stage 3.2 splits when debt `> 0`.

---

## 10. Files Expected to Change During Future Stage 3.2 Implementation

*No code files have been modified yet. During future authorized Stage 3.2 implementation, changes are expected in:*

- **New files:**
  - `backend/app/models/debt.py` (`DebtLot`, `FocusRewardSettlement`, `DebtRepaymentAllocation`, plus extension policy/request/authorization models or split cleanly into `entertainment.py`/`policy.py`)
  - `backend/app/repositories/debt_repository.py`
  - `backend/app/services/debt_service.py` & `backend/app/services/entertainment_policy_service.py`
  - `backend/app/schemas/debt.py` (quotes, confirmations, debt summary, debt transactions)
  - `backend/app/api/v1/debt.py` & `backend/app/api/v1/extensions.py`
  - `backend/migrations/versions/0006_debt_accounting_and_extensions.py`
  - `backend/tests/test_debt_extensions.py` & `backend/tests/test_focus_debt_settlement.py`
- **Modified files:**
  - `backend/app/models/__init__.py`, `backend/app/models/policy.py`, `backend/app/models/entertainment.py`
  - `backend/app/main.py` (bootstrap default `EntertainmentPolicy` in `_lifespan`), `backend/app/api/v1/router.py`
  - `backend/app/schemas/focus.py` (`FocusSessionRewardOutcomeResponse`), `backend/app/services/focus_service.py` (`_settle_completion_reward_in_tx`)
  - `backend/tests/test_database.py` (Migration `0006` tests), `backend/tests/test_focus_sessions.py`, `backend/tests/test_milestone2_integration.py` (reward outcome schema assertions if additive fields are present)
  - Normative documentation updates in `docs/` (`CURRENT_HANDOFF.md`, `IMPLEMENTATION_STATUS.md`, `FEATURE_LOG.md`, `CHANGELOG.md`, `FEATURE_BACKLOG.md`, `API_SPEC.md`, `DATABASE.md`, `TEST_PLAN.md`, `TEST_RESULTS.md`, `KNOWN_ISSUES.md`).
