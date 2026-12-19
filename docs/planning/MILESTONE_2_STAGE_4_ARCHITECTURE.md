# Tymora — Milestone 2 Stage 4 Architecture Proposal
# Reward Calculation Engine & Policy Configuration (`FEAT-004`)

> **Status:** Updated with Owner Decision Q1 (Immediate Policy Application) — Pending Final Review & Implementation Authorization  
> **Repository:** `lovshikvinnu/Tymora` · **Base Branch:** `main` (`788a98f162719931a8bfe61305050bc14f6252c75e9f84eb7e7724036076d283`)  
> **PR:** `#5` (`docs/005-milestone2-stage4-architecture`, planning & architecture specification only — zero code or migration changes in this PR)

---

## 1. Objective and Scope

Stage 4 implements **`FEAT-004` (Reward Calculation Engine & Policy Configuration)** on top of the merged Stage 1–3 backend foundations, incorporating the repository owner's **Decision Q1 (Immediate Policy Application)**:

- **In Scope (Stage 4 Only):**
  1. A **pure, deterministic, side-effect-free reward calculation engine** converting integer active focus seconds into raw integer reward seconds using policy rules, with zero database, SQLAlchemy, or wallet-accounting dependencies.
  2. **`GET /api/v1/policy`**: Strictly read-only endpoint returning the single active `RewardPolicy` (raising `500 INTERNAL_ERROR` and logging if zero or multiple active policies exist).
  3. **`PUT /api/v1/policy`**: Atomic, localhost-secured policy replacement endpoint inside `BEGIN IMMEDIATE` that:
     - handles identical-policy submissions as a no-op (`200 OK`),
     - deactivates the previous active policy and inserts the new active policy,
     - **immediately reassigns all existing non-terminal focus sessions** (`status IN ('active', 'paused', 'needs_review')`) to the new policy ID (preserving `completed`/`cancelled` sessions, `wallet_transactions`, `credit_lots`, balances, and `expires_at` timestamps unchanged), and
     - *(pending §10/§11 sign-off on Migration `0003`)* records an append-only policy reassignment audit entry for each reassigned non-terminal session.
  4. Comprehensive unit, integration, reassignment, rollback, concurrency, and security tests for the reward calculator and policy endpoints, followed by Stage 4 documentation synchronization upon implementation approval.

