# Tymora — Milestone 2 Stage 4 Architecture Proposal
# Reward Calculation Engine & Policy Configuration (`FEAT-004`)

> **Status:** Proposed — Pending Architecture Review & Explicit Owner Approval  
> **Repository:** `lovshikvinnu/Tymora` · **Base Branch:** `main` (`788a98f162719931a8bfe61305050bc14f6252c75e9f84eb7e7724036076d283`)  
> **Scope:** Planning & Architecture Specification Only (No code, ORM, migration, or normative spec changes in this PR)

---

## 1. Objective and Scope

Stage 4 implements **`FEAT-004` (Reward Calculation Engine & Policy Configuration)** on top of the merged Stage 1–3 backend foundations:

- **In Scope (Stage 4 Only):**
  1. A **pure, deterministic, side-effect-free reward calculation engine** converting integer active focus seconds into raw integer reward seconds using policy rules, with zero database, SQLAlchemy, or wallet-accounting dependencies.
  2. **`GET /api/v1/policy`**: Strictly read-only endpoint returning the single active `RewardPolicy` (raising `500 INTERNAL_ERROR` and logging if zero or multiple active policies exist).
  3. **`PUT /api/v1/policy`**: Atomic, localhost-secured policy replacement endpoint creating a new active `RewardPolicy` version while preserving historical policies and references inside `BEGIN IMMEDIATE`.
  4. Comprehensive unit, integration, concurrency, and security tests for the reward calculator and policy endpoints, followed by Stage 4 documentation synchronization upon implementation approval.

