# Tymora — Milestone 2 Stage 4 Architecture Specification
# Reward Calculation Engine & Policy Configuration (`FEAT-004`)

> **Status:** All Architecture Decisions (Q1–Q4 + Portable 32-Bit Bounds) **OWNER APPROVED** — Final Review Revisions Incorporated, Pending Clearance & Explicit Implementation Authorization  
> **Repository:** `lovshikvinnu/Tymora` · **Base Branch:** `main` (`788a98f162719931a8bfe61305050bc14f6252c75e9f84eb7e7724036076d283`)  
> **PR:** `#5` (`docs/005-milestone2-stage4-architecture`, documentation-only planning & architecture specification — zero application code, tests, or Migration `0003` created in this PR)

---

## 1. Objective and Approved Scope

Stage 4 implements **`FEAT-004` (Reward Calculation Engine & Policy Configuration)** on top of the merged Stage 1–3 foundations, incorporating all four **OWNER APPROVED** architecture decisions (**Q1–Q4**) and portable signed 32-bit integer bounds (`<= 2,147,483,647`):

- **In Scope (Stage 4 Only):**
  1. A **pure, deterministic, side-effect-free reward calculation engine** (`reward_service.py`) converting arbitrary non-negative integer `total_active_seconds` (`>= 0`) into raw integer reward seconds using `RewardPolicyRules`, enforcing strict non-boolean integer validation and portable bounds (`1..2,147,483,647`) on the policy-rule integer fields (`earn_ratio_numerator`, `earn_ratio_denominator`, `min_earning_interval_seconds`), with zero database, SQLAlchemy, or wallet-accounting dependencies (persisted focus durations are bounded separately in Stage 5).
  2. **`GET /api/v1/policy`**: Strictly read-only endpoint returning the single active `RewardPolicy` (logging `ERROR` and returning `500 INTERNAL_ERROR` if zero or multiple active policies exist).
  3. **`PUT /api/v1/policy`**: Atomic, localhost-secured full-replacement policy endpoint inside `BEGIN IMMEDIATE` that:
     - validates all five policy integer fields (`StrictInt`, lower bounds + upper bound `2,147,483,647`) prior to opening a DB transaction,
     - allows lowering `max_balance_seconds` below live wallet balance without modifying existing credits or materializing expired lots (**Q2 — OWNER APPROVED**),
     - returns `200 OK` with zero DB writes when submitted values match the active policy (**Q3 — OWNER APPROVED**),
     - deactivates and flushes the previous active policy, then inserts and flushes the new active policy,
     - immediately reassigns all non-terminal focus sessions (`active`, `paused`, `needs_review`) to the new policy ID while keeping `completed`/`cancelled` sessions and all wallet transactions, credit lots, balances, and expiry timestamps untouched (**Q1 — OWNER APPROVED**), and
     - inserts an append-only `FocusSessionPolicyAudit` record in `focus_session_policy_audits` for each policy switch (**Q4 — OWNER APPROVED**).
  4. **Alembic Migration `0003_focus_policy_reassignment_audit`:** Adds `focus_session_policy_audits` and adds portable 32-bit upper-bound `CHECK` constraints (`<= 2,147,483,647`) to `reward_policies` without modifying Migration `0001` or `0002`.
  5. Comprehensive unit, integration, upper-bound, migration upgrade/downgrade, reassignment, rollback, concurrency, and security tests, followed by normative Stage 4 documentation synchronization during implementation.

- **Explicitly Out of Scope (Deferred to Later Stages / Milestones):**
  - Focus session lifecycle, segments, completion, recovery, or `needs_review` resolution endpoints (**Stage 5 / `FEAT-003`**).
  - Entertainment sessions, FIFO spending allocation, and overdraft settlement (**Milestone 3 / `FEAT-005` spend & `FEAT-006`**).
  - Dashboard UI and cap-warning UX (**Milestone 4 / `FEAT-007`**).
  - Duplicating wallet cap clamping, credit lot creation, or expiry materialization inside `reward_service` or `PUT /api/v1/policy`.

---

## 2. Existing Architecture and Current-State Findings

Inspection of `main` (`788a98f162719931a8bfe61305050bc14f6252c75e9f84eb7e7724036076d283`) confirms:

1. **ORM Models (`backend/app/models/policy.py` & `backend/app/models/focus.py`):**
   - `RewardPolicy` (`reward_policies`) defines lower-bound `CHECK` constraints (`ck_reward_policies_ratio_num >= 1`, `ck_reward_policies_ratio_den >= 1`, `ck_reward_policies_max_balance >= 60`, `ck_reward_policies_expiry >= 60`, `ck_reward_policies_min_interval >= 1`) and `uq_reward_policies_single_active` (`WHERE is_active = 1` / `true`). It currently lacks upper-bound `CHECK` constraints (`<= 2,147,483,647`) needed for PostgreSQL `int4` portability (`ADR-002`).
   - `FocusSession` (`focus_sessions`) has `policy_id` (`NOT NULL`, `FOREIGN KEY -> reward_policies(id)`), `status IN ('active', 'paused', 'needs_review', 'completed', 'cancelled')`, and `uq_focus_sessions_single_open`. Because `focus_sessions.policy_id` records only the currently assigned policy, overwriting it under **Q1** requires an append-only reassignment audit table (**Q4**).
   - `FocusSession.review_audits` uses `cascade="save-update, merge"` (without `delete-orphan`) plus FK parent-delete restriction—establishing the exact pattern for `FocusSession.policy_audits`.