- **Explicitly Out of Scope (Deferred to Later Stages / Milestones):**
  - Focus session lifecycle, segments, completion, recovery, or `needs_review` resolution endpoints (**Stage 5 / `FEAT-003`**).
  - Entertainment sessions, FIFO spending allocation, and overdraft settlement (**Milestone 3 / `FEAT-005` spend & `FEAT-006`**).
  - Dashboard UI (**Milestone 4 / `FEAT-007`**).
  - Duplicating wallet cap clamping, credit lot creation, or expiry materialization inside the reward calculator (already owned by Stage 3's `wallet_service.earn_credits` / `earn_credits_in_tx`).

---

## 2. Existing Architecture and Current-State Findings

Inspection of `main` (`788a98f162719931a8bfe61305050bc14f6252c75e9f84eb7e7724036076d283`) confirms the following baseline:

1. **ORM Models (`backend/app/models/policy.py` & `backend/app/models/focus.py`):**
   - `RewardPolicy` (`reward_policies`) has `id`, `earn_ratio_numerator` (`>= 1`), `earn_ratio_denominator` (`>= 1`), `max_balance_seconds` (`>= 60`), `credit_expiry_seconds` (`>= 60`), `min_earning_interval_seconds` (`>= 1`), `is_active`, `created_at`, and partial unique index `uq_reward_policies_single_active` (`WHERE is_active = 1` / `true`).
   - `FocusSession` (`focus_sessions`) has `policy_id` (`NOT NULL`, `FOREIGN KEY -> reward_policies(id)`), `status IN ('active', 'paused', 'needs_review', 'completed', 'cancelled')`, and partial unique index `uq_focus_sessions_single_open` enforcing at most one non-terminal session (`active`, `paused`, `needs_review`) at a time.
   - **Important Provenance Finding:** `focus_sessions.policy_id` stores only the **currently assigned** policy ID, not its assignment history. Overwriting `focus_sessions.policy_id` in place during `PUT /api/v1/policy` erases prior policy assignment history from the database unless an append-only reassignment audit table is added (assessed in §6.3 and §10).

2. **Existing Policy Repository & Startup Service:**
   - `backend/app/repositories/policy_repository.py` provides non-committing `get_policy_by_id`, `count_policies`, `list_active_policies`, `get_active_policy`, and `create_policy`.
   - `backend/app/services/policy_service.py` defines `DEFAULT_EARN_RATIO_NUMERATOR = 2`, `DEFAULT_EARN_RATIO_DENOMINATOR = 1`, `DEFAULT_MAX_BALANCE_SECONDS = 10_800`, `DEFAULT_CREDIT_EXPIRY_SECONDS = 172_800`, `DEFAULT_MIN_EARNING_INTERVAL_SECONDS = 60`, and `initialize_default_policy(engine)` inside `immediate_transaction(engine)`.

3. **Stage 3 Wallet Integration Boundary (`backend/app/services/wallet_service.py`):**
   - `earn_credits()` / `earn_credits_in_tx()` validates `focus_session_id` and `policy_id` as UUIDv4 before DB access, verifies `focus_session.policy_id == policy_id` (`400 INVALID_REQUEST` on mismatch), materializes overdue expiry, enforces `policy.max_balance_seconds` cap headroom (`headroom = max(0, max_balance_seconds - available_balance)`), forfeits excess, and creates positive `earn` transactions + `credit_lots` (`expires_at = created_at + policy.credit_expiry_seconds`).
   - Because `earn_credits` checks `focus_session.policy_id == policy_id`, reassigning non-terminal `focus_sessions.policy_id` to `new_policy.id` atomically inside `PUT /api/v1/policy` guarantees that when those sessions later complete in Stage 5, they settle under the new policy without violating Stage 3 provenance checks.

4. **Security & Exceptions (`backend/app/core/`):**
   - `LocalhostSecurityMiddleware` enforces `Host`, `Origin`/`Referer`, `Sec-Fetch-Site`, and `X-Tymora-Request` (`403` on failure) for all `PUT` requests, plus strict CORS allowlisting.
   - `exceptions.py` provides `BadRequestError` (`400`), `ForbiddenError` (`403`), `NotFoundError` (`404`), `ConflictError` (`409`), `ValidationError` (`422`), `InternalError` (`500`), and uniform `error_envelope()` serialization.

5. **Ambiguity Finding — `min_earning_interval_seconds` Naming vs. Spec:**
   - The column `reward_policies.min_earning_interval_seconds` sounds like a cooldown interval or periodic step, whereas `ADR-003`, `REQUIREMENTS.md` (`FR-06`), `FEATURE_BACKLOG.md` (`FEAT-004`), `API_SPEC.md` (§6.1), and `DATABASE.md` (§4.3) all consistently define it as the **minimum cumulative active focus duration threshold** (`total_active_seconds >= threshold`, default `60`s): `< 60s` yields `0` reward, while `>= 60s` earns on **all** exact active integer seconds (`total_active_seconds * num // den`).
   - **Resolution:** Keep the column and API field name `min_earning_interval_seconds` unchanged (zero column rename) and document its exact cumulative-threshold semantics in code docstrings, OpenAPI schema descriptions, and docs.

---

## 3. Proposed Module and File Structure

Following Tymora's modular monolith layering (`api/v1/ + schemas/ → services/ → repositories/ → models/ + database/`):

| File | Role in Stage 4 | Status |
| --- | --- | --- |
| `backend/app/services/reward_service.py` | Pure, DB-free `RewardPolicyRules` value object, `RewardCalculationResult`, and `calculate_reward(...)` | **New** |
| `backend/app/schemas/common.py` *(optional small refactor)* | Shared `UtcDateTime` type extracted from `schemas/wallet.py` to avoid duplication | **Optional New** |
| `backend/app/schemas/policy.py` | `PolicyResponse`, `PolicyUpdateRequest` (`StrictInt` + bounds + `extra="forbid"`) | **New** |
| `backend/app/models/focus.py` *(if audit table approved)* | Add `FocusSessionPolicyAudit` ORM model (`cascade="save-update, merge"` on `FocusSession`) | **Conditional (§10/§11)** |
| `backend/migrations/versions/0003_focus_policy_reassignment_audit.py` *(if audit table approved)* | Create `focus_session_policy_audits` table & index | **Conditional (§10/§11)** |
| `backend/app/repositories/policy_repository.py` | Non-committing helpers: `deactivate_policy`, `list_non_terminal_focus_sessions`, `reassign_focus_session_policy`, and `create_policy_reassignment_audit` *(if approved)* | **Extended** |
| `backend/app/services/policy_service.py` | `get_active_policy_or_error(session)` (strictly read-only) and `update_active_policy(engine, ...)` (atomic `BEGIN IMMEDIATE` versioning + no-op + non-terminal session reassignment + audit) | **Extended** |
| `backend/app/api/v1/policy.py` | FastAPI `APIRouter(prefix="/policy", tags=["policy"])` exposing `GET /api/v1/policy` and `PUT /api/v1/policy` | **New** |
| `backend/app/api/v1/router.py` | Register `policy_router` under `/api/v1` | **Extended** |
| `backend/tests/test_reward_engine.py` | Pure unit tests for `reward_service` (zero DB/SQLAlchemy imports) | **New** |
| `backend/tests/test_policy.py` | Integration, reassignment, rollback, `threading.Barrier` concurrency, read-only `GET`, and security tests | **New** |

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
  - If `0` or `> 1` active rows exist, log `ERROR` with details and raise `InternalError` (`500 INTERNAL_ERROR`), matching `wallet_service.get_wallet_summary()`.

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

- **Semantics:** Full-replacement semantics (`PUT`) — **every configurable policy field is required** in the request body (`PATCH` is not exposed).
- **Security Headers:** Requires loopback `Host`, allowed `Origin`/`Sec-Fetch-Site` (for browsers), and `X-Tymora-Request` (`403` otherwise). No `Idempotency-Key` required (matches `API_SPEC.md` §5 endpoint catalogue).
- **Side Effects (on non-identical update):** Creates new active policy version, deactivates previous active policy, immediately switches all existing non-terminal focus sessions (`active`, `paused`, `needs_review`) to the new policy ID (and writes policy reassignment audit records if approved), leaving `completed`/`cancelled` focus sessions, `wallet_transactions`, `credit_lots`, balances, and `expires_at` timestamps untouched.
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

**Response `200 OK` (`PolicyResponse` — newly created active policy, or existing active policy unchanged on no-op):**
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

## 6. Policy Versioning, Session Reassignment, and Transaction Flow

### 6.1 Atomic `PUT /api/v1/policy` Transaction Sequence (`BEGIN IMMEDIATE`)

Executed inside `policy_service.update_active_policy(engine, payload)` using `with immediate_transaction(engine) as session:`:

1. **Validate the submitted policy** (strict non-boolean integers meeting DB bounds) prior to entering `immediate_transaction(engine)` — consistent with Stage 3's pre-transaction validation pattern.
2. **Acquire SQLite write lock (`BEGIN IMMEDIATE`)** and **load/validate the current active policy**:
   - Query `policy_repository.list_active_policies(session)`.
   - If `len != 1`, log `ERROR` and raise `InternalError("Active reward policy is missing or invalid.")` (`500`).
3. **Handle the identical-policy no-op case (Decision Q3):**
   - Compare all 5 submitted fields (`earn_ratio_numerator`, `earn_ratio_denominator`, `max_balance_seconds`, `credit_expiry_seconds`, `min_earning_interval_seconds`) against the active policy.
   - If identical: return the existing active `RewardPolicy` unchanged (`200 OK`) — no deactivation, no new policy row, no focus session reassignment, and no audit row.
4. **Deactivate and flush the previous policy:**
   - Set `current_policy.is_active = False` and flush (`policy_repository.deactivate_policy(session, current_policy)`).
   - **Critical SQLite flush ordering:** `uq_reward_policies_single_active` is evaluated immediately on `INSERT` in SQLite. Flushing `is_active = False` first guarantees `0` active rows exist before inserting the new active policy.
5. **Create and flush the new active policy:**
   - Insert `RewardPolicy(..., is_active=True, created_at=resolved_now)` and flush (`policy_repository.create_policy(session, new_policy)`).
6. **Reassign all non-terminal focus sessions to the new policy ID (and record reassignment audit):**
   - Query all `FocusSession` rows with `status IN ('active', 'paused', 'needs_review')` (ordered deterministically by `created_at ASC, id ASC`).
   - For each non-terminal session where `session_row.policy_id != new_policy.id`:
     - Capture `previous_policy_id = session_row.policy_id`.
     - Update `session_row.policy_id = new_policy.id` and `session_row.updated_at = resolved_now`.
     - *(If audit table approved in §10/§11)* Insert an immutable `FocusSessionPolicyAudit` row (`focus_session_id`, `previous_policy_id`, `new_policy_id`, `reason="policy_updated_immediate_application"`, `reassigned_at=resolved_now`, `created_at=resolved_now`).
   - Flush updates/audits.
7. **Commit atomically:**
   - Exiting `immediate_transaction(engine)` flushes and commits all changes together. Any failure at any step rolls back the entire transaction—including policy deactivation, new policy creation, session reassignment, and audit entries.

### 6.2 Effect on Existing Sessions, Transactions, Credit Lots, and New Sessions

- **Non-terminal focus sessions (`active`, `paused`, `needs_review`):** Immediately switch to `new_policy.id` inside the same `BEGIN IMMEDIATE` transaction. Future completion/review (`Stage 5`) and `wallet_service.earn_credits_in_tx()` will evaluate the session against `new_policy` (rate, threshold, wallet cap, and expiry duration).
- **Terminal focus sessions (`completed`, `cancelled`):** Not touched; retain their existing `policy_id` forever.
- **New focus sessions:** Assigned the current active policy (`new_policy.id`) at start.
- **Existing `wallet_transactions`, `credit_lots`, wallet balances, and `expires_at` timestamps:** Completely unchanged; no ledger entries, lots, or expiry timestamps are modified or materialized by `PUT /api/v1/policy`.

### 6.3 Architecture Assessment: Append-Only Policy Reassignment Audit Table

Because `focus_sessions.policy_id` stores only the **currently assigned** policy ID, immediate reassignment overwrites `policy_id` in place (`P1 → P2`). Without an audit record:
- There is no database record of which policy a session originally started under (`P1`), when it was switched (`reassigned_at`), or why (`reason`).
- If a session spans multiple policy updates (`P1 → P2 → P3`) or enters `needs_review` under `P1` and is resolved under `P2`, inspecting `focus_sessions` alone cannot explain why the eventual reward differed from `P1` (consistent with why `focus_session_review_audits` exists in `ADR-008` for `needs_review` duration adjustments).

**Assessment Result:**
- **An append-only policy reassignment audit table (`focus_session_policy_audits`) IS necessary** to preserve complete assignment history (`previous_policy_id`, `new_policy_id`, `focus_session_id`, `reassigned_at`, `reason`) in the database.
- Adding this table **requires an Alembic schema migration (`0003`)** (detailed in §10).
- *(Alternative if the owner explicitly chooses to defer historical reassignment persistence: skip the table and rely solely on `focus_sessions.policy_id` + structured `INFO` application logs, accepting permanent loss of prior `policy_id` history in SQLite; flagged in §11.)*

---

## 7. Validation and Error Behavior

| Condition | Layer | HTTP Status | Error Code | Notes |
| --- | --- | --- | --- | --- |
| Negative or `bool` `total_active_seconds`, invalid `RewardPolicyRules` | `reward_service` | `422` *(domain `ValidationError`)* | `VALIDATION_ERROR` | Rejects `True`/`False`, floats, strings, `< 0` duration, `< 1` rules |
| Missing/extra field, `bool`/`float`/`str` in `PUT /policy` JSON, or out-of-range integer (`ratio < 1`, `max_balance < 60`, `expiry < 60`, `min_interval < 1`) | Pydantic `StrictInt` + `policy_service` | `422` | `VALIDATION_ERROR` | Handled by global `RequestValidationError` or domain `ValidationError` handler |
| Invalid `Host`, disallowed `Origin`, bad `Sec-Fetch-Site`, missing `X-Tymora-Request` on `PUT /policy` | `LocalhostSecurityMiddleware` | `403` | `INVALID_HOST` / `ORIGIN_NOT_ALLOWED` / `CSRF_FAILED` / `LOCAL_SERVICE_NOT_ENABLED` | Existing middleware protects `/api/v1/policy` automatically |
| Unsupported HTTP method (`POST`/`DELETE`/`PATCH` `/api/v1/policy`) | Middleware + FastAPI | `403` then `405` | `CSRF_FAILED` / `METHOD_NOT_ALLOWED` | Security middleware runs before method routing |
| `0` or `> 1` active rows in `reward_policies` on `GET` or `PUT` | `policy_service` | `500` | `INTERNAL_ERROR` | Logged at `ERROR`; never falls back to hardcoded defaults |
| *(Conditional — see Q2 in §11)* Lowering `max_balance_seconds` below live wallet balance | `policy_service` | `200` *(recommended)* or `409` *(if Option 2B chosen)* | See §11 | Under recommended Option 2A, allowed cleanly via Stage 3 cap clamping |

---

## 8. Security Considerations

- `GET /api/v1/policy` is safe (`_SAFE_METHODS`) and strictly read-only; `Host` validation blocks DNS rebinding (`403 INVALID_HOST`).
- `PUT /api/v1/policy` is in `_ALLOWED_MUTATING_METHODS` and inherits all `ADR-006` protections from `LocalhostSecurityMiddleware`:
  - Allowed loopback `Host` (`127.0.0.1:8000`, `localhost:8000`, etc.).
  - Explicit CORS `Origin` allowlist (`127.0.0.1:5173`, `localhost:5173`), `Sec-Fetch-Site` (`same-origin`/`same-site`), and required `X-Tymora-Request` header for browser calls.
  - Non-browser mutations remain blocked by default (`TYMORA_ALLOW_TRUSTED_LOCAL_SERVICES=false`).
- Policy values use `StrictInt`, rejecting boolean coercion (`True`/`False`) and non-integer inputs.
- `focus_session_policy_audits` (if approved) uses `cascade="save-update, merge"` and FK restriction (`no ON DELETE CASCADE`), with zero update/delete endpoints or repository methods—matching `focus_session_review_audits`.

---

## 9. Testing Matrix

### 9.1 Reward Calculator Unit Tests (`backend/tests/test_reward_engine.py`)
Zero SQLAlchemy / database imports; pure unit tests:
- Threshold & ratio cases (default `2/1`, `60s`): `0s → 0`, `59s → 0`, `60s → 120`, `90s → 180`.
- Large durations (e.g., `14_400s → 28_800s`, `86_400s → 172_800s` — proving calculator does NOT cap at `10_800s`).
- Non-default ratios (`1:1`, `3:2`, `1:3`, `5:4`) and exact integer floor rounding (`100 * 1 // 3 == 33`, `61 * 1 // 2 == 30`, `65 * 3 // 2 == 97`).
- Custom `min_earning_interval_seconds` (`1s`, `300s`: `299s → 0`, `300s → ...`).
- Rejections (`ValidationError` `422`): negative duration (`-1`, `-60`), booleans (`True`, `False`), floats/strings/`None`, invalid `RewardPolicyRules` (`< 1` or boolean rule fields).
- Side-effect freedom & immutability (`FrozenInstanceError` on `RewardPolicyRules` and `RewardCalculationResult`).

### 9.2 Policy API, Reassignment, Rollback & Concurrency Tests (`backend/tests/test_policy.py`)
Real temporary SQLite databases via `build_engine()` and Alembic `upgrade head`:
- **`GET /api/v1/policy`:**
  - Returns active policy with UTC `Z` timestamp and `is_active: true`.
  - Missing active policy (`0` active rows) or multiple active policies (`> 1`) returns `500 INTERNAL_ERROR` and logs `ERROR`.
  - Strictly read-only: full DB snapshot before/after `GET` is identical (`0` writes, `0` idempotency pruning).
- **`PUT /api/v1/policy` Versioning & Validation:**
  - Valid replacement creates a new active row (`is_active=True`, new `id`, new `created_at`), marks old row `is_active=False`, and leaves all historical policy columns on the old row unchanged.
  - Identical-policy `PUT` returns `200 OK` with existing `id` and `created_at`, performs zero DB writes, creates zero reassignment audit rows, and preserves existing `focus_sessions.policy_id`.
  - Invalid values rejected with `422 VALIDATION_ERROR`: out-of-range ints (`0` ratio, `max_balance=59`, `credit_expiry=59`, `min_interval=0`), booleans (`true`/`false`), floats/strings, missing fields, extra unknown fields.
- **Immediate Policy Reassignment & Provenance:**
  - Non-terminal sessions in **`active`**, **`paused`**, and **`needs_review`** statuses immediately switch `policy_id` to `new_policy.id` upon `PUT /api/v1/policy` (and write one `FocusSessionPolicyAudit` row per policy switch recording `previous_policy_id`, `new_policy_id`, `focus_session_id`, `reassigned_at`, and `reason`).
  - Multiple sequential `PUT /api/v1/policy` updates across a single non-terminal session (`P1 → P2 → P3`) update `focus_sessions.policy_id` to `P3` and preserve the full ordered chain in `focus_session_policy_audits` (`P1 → P2`, `P2 → P3`).
  - Terminal sessions (**`completed`** and **`cancelled`**) retain their original `policy_id` and receive zero reassignment audit rows.
  - Existing `wallet_transactions`, `credit_lots` (`initial_seconds`, `remaining_seconds`, `expires_at`), and available wallet balance remain bit-for-bit unchanged before and after `PUT /api/v1/policy`.
  - Stage 3 integration: after reassigning an open session from `P1` to `P2`, `wallet_service.earn_credits(..., policy_id=P1.id)` is rejected (`400 INVALID_REQUEST`), while `earn_credits(..., policy_id=P2.id)` succeeds using `P2`'s `max_balance_seconds` and `credit_expiry_seconds`; meanwhile a `completed` historical session still validates against `P1.id`.
- **Atomic Rollback:**
  - Simulated failure **after** deactivating `P1` / inserting `P2` and **during** non-terminal session reassignment or audit insertion rolls back completely: `P1` remains `is_active=True`, `P2` does not exist, `focus_sessions.policy_id` remains `P1.id`, and `focus_session_policy_audits` has zero new rows.
- **Concurrency (`threading.Barrier(4)` + 4 independent `build_engine(db_url, busy_timeout_ms=5000)` instances):**
  - 4 concurrent `PUT /api/v1/policy` updates with an open non-terminal focus session serialize cleanly via `BEGIN IMMEDIATE`: exactly **1** `is_active = 1` policy exists at the end, the non-terminal session's final `policy_id` matches the winning active `RewardPolicy.id`, completed/cancelled sessions remain on `P0.id`, and `focus_session_policy_audits` forms a consistent `P0 → ... → P_final` chain without gaps or duplicates.
  - Concurrent `PUT /api/v1/policy` + `wallet_service.earn_credits` serialize cleanly without reading an inconsistent half-reassigned state.
- **Security (`TestClient`):**
  - Valid localhost `PUT` with `Host`, `Origin`, `Sec-Fetch-Site: same-origin`, and `X-Tymora-Request: 1` returns `200 OK`.
  - Missing `X-Tymora-Request` returns `403 CSRF_FAILED`; disallowed `Origin` returns `403 ORIGIN_NOT_ALLOWED`; spoofed `Host` returns `403 INVALID_HOST`; non-browser `PUT` rejected with `403 LOCAL_SERVICE_NOT_ENABLED` in default mode.

---

## 10. Migration Assessment

### 10.1 Existing Schema Coverage
- `reward_policies` already contains all 8 columns, all 5 `CHECK` constraints, and `uq_reward_policies_single_active`. No changes to `reward_policies`, `focus_sessions`, `wallet_transactions`, or `credit_lots` are required.

### 10.2 Minimum Proposed Schema Change for Reassignment Auditability
To preserve complete policy reassignment history when `PUT /api/v1/policy` overwrites `focus_sessions.policy_id`, **one new Alembic migration (`0003_focus_policy_reassignment_audit`) is required** to create an append-only table `focus_session_policy_audits`:

| Column | SQLAlchemy Type | SQLite Type | Constraints | Notes |
| --- | --- | --- | --- | --- |
| `id` | `Uuid` | `CHAR(36)` | `PRIMARY KEY` | UUIDv4 |
| `focus_session_id` | `Uuid` | `CHAR(36)` | `NOT NULL`, `FOREIGN KEY -> focus_sessions(id)` | Restricts parent deletion (append-only protection) |
| `previous_policy_id` | `Uuid` | `CHAR(36)` | `NOT NULL`, `FOREIGN KEY -> reward_policies(id)` | Policy assigned prior to update |
| `new_policy_id` | `Uuid` | `CHAR(36)` | `NOT NULL`, `FOREIGN KEY -> reward_policies(id)` | Newly active policy assigned |
| `reason` | `String(64)` | `VARCHAR(64)` | `NOT NULL` | e.g., `policy_updated_immediate_application` |
| `reassigned_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC timestamp matching `new_policy.created_at` |
| `created_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |

- **Constraints & Indexes:**
  - `CHECK (previous_policy_id != new_policy_id)` (`ck_focus_policy_audits_distinct_policies`)
  - `INDEX ix_focus_policy_audits_session ON (focus_session_id, reassigned_at, created_at)`
- **Migration Characteristics:**
  - Purely additive (`op.create_table` + `create_index` only; touches zero existing tables or historical rows).
  - Fully reversible (`downgrade()` drops the index and table) and works cleanly in both online and offline Alembic modes without altering Migration `0001` or `0002`.
- *(Note: If the owner explicitly chooses NOT to add this audit table, then Stage 4 requires zero migrations, at the trade-off documented in §6.3 and §11.)*

---

## 11. Risks and Open Design Decisions (Require Owner Sign-Off Before Coding)

With **Decision Q1 resolved** (Option A: Immediate Policy Application), three items require explicit confirmation before Stage 4 implementation starts:

1. **Decision Q2 (Reassessed) — Lowering `max_balance_seconds` Below Current Live Wallet Balance:**
   - **Impact of Q1:** Because non-terminal focus sessions (`active`, `paused`, `needs_review`) now switch immediately to `new_policy`, lowering `max_balance_seconds` below current live balance (e.g., live balance `7,200s`, new cap `3,600s`) means:
     - Existing `credit_lots` (`7,200s`) remain spendable and keep their original `expires_at`.
     - However, the reassigned in-flight focus session will no longer retain the older, higher cap and will receive `0` credits (`headroom = 0`, 100% forfeited) if completed before credits are spent or expire.
   - **Option 2A (Recommended — Allow with Safe Cap Clamping):** Allow lowering `max_balance_seconds` (`>= 60`). Stage 3's `wallet_service.earn_credits_in_tx()` already computes `headroom = max(0, max_balance_seconds - available_balance)` safely; existing credits are never destroyed, users are never trapped out of tightening an overly high cap while holding unspent credits, `PUT /api/v1/policy` stays completely free of wallet ledger mutations (no `materialize_expired_lots` side effect), and no unapproved error code is introduced. *Mitigation:* Future dashboard (`FEAT-007`) displays a warning when `new_max_balance < available_balance` or an open focus session exists.
   - **Option 2B (Reject with `409`):** Materialize overdue expirations inside `PUT /api/v1/policy`, compute live balance, and reject with `409` (`POLICY_CAP_BELOW_BALANCE` added to `API_SPEC.md`, or `409 INVALID_STATE_TRANSITION`) when `new_max_balance_seconds < available_balance`. Trade-off: forces `PUT /policy` to perform wallet expiry mutations and prevents tightening the cap until credits drain or expire.

2. **Decision Q3 (Reaffirmed) — Identical `PUT /api/v1/policy` Submission:**
   - **Option 3A (Recommended — No-Op):** If all 5 configurable fields match the current active policy, return `200 OK` with the existing active `RewardPolicy` unchanged.
   - **Why Q1 reinforces Q3:** Under Immediate Policy Application, minting redundant identical versions would needlessly mutate `focus_sessions.policy_id` and pollute `focus_session_policy_audits` with no-op reassignment records. No concrete defect was found with Option 3A.

3. **Decision Q4 (New from Q1 Audit Analysis) — Policy Reassignment Audit Table (`Migration 0003`):**
   - **Option 4A (Recommended — Add `focus_session_policy_audits` via Migration `0003`):** Preserves complete append-only provenance (`previous_policy_id`, `new_policy_id`, `focus_session_id`, `reassigned_at`, `reason`) whenever an in-flight session switches policies.
   - **Option 4B (Defer Audit Table / Zero Migration):** Update `focus_sessions.policy_id` in place and emit structured `INFO` logs only, accepting that prior `policy_id` history is not retained in SQLite.

---

## 12. Stage 4 Definition of Done

Stage 4 implementation will be complete when:
- `reward_service.py` calculates exact integer rewards purely from `RewardPolicyRules` with full input validation and zero DB dependencies.
- `GET /api/v1/policy` is strictly read-only and handles `0` / `> 1` active policy errors identically to `wallet_service`.
- `PUT /api/v1/policy` executes atomically inside `BEGIN IMMEDIATE`, handles identical-policy no-op, deactivates/creates policies cleanly, immediately reassigns all non-terminal focus sessions (`active`, `paused`, `needs_review`) while preserving terminal sessions and all wallet transactions/lots/balances/expiries, persists `focus_session_policy_audits` (if Q4 = Option 4A approved), and passes all localhost security checks.
- `test_reward_engine.py`, `test_policy.py`, and full regression suite pass locally; `pip check` is clean; Alembic `upgrade head` and `alembic check` pass cleanly (including Migration `0003` if Q4 = Option 4A approved).
- Normative docs (`API_SPEC.md`, `DATABASE.md`, `FEATURE_BACKLOG.md`, `FEATURE_LOG.md`, `IMPLEMENTATION_STATUS.md`, `CHANGELOG.md`, `TEST_PLAN.md`, `TEST_RESULTS.md`, `CURRENT_HANDOFF.md`) are updated in the Stage 4 implementation PR.

---

## 13. Proposed Implementation Sequence (After Proposal Approval)

1. Create Stage 4 implementation branch (`feat/005-milestone2-stage4-reward-policy`) from latest `main`.
2. *(If Q4 = Option 4A approved)* Add `FocusSessionPolicyAudit` in `backend/app/models/focus.py` and Alembic migration `0003_focus_policy_reassignment_audit.py`; verify `upgrade head`, `check`, and `downgrade -1` / `upgrade head`.
3. Extract shared `UtcDateTime` to `backend/app/schemas/common.py` (updating `schemas/wallet.py` cleanly).
4. Implement `backend/app/services/reward_service.py` and unit tests in `backend/tests/test_reward_engine.py`.
5. Implement `backend/app/schemas/policy.py`, extend `policy_repository.py` and `policy_service.py` (atomic versioning + non-terminal session reassignment + audit), and expose `GET`/`PUT /api/v1/policy` via `backend/app/api/v1/policy.py` and `router.py`.
6. Implement `backend/tests/test_policy.py` (including reassignment, rollback, `threading.Barrier` concurrency, read-only `GET`, and security tests).
7. Run `pytest -v`, `pip check`, and temporary-DB `alembic upgrade head` + `alembic check`.
8. Update normative Stage 4 docs (`API_SPEC.md`, `DATABASE.md`, etc.) and open the Stage 4 implementation PR for review.