- **Explicitly Out of Scope (Deferred to Later Stages / Milestones):**
  - Focus session lifecycle, segments, completion, recovery, or `needs_review` audit (**Stage 5 / `FEAT-003`**).
  - Entertainment sessions, FIFO spending allocation, and overdraft settlement (**Milestone 3 / `FEAT-005` spend & `FEAT-006`**).
  - Dashboard UI (**Milestone 4 / `FEAT-007`**).
  - Duplicating wallet cap clamping, credit lot creation, or expiry materialization inside the reward calculator (already owned by Stage 3's `wallet_service.earn_credits` / `earn_credits_in_tx`).

---

## 2. Existing Architecture and Current-State Findings

Inspection of `main` (`788a98f162719931a8bfe61305050bc14f6252c75e9f84eb7e7724036076d283`) confirms the following baseline:

1. **ORM Model (`backend/app/models/policy.py`):**
   `RewardPolicy` maps to `reward_policies` with:
   - Columns: `id` (`Uuid` PK), `earn_ratio_numerator` (`int`, default `2`), `earn_ratio_denominator` (`int`, default `1`), `max_balance_seconds` (`int`, default `10800`), `credit_expiry_seconds` (`int`, default `172800`), `min_earning_interval_seconds` (`int`, default `60`), `is_active` (`bool`, default `True`), `created_at` (`DateTime(timezone=True)`).
   - Check constraints: `ck_reward_policies_ratio_num` (`>= 1`), `ck_reward_policies_ratio_den` (`>= 1`), `ck_reward_policies_max_balance` (`>= 60`), `ck_reward_policies_expiry` (`>= 60`), `ck_reward_policies_min_interval` (`>= 1`).
   - Partial unique index: `uq_reward_policies_single_active` on `reward_policies (is_active) WHERE is_active = 1` (SQLite) / `WHERE is_active = true` (PostgreSQL).
   - Foreign-key provenance links already exist in `focus_sessions.policy_id` and `wallet_transactions.policy_id`.

2. **Existing Policy Repository & Startup Service:**
   - `backend/app/repositories/policy_repository.py` already provides `get_policy_by_id`, `count_policies`, `list_active_policies`, `get_active_policy`, and `create_policy` (all non-committing, receiving a `Session`).
   - `backend/app/services/policy_service.py` already defines `DEFAULT_EARN_RATIO_NUMERATOR = 2`, `DEFAULT_EARN_RATIO_DENOMINATOR = 1`, `DEFAULT_MAX_BALANCE_SECONDS = 10_800`, `DEFAULT_CREDIT_EXPIRY_SECONDS = 172_800`, `DEFAULT_MIN_EARNING_INTERVAL_SECONDS = 60`, and `initialize_default_policy(engine)` inside `immediate_transaction(engine)`.

3. **Stage 3 Wallet Integration Boundary (`backend/app/services/wallet_service.py`):**
   - `earn_credits()` / `earn_credits_in_tx()` accepts `requested_reward_seconds >= 0` (rejecting negative values and booleans), verifies `focus_session.policy_id == policy_id`, materializes overdue expiry, enforces `policy.max_balance_seconds` cap headroom, forfeits excess, and creates positive `earn` transactions + `credit_lots` (`expires_at = created_at + policy.credit_expiry_seconds`).
   - `get_wallet_summary()` reads `policy_repository.list_active_policies(session)` and raises `500 INTERNAL_ERROR` (with `logger.error`) if `len != 1`.

4. **Security & Exceptions (`backend/app/core/`):**
   - `LocalhostSecurityMiddleware` enforces `Host`, `Origin`/`Referer`, `Sec-Fetch-Site`, and `X-Tymora-Request` (`403` on failure) for all `PUT` requests, plus strict CORS allowlisting.
   - `exceptions.py` provides `BadRequestError` (`400`), `ForbiddenError` (`403`), `NotFoundError` (`404`), `ConflictError` (`409`), `ValidationError` (`422`), `InternalError` (`500`), and uniform `error_envelope()` serialization (including `RequestValidationError` → `422 VALIDATION_ERROR`).

5. **Ambiguity Finding — `min_earning_interval_seconds` Naming vs. Spec:**
   - The database column `reward_policies.min_earning_interval_seconds` sounds like a cooldown interval or periodic chunk step, whereas `ADR-003`, `REQUIREMENTS.md` (`FR-06`), `FEATURE_BACKLOG.md` (`FEAT-004`), `API_SPEC.md` (§6.1), and `DATABASE.md` (§4.3) all consistently define it as the **minimum cumulative active focus duration threshold** (`total_active_seconds >= threshold`, default `60`s): durations `< 60s` yield `0` reward, while `>= 60s` earn on **all** exact active integer seconds (`total_active_seconds * num // den`).
   - **Resolution:** Keep the column and API field name `min_earning_interval_seconds` unchanged (zero schema migration, preserving `v0.1` schema continuity) and document its exact cumulative-threshold semantics clearly in code docstrings, OpenAPI schema descriptions, and docs.

---

## 3. Proposed Module and File Structure

Following Tymora's modular monolith layering (`api/v1/ + schemas/ → services/ → repositories/ → models/ + database/`):

| File | Role in Stage 4 | Status |
| --- | --- | --- |
| `backend/app/services/reward_service.py` | Pure, DB-free `RewardPolicyRules` value object, `RewardCalculationResult`, and `calculate_reward(...)` | **New** |
| `backend/app/schemas/common.py` *(optional small refactor)* | Shared `UtcDateTime` type extracted from `schemas/wallet.py` so `schemas/wallet.py` and `schemas/policy.py` do not duplicate UTC serialization | **Optional New** *(or import from `schemas/common.py`)* |
| `backend/app/schemas/policy.py` | `PolicyResponse`, `PolicyUpdateRequest` (`StrictInt` + bounds + `extra="forbid"`) | **New** |
| `backend/app/repositories/policy_repository.py` | Add non-committing helpers needed by `PUT /policy` (e.g., `deactivate_policy(session, policy)` and optional open-session check if conflict policy is approved) | **Extended** |
| `backend/app/services/policy_service.py` | Add `get_active_policy_or_error(session)` (strictly read-only) and `update_active_policy(engine, ...)` (atomic `BEGIN IMMEDIATE` versioning + no-op check) | **Extended** |
| `backend/app/api/v1/policy.py` | FastAPI `APIRouter(prefix="/policy", tags=["policy"])` exposing `GET /api/v1/policy` and `PUT /api/v1/policy` | **New** |
| `backend/app/api/v1/router.py` | Register `policy_router` under `/api/v1` | **Extended** |
| `backend/tests/test_reward_engine.py` | Pure unit tests for `reward_service` (zero DB/SQLAlchemy imports) | **New** |
| `backend/tests/test_policy.py` | Integration, concurrency (`threading.Barrier`), read-only `GET`, rollback, and localhost security tests for `/api/v1/policy` | **New** |

No ORM model files (`backend/app/models/*`) or Alembic migrations (`backend/migrations/*`) are modified or created.

---

## 4. Reward Calculator Contract

### 4.1 Pure Value Object (Independent of SQLAlchemy)

The calculator accepts a small immutable value dataclass rather than a `RewardPolicy` ORM instance:

```python
@dataclass(frozen=True, slots=True)
class RewardPolicyRules:
    """Pure, ORM-independent reward calculation rules."""

    earn_ratio_numerator: int
    earn_ratio_denominator: int
    min_earning_interval_seconds: int  # Minimum cumulative active focus threshold
```

**Why not pass `RewardPolicy` ORM directly?**
- Keeps `reward_service.py` decoupled from SQLAlchemy sessions, detached-instance lifecycles, and unrelated policy fields (`id`, `is_active`, `created_at`, `max_balance_seconds`, `credit_expiry_seconds`).
- Enforces clean architectural separation: Stage 4 computes raw earned seconds from focus duration + ratio/threshold; Stage 3's `wallet_service.earn_credits_in_tx()` owns cap clamping (`max_balance_seconds`) and lot expiry (`credit_expiry_seconds`).
- A convenience factory or Stage 5 call site can construct `RewardPolicyRules` directly from a `RewardPolicy` row (`RewardPolicyRules(earn_ratio_numerator=policy.earn_ratio_numerator, ...)`).

### 4.2 Calculation Result & Function Signature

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

### 4.3 Exact Calculation & Validation Rules

1. **Input validation (before calculation):**
   - Reject `total_active_seconds` if `isinstance(total_active_seconds, bool) or not isinstance(total_active_seconds, int) or total_active_seconds < 0` → raise `ValidationError` (`422 VALIDATION_ERROR`).
   - Validate `policy_rules` is an instance of `RewardPolicyRules` (raise `ValidationError` otherwise).
   - Validate `earn_ratio_numerator`, `earn_ratio_denominator`, and `min_earning_interval_seconds` are strict integers (`not bool` and `isinstance(..., int)`) and `>= 1` → raise `ValidationError` (`422 VALIDATION_ERROR`).
2. **Threshold & exact integer arithmetic (zero floats):**
   - If `total_active_seconds < policy_rules.min_earning_interval_seconds`:
     - `threshold_met = False`
     - `raw_reward_seconds = 0`
   - Else (`total_active_seconds >= policy_rules.min_earning_interval_seconds`):
     - `threshold_met = True`
     - `raw_reward_seconds = (total_active_seconds * policy_rules.earn_ratio_numerator) // policy_rules.earn_ratio_denominator`
3. **Reference test vectors (default `2/1` ratio, `60s` threshold):**
   - `0s` → `0s` (`threshold_met=False`)
   - `59s` → `0s` (`threshold_met=False`)
   - `60s` → `120s` (`threshold_met=True`)
   - `90s` → `180s` (`threshold_met=True`)
   - Non-divisible ratio example (`earn_ratio_numerator=1, earn_ratio_denominator=3`, `total_active_seconds=100`, `min=60`) → `(100 * 1) // 3 = 33s` (exact integer floor, no float intermediate).

---

## 5. GET and PUT API Contracts

### 5.1 `GET /api/v1/policy`

- **Purpose:** Return the single active reward policy. Strictly read-only (uses `get_db_session`; never writes or initializes policies during `GET`).
- **Invariant:** Exactly one row in `reward_policies` has `is_active = True`.
  - If `0` or `> 1` active rows exist, log `ERROR` with details and raise `InternalError` (`500 INTERNAL_ERROR`), matching `wallet_service.get_wallet_summary()` and `initialize_default_policy()`.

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

**Error `500 Internal Server Error` (missing or corrupted multiple active policies):**
```json
{
  "error": {
    "code": "INTERNAL_ERROR",
    "message": "Active reward policy is missing or invalid.",
    "details": {}
  }
}
```

### 5.2 `PUT /api/v1/policy`

- **Semantics:** Full-replacement semantics (`PUT`) — **every configurable policy field is required** in the request body so clients cannot accidentally reset omitted fields to defaults or create partial updates (`PATCH` is not exposed).
- **Security Headers:** Requires loopback `Host`, allowed `Origin`/`Sec-Fetch-Site` (for browsers), and `X-Tymora-Request` (`403` otherwise). No `Idempotency-Key` required (matches `API_SPEC.md` §5 endpoint catalogue).
- **Request Schema (`PolicyUpdateRequest`):**
  - `model_config = ConfigDict(extra="forbid")`
  - `earn_ratio_numerator`: `StrictInt`, `>= 1`
  - `earn_ratio_denominator`: `StrictInt`, `>= 1`
  - `max_balance_seconds`: `StrictInt`, `>= 60`
  - `credit_expiry_seconds`: `StrictInt`, `>= 60`
  - `min_earning_interval_seconds`: `StrictInt`, `>= 1` *(minimum cumulative active focus duration threshold in seconds)*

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

**Response `200 OK` (`PolicyResponse` — newly created active policy, or existing active policy unchanged if identical):**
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

**Validation Error `422 Unprocessable Entity` (e.g., `earn_ratio_numerator: true`, `max_balance_seconds: 59`, missing field, or unknown extra field):**
```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "Request validation failed.",
    "details": {
      "errors": [
        {
          "loc": ["body", "max_balance_seconds"],
          "msg": "Input should be greater than or equal to 60",
          "type": "greater_than_or_equal"
        }
      ]
    }
  }
}
```

---

## 6. Policy Versioning and Transaction Flow

### 6.1 Atomic `PUT /api/v1/policy` Flow (`BEGIN IMMEDIATE`)

Inside `policy_service.update_active_policy(engine, payload)` using `with immediate_transaction(engine) as session:`:

1. **Validate inputs at service boundary** (strict non-boolean integers meeting DB bounds) prior to opening `immediate_transaction(engine)` — consistent with Stage 3's pre-transaction boundary pattern.
2. **Acquire SQLite write lock (`BEGIN IMMEDIATE`):**
   - Prevents concurrent `PUT /api/v1/policy` requests from reading the same active policy and racing on deactivation/insertion (no TOCTOU race, no `DEFERRED` lock-upgrade deadlock).
3. **Load current active policy:**
   - Query `policy_repository.list_active_policies(session)`.
   - If `len != 1`, log `ERROR` and raise `InternalError("Active reward policy is missing or invalid.")` (`500`).
4. **Identical-policy no-op check (Recommended Behavior):**
   - Compare the 5 submitted fields (`earn_ratio_numerator`, `earn_ratio_denominator`, `max_balance_seconds`, `credit_expiry_seconds`, `min_earning_interval_seconds`) against the active policy.
   - If all 5 match: return the existing active `RewardPolicy` unchanged (`200 OK`) without mutating `reward_policies` or minting a duplicate version ID.
   - *Trade-off analysis:* Avoids version bloat and `policy_id` churn when users click "Save" unchanged or retry `PUT /api/v1/policy` (preserving natural `PUT` idempotency); the trade-off is that unchanged saves do not generate new timestamped audit rows (see §11 if an explicit audit-every-save policy is preferred instead).
5. **Deactivate old policy and flush BEFORE inserting new active policy:**
   - Set `current_policy.is_active = False` and call `session.flush()` (`policy_repository.deactivate_policy(session, current_policy)`).
   - **Critical SQLite constraint ordering:** `uq_reward_policies_single_active` is checked immediately on SQLite `INSERT` (SQLite has no `DEFERRABLE` unique indexes). Flushing the `UPDATE` (`is_active = 0`) first guarantees `0` active rows exist at the instant the new `is_active = True` row is inserted.
6. **Insert new active policy:**
   - Construct new `RewardPolicy(..., is_active=True, created_at=resolved_now)` and persist via `policy_repository.create_policy(session, new_policy)`.
7. **Commit atomically** on exit of `immediate_transaction(engine)`, or roll back completely on any failure.

### 6.2 Interaction with Historical Sessions, Transactions, and Credit Lots

- **Historical `focus_sessions` & `wallet_transactions`:** Continue referencing `current_policy.id` via foreign keys; `current_policy` rows are never deleted and none of their rate/cap/expiry/threshold columns are modified.
- **Existing `credit_lots`:** Retain their original `initial_seconds`, `remaining_seconds`, and `expires_at`. Policy updates never retroactively shorten or extend existing lot expirations.
- **Wallet Cap Interaction:** `GET /api/v1/wallet` reads the active policy for `max_balance_seconds`. If a new policy lowers `max_balance_seconds` below existing live balance, `wallet_service.earn_credits_in_tx()` safely computes `headroom = max(0, max_balance_seconds - available_balance)` = `0` without destroying existing credits (see §11 regarding whether lowering cap below live balance should be allowed or rejected).

---

## 7. Validation and Error Behavior

| Condition | Layer | HTTP Status | Error Code | Notes |
| --- | --- | --- | --- | --- |
| Negative or `bool` `total_active_seconds`, invalid `RewardPolicyRules` | `reward_service` | `422` *(domain `ValidationError`)* | `VALIDATION_ERROR` | Rejects `True`/`False`, floats, strings, `< 0` duration, `< 1` rules |
| Missing/extra field, `bool`/`float`/`str` in `PUT /policy` JSON, or out-of-range integer (`ratio < 1`, `max_balance < 60`, `expiry < 60`, `min_interval < 1`) | Pydantic `StrictInt` + `policy_service` | `422` | `VALIDATION_ERROR` | Handled by global `RequestValidationError` or domain `ValidationError` handler |
| Invalid `Host`, disallowed `Origin`, bad `Sec-Fetch-Site`, missing `X-Tymora-Request` on `PUT /policy` | `LocalhostSecurityMiddleware` | `403` | `INVALID_HOST` / `ORIGIN_NOT_ALLOWED` / `CSRF_FAILED` / `LOCAL_SERVICE_NOT_ENABLED` | Existing middleware protects `/api/v1/policy` automatically |
| Unsupported HTTP method (`POST`/`DELETE`/`PATCH` `/api/v1/policy`) | Middleware + FastAPI | `403` then `405` | `CSRF_FAILED` / `METHOD_NOT_ALLOWED` | Security middleware runs before method routing |
| `0` or `> 1` active rows in `reward_policies` on `GET` or `PUT` | `policy_service` | `500` | `INTERNAL_ERROR` | Logged at `ERROR`; never falls back to hardcoded defaults |
| *(Conditional — see §11)* Open focus session or cap `<` live balance on `PUT /policy` | `policy_service` | `409` *(if enabled)* | See §11 | Requires explicit decision approval before implementing |

---

## 8. Security Considerations

- `GET /api/v1/policy` is safe (`_SAFE_METHODS`) and strictly read-only; `Host` validation still blocks DNS rebinding (`403 INVALID_HOST`).
- `PUT /api/v1/policy` is in `_ALLOWED_MUTATING_METHODS` and inherits all `ADR-006` protections from `LocalhostSecurityMiddleware`:
  - Allowed loopback `Host` (`127.0.0.1:8000`, `localhost:8000`, etc.).
  - Explicit CORS `Origin` allowlist (`127.0.0.1:5173`, `localhost:5173`), `Sec-Fetch-Site` (`same-origin`/`same-site`), and required `X-Tymora-Request` header for browser calls.
  - Non-browser mutations remain blocked by default (`TYMORA_ALLOW_TRUSTED_LOCAL_SERVICES=false`).
- Policy values are bounded integers (`StrictInt`), preventing boolean coercion and unexpected type injection. No secrets, public bindings, or new middleware rules are introduced.

---

## 9. Testing Matrix

### 9.1 Reward Calculator Unit Tests (`backend/tests/test_reward_engine.py`)
Zero SQLAlchemy / database imports; pure unit tests:
- Threshold & ratio cases (default `2/1`, `60s`): `0s → 0`, `59s → 0`, `60s → 120`, `90s → 180`.
- Large durations (e.g., `14_400s → 28_800s`, `86_400s → 172_800s` — proving calculator does NOT cap at `10_800s`).
- Non-default ratios (`1:1`, `3:2`, `1:3`, `5:4`) and exact integer floor rounding on non-divisible values (e.g., `100 * 1 // 3 == 33`, `61 * 1 // 2 == 30`, `65 * 3 // 2 == 97`).
- Custom `min_earning_interval_seconds` (e.g., `1s`, `300s`: `299s → 0`, `300s → ...`).
- Rejections (`ValidationError` `422`): negative duration (`-1`, `-60`), booleans (`True`, `False`), floats/strings/`None`, invalid `RewardPolicyRules` (`numerator < 1`, `denominator < 1`, `min_earning_interval_seconds < 1`, boolean rule fields).
- Side-effect freedom: verify pure return values and immutability (`FrozenInstanceError` on result/rules).

### 9.2 Policy API & Versioning Tests (`backend/tests/test_policy.py`)
Real temporary SQLite databases via `build_engine()` and Alembic `upgrade head`:
- **`GET /api/v1/policy`:**
  - Returns seeded/active policy with UTC `Z` timestamp and `is_active: true`.
  - Missing active policy (`0` active rows) returns `500 INTERNAL_ERROR` and logs `ERROR`.
  - Corrupted multiple active policies (`> 1` active rows) returns `500 INTERNAL_ERROR` and logs `ERROR`.
  - Strictly read-only: full DB snapshot before/after `GET` is identical (`0` writes, `0` idempotency pruning).
- **`PUT /api/v1/policy`:**
  - Valid replacement creates a new active row (`is_active=True`, new `id`, new `created_at`), marks old row `is_active=False`, and leaves all historical field values (`earn_ratio_*`, `max_balance_seconds`, `credit_expiry_seconds`, `min_earning_interval_seconds`, `created_at`) on the old row unchanged.
  - Historical `focus_sessions.policy_id` and `wallet_transactions.policy_id` references remain valid and earn/audit under their original historical policy (`wallet_service.earn_credits` integration check).
  - Existing `credit_lots` retain their original `expires_at` after `PUT /api/v1/policy` changes `credit_expiry_seconds`.
  - Invalid values rejected with `422 VALIDATION_ERROR`: out-of-range ints (`0` ratio, `max_balance=59`, `credit_expiry=59`, `min_interval=0`), booleans (`true`/`false`), floats/strings, missing fields, unknown extra fields.
  - Atomic rollback: simulated failure after deactivating old policy and before/during inserting new policy leaves old policy active and table unchanged.
  - Concurrent `PUT /api/v1/policy` calls using `threading.Barrier(4)` and 4 independent `build_engine(db_url, busy_timeout_ms=5000)` instances (all futures submitted before collecting, engines disposed in `finally`) preserve **exactly one** `is_active = 1` policy and serialize cleanly without `IntegrityError` or `OperationalError`.
  - Identical-policy `PUT` behavior matches the approved decision (no-op returning existing `id`/`created_at`, or new version if changed).
- **Security (`TestClient`):**
  - Valid localhost `PUT` with `Host`, `Origin`, `Sec-Fetch-Site: same-origin`, and `X-Tymora-Request: 1` returns `200 OK`.
  - Missing `X-Tymora-Request` returns `403 CSRF_FAILED`.
  - Disallowed `Origin` returns `403 ORIGIN_NOT_ALLOWED`.
  - Spoofed `Host` on `GET` or `PUT` returns `403 INVALID_HOST`.
  - Non-browser `PUT` rejected with `403 LOCAL_SERVICE_NOT_ENABLED` in default mode.

---

## 10. Migration Assessment

Verified directly against `backend/app/models/policy.py` and `backend/migrations/versions/89e152c6d99e_initial_v0_1_schema.py`:
- `reward_policies` already contains all 8 columns, all 5 `CHECK` constraints, and `uq_reward_policies_single_active`.
- `focus_sessions.policy_id` and `wallet_transactions.policy_id` FKs already reference `reward_policies.id`.
- **Result: Zero schema changes and zero Alembic migrations are required for Stage 4.**

---

## 11. Risks and Unresolved Design Decisions (Require Owner Sign-Off Before Coding)

Three concrete policy-update edge cases need explicit confirmation before Stage 4 implementation starts, because historical handoff notes and `API_SPEC.md` diverge slightly:

1. **Decision Q1 — Updating Policy While an Open Focus Session Exists:**
   - Earlier Stage 2 handoff notes mentioned `409 ACTIVE_SESSION_EXISTS` on `PUT /api/v1/policy`, whereas `focus_sessions.policy_id` + Stage 3 policy provenance were specifically built so in-flight sessions remain bound to their starting policy.
   - **Option 1A (Recommended — Allow with Provenance):** Allow `PUT /api/v1/policy` at any time; any already-open `FocusSession` (`active`, `paused`, `needs_review`) keeps its start `policy_id` and settles under its original policy, while *newly started* sessions pick up the new active policy.
   - **Option 1B (Block while focus session open):** Reject `PUT /api/v1/policy` with `409 ACTIVE_SESSION_EXISTS` if any `FocusSession` is in `('active', 'paused', 'needs_review')`. (Note: would require deciding whether open `EntertainmentSession` also blocks or not.)

2. **Decision Q2 — Lowering `max_balance_seconds` Below Current Live Wallet Balance:**
   - Earlier Stage 2 handoff notes mentioned `409 POLICY_CAP_BELOW_BALANCE`, which is **not** currently defined in `API_SPEC.md` §4's error code table. Meanwhile, Stage 3's `wallet_service.earn_credits_in_tx()` already handles `available_balance > max_balance_seconds` cleanly via `headroom = max(0, max_balance_seconds - available_balance)`.
   - **Option 2A (Recommended — Allow with Safe Cap Clamping):** Allow lowering `max_balance_seconds` (subject to `>= 60`); existing unexpired credits remain spendable and new earnings yield `0` (forfeited) until balance drops below the new cap. Avoids trapping users out of lowering their cap and introduces no new error code.
   - **Option 2B (Reject with 409):** First materialize overdue expiry inside `BEGIN IMMEDIATE`, check live balance, and reject if `new_max_balance_seconds < available_balance` (either adding `POLICY_CAP_BELOW_BALANCE` to `API_SPEC.md` or returning `409 INVALID_STATE_TRANSITION`).

3. **Decision Q3 — Identical `PUT /api/v1/policy` Submission:**
   - **Option 3A (Recommended — No-Op):** If all 5 configurable fields match the active policy, return `200 OK` with the existing active `RewardPolicy` unchanged (prevents duplicate version rows and preserves `PUT` idempotency).
   - **Option 3B (Always Version):** Always deactivate and create a new `RewardPolicy` row even when all 5 values are identical.

*(Note on `UtcDateTime` sharing: extracting `UtcDateTime` from `schemas/wallet.py` into `schemas/common.py` is purely internal code hygiene with zero API/schema impact.)*

---

## 12. Stage 4 Definition of Done

Stage 4 implementation will be complete when:
- `reward_service.py` calculates exact integer rewards purely from `RewardPolicyRules` with full input validation and zero DB dependencies.
- `GET /api/v1/policy` is strictly read-only and handles `0` / `> 1` active policy errors identically to `wallet_service`.
- `PUT /api/v1/policy` executes atomically inside `BEGIN IMMEDIATE`, preserves historical policies/sessions/transactions/lot expiries, handles identical updates and approved conflict rules per owner sign-off, and passes all localhost security checks.
- `test_reward_engine.py`, `test_policy.py`, and full regression suite (`test_core.py`, `test_database.py`, `test_idempotency.py`, `test_lifespan_and_dependencies.py`, `test_security.py`, `test_wallet.py`) pass locally.
- `pip check` is clean, `alembic check` reports no new upgrade operations (zero new migrations), and Stage 4 docs (`API_SPEC.md`, `FEATURE_BACKLOG.md`, `FEATURE_LOG.md`, `IMPLEMENTATION_STATUS.md`, `CHANGELOG.md`, `TEST_PLAN.md`, `TEST_RESULTS.md`, `CURRENT_HANDOFF.md`) are updated in the Stage 4 implementation PR.

---

## 13. Proposed Implementation Sequence (After Proposal Approval)

1. Create Stage 4 implementation branch (`feat/005-milestone2-stage4-reward-policy`) from latest `main`.
2. Extract shared `UtcDateTime` to `backend/app/schemas/common.py` (updating `schemas/wallet.py` import cleanly).
3. Implement `backend/app/services/reward_service.py` and unit tests in `backend/tests/test_reward_engine.py`.
4. Implement `backend/app/schemas/policy.py`, extend `policy_repository.py` and `policy_service.py`, and expose `GET`/`PUT /api/v1/policy` via `backend/app/api/v1/policy.py` and `router.py`.
5. Implement `backend/tests/test_policy.py` (integration, `threading.Barrier` concurrency, rollback, read-only GET, and security tests).
6. Run `pytest -v`, `pip check`, and temporary-DB `alembic upgrade head` + `alembic check`.
7. Update `API_SPEC.md` and Stage 4 implementation/testing/handoff docs, then open the Stage 4 implementation PR for review.