2. **Existing Policy Repository & Startup Service:**
   - `backend/app/repositories/policy_repository.py` provides non-committing `get_policy_by_id`, `count_policies`, `list_active_policies`, `get_active_policy`, and `create_policy`.
   - `backend/app/services/policy_service.py` defines `DEFAULT_EARN_RATIO_NUMERATOR = 2`, `DEFAULT_EARN_RATIO_DENOMINATOR = 1`, `DEFAULT_MAX_BALANCE_SECONDS = 10_800`, `DEFAULT_CREDIT_EXPIRY_SECONDS = 172_800`, `DEFAULT_MIN_EARNING_INTERVAL_SECONDS = 60`, and `initialize_default_policy(engine)` inside `immediate_transaction(engine)`.

3. **Stage 3 Wallet Integration Boundary (`backend/app/services/wallet_service.py`):**
   - `earn_credits()` / `earn_credits_in_tx()` validates `focus_session_id` and `policy_id` as UUIDv4 before opening a transaction, verifies `focus_session.policy_id == policy_id`, materializes overdue expiry, clamps rewards to `headroom = max(0, policy.max_balance_seconds - available_balance)`, and creates `credit_lots` (`expires_at = created_at + policy.credit_expiry_seconds`).
   - `get_wallet_summary()` raises `500 INTERNAL_ERROR` (logging `ERROR`) if `0` or `> 1` active policies exist.

4. **Migration Environment (`backend/migrations/env.py` & `0002_wallet_tx_sign_invariant.py`):**
   - `env.py` uses `render_as_batch=True` and `transactional_ddl=True`, disables `PRAGMA foreign_keys = OFF` outside the transaction via `driver_connection`, runs `PRAGMA foreign_key_check` before commit, and restores/verifies `PRAGMA foreign_keys = ON` after commit/rollback (invalidating the connection and disposing the engine if restoration fails).
   - Migration `0002` established the pattern for preflight validation + explicit `context.is_offline_mode()` refusal before adding new `CHECK` constraints via `batch_alter_table`.

5. **Ambiguity Finding — `min_earning_interval_seconds` Naming vs. Spec:**
   - The column `reward_policies.min_earning_interval_seconds` sounds like a cooldown interval, whereas `ADR-003`, `REQUIREMENTS.md` (`FR-06`), `FEATURE_BACKLOG.md` (`FEAT-004`), `API_SPEC.md` (§6.1), and `DATABASE.md` (§4.3) all define it as the **minimum cumulative active focus duration threshold** (`total_active_seconds >= threshold`, default `60`s): `< 60s` yields `0` reward; `>= 60s` rewards all exact active integer seconds.
   - **Resolution:** Keep the column and API field name `min_earning_interval_seconds` unchanged and document its cumulative-threshold semantics clearly in code, schemas, and docs.

---

## 3. Owner-Approved Architecture Decisions

| ID | Topic | Approved Decision | Summary of Binding Behaviour |
| --- | --- | --- | --- |
| **Q1** | Immediate Policy Application | **Option A — OWNER APPROVED** | `PUT /api/v1/policy` atomically reassigns all non-terminal focus sessions (`active`, `paused`, `needs_review`) to the newly active policy; `completed`/`cancelled` sessions keep historical `policy_id`; existing wallet transactions, credit lots, balances, and `expires_at` remain unchanged; new sessions use the new policy. |
| **Q2** | Lowering Wallet Cap Below Live Balance | **Option 2A — OWNER APPROVED** | Allow lowering `max_balance_seconds` (`60..2,147,483,647`) below currently available balance; never delete/invalidate/modify existing credits; Stage 3 `earn_credits` clamps new earnings via `headroom = max(0, max_balance - available)`; `PUT /policy` never materializes expired lots or creates ledger entries; dashboard warning deferred to `FEAT-007`. |
| **Q3** | Identical Policy Submission | **Option 3A — OWNER APPROVED** | When all 5 submitted values match the active policy, return `200 OK` with the existing active policy and perform **zero** DB writes (no new `RewardPolicy`, no session reassignment, no audit rows). |
| **Q4** | Policy Reassignment Audit | **Option 4A — OWNER APPROVED** | Add append-only `focus_session_policy_audits` via Alembic Migration `0003_focus_policy_reassignment_audit`, preserving `focus_session_id`, `sequence_number` (`>= 1`, unique per session), `previous_policy_id`, `new_policy_id`, `reason`, `reassigned_at`, and `created_at` with FK restriction and guaranteed chronological history (`ORDER BY sequence_number ASC`). |
| **PB-1** | Portable 32-Bit Integer Bounds | **OWNER APPROVED** | Enforce signed 32-bit max (`2,147,483,647`) across Pydantic schemas, service validation, reward calculator, ORM `CheckConstraint`s, and Migration `0003`, rejecting booleans everywhere. |

---

## 4. Proposed Module and File Structure

| File | Role in Stage 4 Implementation | Status |
| --- | --- | --- |
| `backend/app/core/constants.py` | Shared `POSTGRES_INT32_MAX = 2_147_483_647` (single source of truth for runtime/application modules: ORM models, schemas, `reward_service`, and `policy_service`; **not** imported by historical migrations) | **New** |
| `backend/app/models/policy.py` | Add 5 upper-bound `CheckConstraint`s (`<= 2,147,483,647`) alongside existing lower-bound constraints | **Extended** |
| `backend/app/models/focus.py` | Add `FocusSessionPolicyAudit` ORM model and `FocusSession.policy_audits` (`cascade="save-update, merge"`) | **Extended** |
| `backend/migrations/versions/0003_focus_policy_reassignment_audit.py` | Self-contained migration freezing its own `2147483647` bound (without importing `app.core.constants`) to add `reward_policies` upper-bound `CHECK`s (with preflight & online-only guard) + create `focus_session_policy_audits` | **New** |
| `backend/app/services/reward_service.py` | Pure, DB-free `RewardPolicyRules`, `RewardCalculationResult`, and `calculate_reward(...)` | **New** |
| `backend/app/schemas/common.py` | Shared `UtcDateTime` type extracted from `schemas/wallet.py` | **New** |
| `backend/app/schemas/wallet.py` | Import `UtcDateTime` from `schemas/common.py` | **Refactored** |
| `backend/app/schemas/policy.py` | `PolicyResponse`, `PolicyUpdateRequest` (`StrictInt` + lower/upper bounds + `extra="forbid"`) | **New** |
| `backend/app/repositories/policy_repository.py` | Non-committing `deactivate_policy`, `list_non_terminal_focus_sessions`, `get_latest_policy_audit_sequence`, `create_policy_reassignment_audit` | **Extended** |
| `backend/app/services/policy_service.py` | Pre-transaction `_validate_policy_values`, read-only `get_active_policy_or_error(session)`, atomic `update_active_policy(engine, ...)` | **Extended** |
| `backend/app/api/v1/policy.py` | `APIRouter(prefix="/policy", tags=["policy"])` exposing `GET /api/v1/policy` and `PUT /api/v1/policy` | **New** |
| `backend/app/api/v1/router.py` | Register `policy_router` under `/api/v1` | **Extended** |
| `backend/tests/test_reward_engine.py` | Pure unit tests for `reward_service` (zero DB/SQLAlchemy imports) | **New** |
| `backend/tests/test_policy.py` | Integration, upper-bound, reassignment, audit chain, rollback, `threading.Barrier` concurrency, read-only `GET`, and security tests | **New** |
| `backend/tests/test_database.py` | Migration `0003` populated `upgrade`/`check`/`downgrade`/`upgrade`, invalid-data preflight rejection, partial-index preservation, and offline-mode guard tests | **Extended** |

Migrations `89e152c6d99e_initial_v0_1_schema.py` (`0001`) and `0002_wallet_tx_sign_invariant.py` (`0002`) remain **untouched**.

---

## 5. Reward Calculator Contract (`reward_service.py`)

### 5.1 Pure Value Object (ORM-Independent)

```python
from app.core.constants import POSTGRES_INT32_MAX


@dataclass(frozen=True, slots=True)
class RewardPolicyRules:
    """Pure, ORM-independent reward calculation rules."""

    earn_ratio_numerator: int
    earn_ratio_denominator: int
    min_earning_interval_seconds: int  # Minimum cumulative active focus threshold
```

`RewardPolicyRules` imports the single shared `POSTGRES_INT32_MAX` constant (no duplicate bound definition), keeps `reward_service.py` independent of SQLAlchemy sessions and detached ORM instances, and keeps cap clamping (`max_balance_seconds`) and expiry (`credit_expiry_seconds`) inside Stage 3's `wallet_service`.

### 5.2 Calculation Result & Signature

```python
@dataclass(frozen=True, slots=True)
class RewardCalculationResult:
    """Deterministic output of pure focus-to-credit reward calculation."""

    total_active_seconds: int
    raw_reward_seconds: int
    threshold_met: bool


def calculate_reward(
    total_active_seconds: int,
    policy_rules: RewardPolicyRules,
) -> RewardCalculationResult:
```

### 5.3 Calculation & Validation Rules

1. **Strict input validation (before calculation):**
   - `total_active_seconds`: reject `bool`, non-`int`, or `< 0` → raise `ValidationError` (`422 VALIDATION_ERROR`). As a pure mathematical function, `calculate_reward()` accepts any non-negative Python `int` without imposing an artificial SQL upper bound; persisted focus-duration limits (`0..2,147,483,647`) are enforced in Stage 5 (§8.2).
   - `policy_rules`: must be an instance of `RewardPolicyRules` → raise `ValidationError` otherwise.
   - Policy rule integers (`earn_ratio_numerator`, `earn_ratio_denominator`, `min_earning_interval_seconds`): reject `bool`, non-`int`, `< 1`, or `> 2,147,483,647` (`2_147_483_647`) → raise `ValidationError` (`422 VALIDATION_ERROR`).
2. **Exact integer arithmetic (zero floats):**
   - If `total_active_seconds < policy_rules.min_earning_interval_seconds`:
     - `threshold_met = False`, `raw_reward_seconds = 0`.
   - Else:
     - `threshold_met = True`, `raw_reward_seconds = (total_active_seconds * policy_rules.earn_ratio_numerator) // policy_rules.earn_ratio_denominator`.
   - Note: `raw_reward_seconds` can mathematically exceed `2,147,483,647` for large durations or ratios, whereas persisted wallet issuance (`WalletTransaction.amount_seconds`, `CreditLot.initial_seconds`, `FocusSession.reward_seconds_granted`) remains strictly bounded by `policy.max_balance_seconds <= 2,147,483,647` via Stage 3's `wallet_service.earn_credits_in_tx()` cap clamping (`headroom = max(0, max_balance_seconds - available_balance)`).
3. **Reference vectors (default `2/1`, `60s`):** `0s → 0`, `59s → 0`, `60s → 120`, `90s → 180`; non-divisible `100 * 1 // 3 == 33`.

---

## 6. GET and PUT API Contracts

### 6.1 `GET /api/v1/policy`

- Strictly read-only (`get_db_session`; never writes or seeds).
- Reads `policy_repository.list_active_policies(session)`; if `len != 1`, logs `ERROR` and raises `InternalError` (`500 INTERNAL_ERROR`).

**Response `200 OK` (`PolicyResponse`):**
```json
{
  "id": "b1111111-2222-4333-8444-555555555555",
  "earn_ratio_numerator": 2,
  "earn_ratio_denominator": 1,
  "max_balance_seconds": 10800,
  "credit_expiry_seconds": 172800,
  "min_earning_interval_seconds": 60,
  "is_active": true,
  "created_at": "2026-12-19T09:00:00Z"
}
```

### 6.2 `PUT /api/v1/policy`

- **Semantics:** Full-replacement (`PUT` requires all 5 configurable fields; `extra="forbid"`).
- **Security:** Requires loopback `Host`, allowed browser `Origin`/`Sec-Fetch-Site`, and `X-Tymora-Request` (`403` otherwise). No `Idempotency-Key` required.
- **Request Schema (`PolicyUpdateRequest`):**
  - `model_config = ConfigDict(extra="forbid")`
  - `earn_ratio_numerator`: `StrictInt`, `ge=1`, `le=2_147_483_647`
  - `earn_ratio_denominator`: `StrictInt`, `ge=1`, `le=2_147_483_647`
  - `max_balance_seconds`: `StrictInt`, `ge=60`, `le=2_147_483_647`
  - `credit_expiry_seconds`: `StrictInt`, `ge=60`, `le=2_147_483_647`
  - `min_earning_interval_seconds`: `StrictInt`, `ge=1`, `le=2_147_483_647`

**Request Body (`application/json`):**
```json
{
  "earn_ratio_numerator": 3,
  "earn_ratio_denominator": 2,
  "max_balance_seconds": 14400,
  "credit_expiry_seconds": 86400,
  "min_earning_interval_seconds": 120
}
```

**Response `200 OK` (`PolicyResponse` — new active policy, or existing active policy unchanged on identical no-op):**
```json
{
  "id": "d2222222-3333-4444-8555-666666666666",
  "earn_ratio_numerator": 3,
  "earn_ratio_denominator": 2,
  "max_balance_seconds": 14400,
  "credit_expiry_seconds": 86400,
  "min_earning_interval_seconds": 120,
  "is_active": true,
  "created_at": "2026-12-19T12:30:00Z"
}
```

**Validation Error `422 Unprocessable Entity` (e.g., boolean `true`, `2147483648`, `< 60` cap, missing or extra field):**
```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Request validation failed.",
    "details": {
      "errors": [
        {
          "loc": ["body", "max_balance_seconds"],
          "msg": "Input should be less than or equal to 2147483647",
          "type": "less_than_or_equal"
        }
      ]
    }
  }
}
```

---

## 7. Policy Versioning, Reassignment, Audit & Transaction Flow

### 7.1 Atomic `PUT /api/v1/policy` Sequence (`BEGIN IMMEDIATE`)

Executed in `policy_service.update_active_policy(engine, payload)` (with `now_utc: datetime | None = None` for deterministic testability):

1. **Validate the submitted policy at the service boundary** (`_validate_policy_values(...)` checking `not isinstance(v, bool) and isinstance(v, int)` and exact lower/upper bounds `<= 2,147,483,647` / `2_147_483_647`) **before** opening `immediate_transaction(engine)`.
2. **Enter `with immediate_transaction(engine) as session:`** (`BEGIN IMMEDIATE`) and **load/validate the current active policy**:
   - Query `policy_repository.list_active_policies(session)`.
   - If `len != 1`, log `ERROR` and raise `InternalError("Active reward policy is missing or invalid.")` (`500`).
3. **Handle the identical-policy no-op case (Decision Q3):**
   - Compare all 5 fields against `current_policy`.
   - If identical: return `current_policy` immediately (`200 OK`) with **zero** writes (no deactivation, no new policy row, no focus session update, no reassignment audit row).
4. **Deactivate and flush the previous policy:**
   - Set `current_policy.is_active = False` and call `policy_repository.deactivate_policy(session, current_policy)` (`session.flush()`).
   - Flushing `is_active = False` **before** inserting the new row is mandatory in SQLite so `uq_reward_policies_single_active` sees zero active rows during `INSERT`.
5. **Create and flush the new active policy:**
   - Construct `RewardPolicy(..., is_active=True, created_at=resolved_now)` and persist via `policy_repository.create_policy(session, new_policy)`.
6. **Reassign all non-terminal focus sessions and allocate monotonic `sequence_number` audit rows (Decisions Q1 & Q4):**
   - Query all `FocusSession` rows with `status IN ('active', 'paused', 'needs_review')` ordered deterministically by `created_at ASC, id ASC`.
   - For each non-terminal session (`previous_policy_id = fs.policy_id`):
     - If `previous_policy_id != new_policy.id`:
       1. Query the session's latest `sequence_number` (`SELECT COALESCE(MAX(sequence_number), 0) FROM focus_session_policy_audits WHERE focus_session_id = fs.id`).
       2. Allocate `next_sequence = latest_sequence + 1` (`1` if no previous audit exists).
       3. Update `fs.policy_id = new_policy.id` and `fs.updated_at = resolved_now` (flush).
       4. Insert `FocusSessionPolicyAudit`:
          - `focus_session_id = fs.id`
          - `sequence_number = next_sequence`
          - `previous_policy_id = previous_policy_id`
          - `new_policy_id = new_policy.id`
          - `reason = "policy_updated_immediate_application"`
          - `reassigned_at = resolved_now`
          - `created_at = resolved_now`
   - Flush audit rows.
7. **Commit atomically:**
   - Exiting `immediate_transaction(engine)` commits policy deactivation, new policy creation, session reassignment, and reassignment audit records together. Any failure rolls back the entire transaction cleanly.

**Concurrent Sequence-Allocation Safety:**
- `BEGIN IMMEDIATE` acquires SQLite's write lock upfront at transaction start, strictly serializing concurrent `PUT /api/v1/policy` writers so two concurrent requests cannot observe the same `MAX(sequence_number)` and collide on `next_sequence`.
- `UNIQUE (focus_session_id, sequence_number)` (`uq_focus_policy_audit_session_seq`) provides the final database-level invariant preventing duplicate sequence numbers per session even if another code path or database backend is later used.

### 7.2 Reassignment Audit Schema (`focus_session_policy_audits` — Decision Q4)

| Column | SQLAlchemy Type | SQLite Type | Constraints | Notes |
| --- | --- | --- | --- | --- |
| `id` | `Uuid` | `CHAR(36)` | `PRIMARY KEY` | UUIDv4 |
| `focus_session_id` | `Uuid` | `CHAR(36)` | `NOT NULL`, `FOREIGN KEY -> focus_sessions(id)` | Restricts parent delete (append-only) |
| `sequence_number` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (sequence_number >= 1)` | Per-session monotonic sequence starting at `1` |
| `previous_policy_id` | `Uuid` | `CHAR(36)` | `NOT NULL`, `FOREIGN KEY -> reward_policies(id)` | Policy before reassignment |
| `new_policy_id` | `Uuid` | `CHAR(36)` | `NOT NULL`, `FOREIGN KEY -> reward_policies(id)` | Newly assigned active policy |
| `reason` | `String(64)` | `VARCHAR(64)` | `NOT NULL` | `policy_updated_immediate_application` |
| `reassigned_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC timestamp matching `new_policy.created_at` |
| `created_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |

- **Constraints & Indexes:**
  - `UNIQUE (focus_session_id, sequence_number)` (`uq_focus_policy_audit_session_seq` — enforces per-session sequence uniqueness and backs chronological `ORDER BY sequence_number ASC` scans)
  - `CHECK (sequence_number >= 1)` (`ck_focus_policy_audits_sequence`)
  - `CHECK (previous_policy_id != new_policy_id)` (`ck_focus_policy_audits_distinct_policies`)
  - `CHECK (length(trim(reason)) >= 1)` (`ck_focus_policy_audits_reason_nonempty`)
- **Chronological Ordering Contract:**
  - Audit retrieval **always** orders by `ORDER BY sequence_number ASC` (and `FocusSession.policy_audits` uses `order_by="FocusSessionPolicyAudit.sequence_number"`), **never** relying on `reassigned_at`, `created_at`, or random UUIDv4 `id` values—guaranteeing unambiguous chronological multi-hop reconstruction even when consecutive policy updates share identical timestamps:

| `sequence_number` | `previous_policy_id` | `new_policy_id` |
|---:|---|---|
| `1` | `P1` | `P2` |
| `2` | `P2` | `P3` |
| `3` | `P3` | `P4` |

- **Append-Only Enforcement:**
  - `FocusSession.policy_audits` relationship uses `cascade="save-update, merge"` (no `delete` / `delete-orphan`, matching `FocusSession.review_audits`).
  - No `ON DELETE CASCADE` on `focus_session_id` (SQLite `PRAGMA foreign_keys = ON` blocks deleting audited sessions).
  - No repository update/delete methods and no mutating API endpoints for audit rows.

### 7.3 Interaction with Wallet State & Historical Records

- `completed` and `cancelled` focus sessions remain on their original `policy_id`.
- Existing `wallet_transactions`, `credit_lots`, available wallet balance, and `expires_at` timestamps are completely unchanged by `PUT /api/v1/policy` (no expiry materialization side effect).
- Lowering `max_balance_seconds` below live wallet balance (**Q2**) leaves existing lots spendable; Stage 3 `earn_credits_in_tx()` clamps any new/reassigned session reward via `headroom = max(0, new_max_balance_seconds - available_balance)`.

---

## 8. Validation Rules and Error Behavior

### 8.1 Portable Integer Bounds Matrix

| Field | Lower Bound | Upper Bound (32-Bit Signed Max) | Boolean / Float / String | Applied At |
| --- | --- | --- | --- | --- |
| `earn_ratio_numerator` | `>= 1` | `<= 2,147,483,647` | Rejected (`422`) | `PolicyUpdateRequest`, `policy_service`, `reward_service`, `RewardPolicy` ORM & Migration `0003` |
| `earn_ratio_denominator` | `>= 1` | `<= 2,147,483,647` | Rejected (`422`) | `PolicyUpdateRequest`, `policy_service`, `reward_service`, `RewardPolicy` ORM & Migration `0003` |
| `max_balance_seconds` | `>= 60` | `<= 2,147,483,647` | Rejected (`422`) | `PolicyUpdateRequest`, `policy_service`, `RewardPolicy` ORM & Migration `0003` |
| `credit_expiry_seconds` | `>= 60` | `<= 2,147,483,647` | Rejected (`422`) | `PolicyUpdateRequest`, `policy_service`, `RewardPolicy` ORM & Migration `0003` |
| `min_earning_interval_seconds` | `>= 1` | `<= 2,147,483,647` | Rejected (`422`) | `PolicyUpdateRequest`, `policy_service`, `reward_service`, `RewardPolicy` ORM & Migration `0003` |
| `total_active_seconds` *(pure calculator)* | `>= 0` | Unbounded Python `int` *(pure math only; Stage 5 caps persisted durations at `2,147,483,647`)* | Rejected (`422`) | `reward_service.calculate_reward` |

### 8.2 Focus Duration Portability Boundary (Stage 5 Responsibility)

While `reward_service.calculate_reward()` accepts arbitrary non-negative Python integers as a pure mathematical function (and `raw_reward_seconds` can mathematically exceed `2,147,483,647` before wallet cap clamping), **all persisted database duration columns must remain within the database-portable signed 32-bit range `0 <= value <= 2,147,483,647`** for PostgreSQL `INTEGER` (`int4`) compatibility.

Stage 5 (`FEAT-003`) is responsible for enforcing `0 <= value <= 2,147,483,647` at Stage 5 service/domain boundaries and via corresponding database `CHECK` constraints across:
- `FocusSession.total_active_seconds` (`>= 0 AND <= 2147483647`)
- `FocusSessionSegment.duration_seconds` — **remains nullable (`NULL`) for open segments** (`ended_at IS NULL`); Stage 5 must preserve `NULL` and enforce `0..2,147,483,647` only for non-`NULL` values (`duration_seconds IS NULL OR (duration_seconds >= 0 AND duration_seconds <= 2147483647)`)
- `FocusSessionReviewAudit.raw_elapsed_seconds` (`>= 0 AND <= 2147483647`)
- `FocusSessionReviewAudit.approved_active_seconds` (`>= 0 AND <= 2147483647`)

Any Stage 5 database `CHECK` constraints for those duration columns belong to a **separately reviewed Stage 5 migration**—they are **not** part of Stage 4's Migration `0003`. Persisted wallet rewards (`WalletTransaction.amount_seconds`, `CreditLot.initial_seconds`, `FocusSession.reward_seconds_granted`) remain bounded by `policy.max_balance_seconds <= 2,147,483,647` via Stage 3's `wallet_service.earn_credits_in_tx()`.

### 8.3 Error Responses

- `422 VALIDATION_ERROR`: Any boolean, non-integer, missing/extra field, or out-of-range integer across `PolicyUpdateRequest`, `policy_service`, or `reward_service`.
- `403 INVALID_HOST` / `ORIGIN_NOT_ALLOWED` / `CSRF_FAILED` / `LOCAL_SERVICE_NOT_ENABLED`: Existing `LocalhostSecurityMiddleware` enforcement on `/api/v1/policy`.
- `405 METHOD_NOT_ALLOWED`: Unsupported methods (e.g., `POST`/`PATCH`/`DELETE` `/api/v1/policy`) after security checks pass.
- `500 INTERNAL_ERROR`: Zero or multiple active `reward_policies` rows on `GET` or `PUT`.

---

## 9. Security Considerations

- `GET /api/v1/policy` is safe (`_SAFE_METHODS`), strictly read-only, and protected by `Host` validation.
- `PUT /api/v1/policy` is protected by `LocalhostSecurityMiddleware` (`Host`, `Origin`/`Referer`, `Sec-Fetch-Site`, `X-Tymora-Request`, CORS allowlist) and remains bound to `127.0.0.1:8000` with no embedded frontend secrets.
- `StrictInt` prevents Pydantic v2 coercion of `true`/`false`, strings, or floats; service-level `isinstance(v, bool)` guards protect direct Python callers.

---

## 10. Migration Assessment & SQLite Batch Safety (`0003_focus_policy_reassignment_audit`)

**Alembic Migration `0003_focus_policy_reassignment_audit` IS required** (revising `0002_wallet_tx_sign_invariant`; Migrations `0001` and `0002` remain untouched).

### 10.1 Schema Changes in Migration `0003`

1. **Add 5 portable upper-bound `CHECK` constraints on `reward_policies`** (preserving all 5 existing lower-bound constraints):
   - `ck_reward_policies_ratio_num_max`: `earn_ratio_numerator <= 2147483647`
   - `ck_reward_policies_ratio_den_max`: `earn_ratio_denominator <= 2147483647`
   - `ck_reward_policies_max_balance_max`: `max_balance_seconds <= 2147483647`
   - `ck_reward_policies_expiry_max`: `credit_expiry_seconds <= 2147483647`
   - `ck_reward_policies_min_interval_max`: `min_earning_interval_seconds <= 2147483647`
2. **Create `focus_session_policy_audits` table, `ck_focus_policy_audits_sequence` (`sequence_number >= 1`), and `uq_focus_policy_audit_session_seq` (`UNIQUE (focus_session_id, sequence_number)`)** (§7.2).

### 10.2 SQLite Batch Migration Safety Assessment

1. **Self-Contained Frozen Bound (No Runtime Constant Imports):**
   - Migration `0003` must embed and freeze its own `2147483647` numeric bound directly inside the migration module (matching Migration `0002`'s self-contained constraint definitions) and must **not** import `app.core.constants.POSTGRES_INT32_MAX`. Keeping historical Alembic migrations independent of runtime application constants ensures past migrations remain deterministic even if application constants change later.
2. **Online-Only Execution & Historical Data Preflight (Matching Migration `0002`):**
   - `upgrade()` must check `if context.is_offline_mode(): raise RuntimeError(...)` before `op.get_bind()` because it validates existing `reward_policies` rows before applying the `<= 2,147,483,647` (`<= 2147483647`) constraints.
   - Preflight queries `reward_policies` for any row exceeding `2,147,483,647` (or violating lower bounds) and aborts clearly without modifying or deleting historical rows.
3. **Foreign-Key Safety During `batch_alter_table("reward_policies")`:**
   - `focus_sessions.policy_id` and `wallet_transactions.policy_id` reference `reward_policies(id)`.
   - `migrations/env.py` already disables `PRAGMA foreign_keys = OFF` outside the migration transaction via `driver_connection`, runs `batch_alter_table` inside `connection.begin()`, verifies `PRAGMA foreign_key_check` returns zero rows before commit, and restores/verifies `PRAGMA foreign_keys = ON` after commit/rollback.
   - In `upgrade()`, rebuild `reward_policies` **before** creating `focus_session_policy_audits`; in `downgrade()`, drop `focus_session_policy_audits` **before** rebuilding `reward_policies` to drop the 5 `_max` constraints.
4. **Preserving `uq_reward_policies_single_active` Partial Unique Index:**
   - `reward_policies` has `UNIQUE INDEX uq_reward_policies_single_active ON reward_policies (is_active) WHERE is_active = 1`.
   - Under SQLite `render_as_batch=True`, Alembic reflects `reward_policies` into `_alembic_tmp_reward_policies` and recreates reflected indexes. Because partial `WHERE` clauses on SQLite reflected indexes must never be silently dropped or altered during batch rebuilds, Migration `0003` implementation must explicitly verify (and explicitly preserve/recreate `uq_reward_policies_single_active` with `sqlite_where=sa.text("is_active = 1")` if reflection omits it) and assert the exact `WHERE is_active = 1` DDL in `sqlite_master` after both `upgrade` and `downgrade`.
5. **Reversibility:**
   - `downgrade()` drops `focus_session_policy_audits` (and its `uq_focus_policy_audit_session_seq` constraint/index), then removes the 5 `_max` `CHECK` constraints from `reward_policies` while preserving all rows, lower-bound constraints, FKs, and `uq_reward_policies_single_active`.

---

## 11. Testing Matrix

### 11.1 Pure Reward Calculator Unit Tests (`backend/tests/test_reward_engine.py`)
Zero SQLAlchemy / DB imports:
- Boundary & default ratio (`2/1`, `60s`): `0s → 0`, `59s → 0`, `60s → 120`, `90s → 180`.
- Large durations (`14_400s → 28_800s`, `86_400s → 172_800s`) confirming no wallet-cap logic leaks into `reward_service`.
- Non-default ratios (`1:1`, `3:2`, `1:3`, `5:4`) and exact integer floor (`100 * 1 // 3 == 33`, `61 * 1 // 2 == 30`).
- **Upper-bound acceptance & rejection:** accept `2,147,483,647` (`2_147_483_647`) on `RewardPolicyRules` fields; reject `2,147,483,648` (`2_147_483_648`), `< 1`, `bool` (`True`/`False`), floats, and strings on `RewardPolicyRules` and negative/`bool`/non-`int` on `total_active_seconds` (`ValidationError` `422`). Verify large `total_active_seconds` works as pure math without artificial SQL upper capping inside `calculate_reward()`.
- Immutability (`FrozenInstanceError`) and zero side effects.

### 11.2 Policy API, Bounds, Reassignment, Audit, Rollback & Concurrency Tests (`backend/tests/test_policy.py`)
Real temporary SQLite DBs via `build_engine()` and Alembic `upgrade head`:
- **`GET /api/v1/policy`:** Active policy returned with UTC `Z`; `0` or `> 1` active policies return `500 INTERNAL_ERROR` and log `ERROR`; full DB snapshot before/after proves zero writes/pruning.
- **`PUT /api/v1/policy` Versioning & Identical No-Op (Q3):**
  - Valid replacement creates new active policy, marks old inactive, preserves old row's columns unchanged.
  - Identical submission returns `200 OK` with identical `id`/`created_at` and performs zero writes (no new policy, no `FocusSession` update, no audit rows).
- **Portable 32-Bit Bounds & Strict Validation:**
  - Boundary acceptance: `PUT /api/v1/policy` succeeds with `2,147,483,647` for all 5 fields (and lower bounds `1`/`60`).
  - Out-of-range rejection (`422 VALIDATION_ERROR`): `2,147,483,648` for each of the 5 fields individually, `< 1` (`ratio`/`min_interval`), `< 60` (`max_balance`/`credit_expiry`), booleans (`true`/`false`), floats, strings, missing fields, unknown extra fields.
  - Direct service boundary check: `policy_service.update_active_policy(...)` rejects `bool` and `2,147,483,648` with `ValidationError` (`422`) before opening `immediate_transaction`.
- **Lowering Cap Below Balance (Q2):**
  - Earn `7,200s` (plus add an overdue active lot), then `PUT /api/v1/policy` with `max_balance_seconds = 3,600` → succeeds `200 OK`; existing `credit_lots` (`7,200s`), `wallet_transactions`, and `expires_at` remain untouched; overdue lots are NOT materialized by `PUT`; subsequent `earn_credits` clamps to `0` headroom without destroying existing credits.
- **Immediate Reassignment & Chronological Audit Chain (Q1 & Q4):**
  - Non-terminal sessions in **`active`**, **`paused`**, and **`needs_review`** statuses immediately update `policy_id` to `new_policy.id` and record one `FocusSessionPolicyAudit` row with `sequence_number = 1` (`previous_policy_id`, `new_policy_id`, `reason="policy_updated_immediate_application"`, `reassigned_at`, `created_at`).
  - Multi-hop chain `P1 → P2 → P3 → P4` **with identical timestamps** (`now_utc` held constant across consecutive updates) updates `focus_sessions.policy_id` to `P4.id` and returns audit rows strictly ordered by `ORDER BY sequence_number ASC`: `(1, P1→P2)`, `(2, P2→P3)`, `(3, P3→P4)`, proving zero reliance on timestamps or UUIDs.
  - Independent sequence per session: a second focus session created after a previous session finishes starts its own sequence at `sequence_number = 1`.
  - Terminal sessions (**`completed`**, **`cancelled`**) keep `P1.id` with zero audit rows.
  - Stage 3 integration: after reassignment `P1 → P2`, `earn_credits(..., policy_id=P1.id)` returns `400 INVALID_REQUEST` while `earn_credits(..., policy_id=P2.id)` succeeds with `P2`'s cap and expiry; completed session still validates under `P1.id`.
  - Append-only audit guard: `FocusSession.policy_audits` has no `delete-orphan`, and deleting an audited `FocusSession` fails with `IntegrityError` under `PRAGMA foreign_keys = ON`.
- **Atomic Rollback:** Simulated failure during session reassignment or audit insertion rolls back `reward_policies` (old policy stays active), `focus_sessions.policy_id`, and `focus_session_policy_audits` (including any allocated `sequence_number`).
- **Concurrency (`threading.Barrier(4)` + 4 independent `build_engine(db_url, busy_timeout_ms=5000)` instances):**
  - 4 concurrent `PUT /api/v1/policy` updates with an open focus session serialize cleanly via `BEGIN IMMEDIATE`: exactly 1 `is_active = 1` policy remains, open session points to the winning active policy, terminal sessions stay on `P0.id`, and `focus_session_policy_audits` contains contiguous `sequence_number` `1..N` forming an exact unbroken chain `P0 → ... → P_final` under `ORDER BY sequence_number ASC` with zero duplicate-sequence collisions.
  - Concurrent `PUT /api/v1/policy` + `wallet_service.earn_credits` serialize cleanly via `BEGIN IMMEDIATE`.
- **Security (`TestClient`):** Valid localhost `PUT` succeeds (`200`); missing `X-Tymora-Request` (`403 CSRF_FAILED`), disallowed `Origin` (`403 ORIGIN_NOT_ALLOWED`), spoofed `Host` (`403 INVALID_HOST`), and non-browser `PUT` in default mode (`403 LOCAL_SERVICE_NOT_ENABLED`) are rejected.

### 11.3 Migration `0003` Database Tests (`backend/tests/test_database.py`)
- Populated `upgrade head` (`0002 → 0003`), `alembic check`, `downgrade -1` (`0003 → 0002`), and re-`upgrade head`:
  - Preserves existing `reward_policies`, `focus_sessions`, `wallet_transactions`, `credit_lots`, and `wallet_allocations` rows.
  - Verifies `PRAGMA foreign_keys == 1` and `PRAGMA foreign_key_check == []`.
  - Verifies `uq_reward_policies_single_active` retains `WHERE is_active = 1` in `sqlite_master` after both `upgrade` and `downgrade`.
  - Verifies runtime `IntegrityError` on `reward_policies` values `> 2,147,483,647` and on `focus_session_policy_audits` (`sequence_number < 1`, duplicate `(focus_session_id, sequence_number)`, `previous_policy_id == new_policy_id`, missing FK, parent delete blocked).
- Invalid historical data test: row in `reward_policies` with value `2,147,483,648` causes `0003` `upgrade()` to fail clearly with `RuntimeError`, roll back cleanly (no `_alembic_tmp_reward_policies`), preserve original row untouched, and keep `PRAGMA foreign_keys == 1`.
- Offline SQL generation test (`alembic upgrade head --sql`): verifies `0003` refuses offline SQL generation with an explicit online-only `RuntimeError`.

---

## 12. Risks and Mitigations

- **In-flight cap forfeiture risk (Q1 + Q2):** Reassigning an active/paused/`needs_review` session to a policy with a lower `max_balance_seconds` or stricter ratio can reduce/zero its earned reward at completion. *Mitigation:* Approved as intended immediate-application semantics; future `FEAT-007` dashboard will warn users before saving a tighter policy while a focus session is open or cap `<` balance.
- **SQLite batch partial-index reflection risk (Migration `0003`):** `batch_alter_table("reward_policies")` must not drop `WHERE is_active = 1` from `uq_reward_policies_single_active`. *Mitigation:* Explicit inspection and assertion in `test_database.py` (plus explicit index handling if Alembic reflection drops `sqlite_where`).

---

## 13. Stage 4 Definition of Done

Stage 4 implementation will be complete when:
- All four owner-approved decisions (**Q1 Option A**, **Q2 Option 2A**, **Q3 Option 3A**, **Q4 Option 4A**) and portable 32-bit integer bounds (`2,147,483,647`) are implemented across ORM models, Alembic Migration `0003`, Pydantic schemas, `policy_repository`, `policy_service`, `reward_service`, and `/api/v1/policy` routes.
- `reward_service.py` remains pure, deterministic, and SQLAlchemy-free.
- `GET /api/v1/policy` is strictly read-only; `PUT /api/v1/policy` executes atomically inside `BEGIN IMMEDIATE` (pre-validated, no-op on identical input, immediate reassignment + monotonic `sequence_number` append-only audit ordered by `sequence_number ASC` for non-terminal focus sessions, full rollback on failure, zero wallet/lot mutations).
- `test_reward_engine.py`, `test_policy.py`, `test_database.py` (`0003` tests), and full regression suite pass locally; `pip check` is clean; `alembic upgrade head`, `alembic check`, and reversible `downgrade -1` / `upgrade head` pass cleanly; Migrations `0001` and `0002` remain untouched.
- Normative docs (`API_SPEC.md`, `DATABASE.md`, `FEATURE_BACKLOG.md`, `FEATURE_LOG.md`, `IMPLEMENTATION_STATUS.md`, `CHANGELOG.md`, `TEST_PLAN.md`, `TEST_RESULTS.md`, `CURRENT_HANDOFF.md`) are updated in the Stage 4 implementation PR.

---

## 14. Proposed Implementation Sequence (After Explicit Authorization)

1. Create Stage 4 implementation branch (`feat/005-milestone2-stage4-reward-policy`) from latest `main`.
2. Add the single shared runtime constant `POSTGRES_INT32_MAX = 2_147_483_647` in `backend/app/core/constants.py`, import it in `backend/app/models/policy.py` (5 upper-bound `CheckConstraint`s), `schemas/policy.py`, `policy_service.py`, and `reward_service.py`, add `FocusSessionPolicyAudit` (`backend/app/models/focus.py`), and create self-contained Alembic Migration `0003_focus_policy_reassignment_audit.py` with its own frozen `2147483647` bound (never importing `app.core.constants`).
3. Add Migration `0003` tests to `backend/tests/test_database.py` and verify `alembic upgrade head`, `check`, `downgrade -1`, `upgrade head`, and offline guard.
4. Extract shared `UtcDateTime` to `backend/app/schemas/common.py` (updating `schemas/wallet.py`).
5. Implement `backend/app/services/reward_service.py` and `backend/tests/test_reward_engine.py`.
6. Implement `backend/app/schemas/policy.py`, extend `policy_repository.py` and `policy_service.py` (pre-tx validation, read-only `GET`, atomic `PUT` versioning + Q1 reassignment + Q4 audit + Q3 no-op), and wire `GET`/`PUT /api/v1/policy` via `backend/app/api/v1/policy.py` and `router.py`.
7. Implement `backend/tests/test_policy.py` (bounds, Q1–Q4 behaviour, rollback, `threading.Barrier` concurrency, read-only `GET`, and security).
8. Run `pytest -v`, `pip check`, and temporary-DB `alembic upgrade head` + `alembic check`.
9. Update normative Stage 4 docs and open the Stage 4 implementation PR for review.
