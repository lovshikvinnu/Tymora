# Tymora — Milestone 2 Stage 5 Architecture Decision Record (`FEAT-003`)

> **Status:** Accepted Architecture Decision Record — owner decisions `Q1`–`Q6` approved, review corrections incorporated, and Stage 5 implementation merged via PR `#8`; Milestone 2 integration/regression hardening subsequently merged via PR `#9`.  
> **Feature ID:** `FEAT-003` — Manual Focus Sessions, Segments & Audited Recovery Review  
> **Architecture Baseline at Proposal Time:** `main` @ `b0b391235336fda78ff0d05a2827c1c33d757ccbbada7b934f9f45e4c85ba8a3` (Stage 4 PR `#6` merged)  
> **Implementation Record:** Stage 5 implementation merged through PR `#8` (merge commit `2868078526ff793600fdff1316bd882114721c69b5a7687644c0436e25b9b394`); Stage 6 integration/regression hardening merged through PR `#9` (merge commit `dd6355fc88ddc7703eaee49581aa86d22c387a008c3d81ba75760483fd9eeb57`).

---

## 1. Executive Summary and Scope

Stage 5 delivers the **manual focus session lifecycle, interrupted recovery, audited review, and persisted focus-duration bounds (`FEAT-003`)** on top of the completed Stage 3 wallet ledger and Stage 4 reward/policy engine.

### In Scope (Stage 5)
1. Focus session REST endpoints under `/api/v1/sessions`:
   - `POST /api/v1/sessions` (start)
   - `GET /api/v1/sessions` (paginated list)
   - `GET /api/v1/sessions/current` (current non-terminal session)
   - `GET /api/v1/sessions/{session_id}` (detail with segments, review audits & policy audits)
   - `POST /api/v1/sessions/{session_id}/pause`
   - `POST /api/v1/sessions/{session_id}/resume`
   - `POST /api/v1/sessions/{session_id}/complete`
   - `POST /api/v1/sessions/{session_id}/cancel`
   - `POST /api/v1/sessions/{session_id}/review`
2. Startup interrupted-session recovery sweep integrated cleanly into FastAPI `_lifespan` (`backend/app/main.py`) with zero background workers.
3. Four-hour (`14,400`s) active-segment interruption guard using safe **Commit-Before-409** transaction semantics.
4. `ADR-010` service-layer Focus/Entertainment mutual exclusion inside `BEGIN IMMEDIATE` (checking `entertainment_sessions.status = 'active'` on focus `start` and `resume`).
5. Atomic focus completion & review (`adjust_and_complete`) reusing Stage 4's `reward_service.calculate_reward()`, Stage 3's `wallet_service.earn_credits_in_tx()`, and Stage 2's 7-day `idempotency_service` — while closing Stage 3's zero-credit post-cache-expiry replay gap via terminal `focus_sessions` state persisted atomically in the same transaction.
6. Database-portable signed 32-bit duration bounds (`0..2,147,483,647` via shared `POSTGRES_INT32_MAX` at runtime) across ORM models, Stage 5 services, and standalone online-only **Migration `0004_focus_persisted_duration_bounds`** (preserving `NULL` for open `FocusSessionSegment.duration_seconds`).

### Explicit Non-Goals & Exclusions (§13)
- No entertainment session endpoints or FIFO spending allocation (Milestone 3 / `FEAT-006`).
- No React frontend or dashboard UI (Milestone 4 / `FEAT-007`).
- No Stage 6 cross-stage integration/release polish.
- No desktop, browser extension, Android enforcement, or offline sync (`FEAT-101`–`FEAT-105`).
- No background timers, APScheduler loops, daemon threads, or automatic migrations/`create_all()` at startup.

---

## 2. Authoritative Approved Decisions & Stage 4 Continuity

Stage 5 treats the following accepted ADRs and merged Stage 4 decisions as binding inputs (not open for silent reinterpretation):

1. **Database & Transactions (`ADR-002`, Stage 1–4):** Synchronous SQLAlchemy 2.x on SQLite `WAL` (`PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout = 5000`); repositories flush and never commit; services own transaction boundaries; all mutations run inside `immediate_transaction(engine)` (`BEGIN IMMEDIATE`); `GET` endpoints remain strictly read-only.
2. **Wallet & Reward Separation (`ADR-003`, Stage 3–4):**
   - `reward_service.calculate_reward(total_active_seconds, policy_rules)` computes pure integer floor rewards (`threshold < min_earning_interval_seconds -> 0`; otherwise `(total_active_seconds * numerator) // denominator`).
   - `wallet_service.earn_credits_in_tx(session, ...)` verifies `focus_session.policy_id == policy_id`, preserves positive-earning permanent ledger idempotency, materializes overdue credit-lot expiry, clamps rewards to `max_balance_seconds`, creates no ledger/lot rows on zero-credit results, and enforces `INTEGER` seconds.
3. **Single Non-Terminal Focus Session & Segments (`ADR-004`):** At most one row in `focus_sessions` with `status IN ('active', 'paused', 'needs_review')` (enforced via `uq_focus_sessions_single_open` and service validation). Paused periods never create `focus_session_segments` and never earn rewards.
4. **Interrupted Recovery & Audits (`ADR-008`):**
   - Server restart with an open `focus_session_segments` row (`ended_at IS NULL`) moves the active focus session to `needs_review`; `paused` sessions remain `paused`.
   - Active segment exceeding `14,400` seconds (`4` hours) enters `needs_review` rather than silently earning credits.
   - `needs_review` rejects `complete` with `HTTP 409` until resolved via `POST /sessions/{id}/review` (`adjust_and_complete` or `discard_session`) with a mandatory trimmed non-empty `review_note` (`1..1000` chars) and an immutable `focus_session_review_audits` row (`cascade="save-update, merge"`, parent delete blocked by FK).
5. **Mutual Exclusion (`ADR-010`):** Focus `start` and `resume` must check `entertainment_sessions.status == 'active'` inside the exact same `BEGIN IMMEDIATE` transaction as the focus session transition, returning `409 CONFLICTING_ACTIVE_SESSION` on conflict. `paused` sessions do not block starting/resuming the other session type.
6. **Stage 4 Owner Decisions & Portability Boundary (`Q1–Q4`, PR #5 & PR #6):**
   - Non-terminal focus sessions (`active`, `paused`, `needs_review`) are immediately reassigned when `PUT /api/v1/policy` updates the active policy; Stage 5 completion (`complete` / `adjust_and_complete`) always uses the session's **current assigned `session.policy_id`** (`Policy` loaded from `session.policy_id`).
   - `reward_policies.min_earning_interval_seconds` represents the **cumulative minimum active focus duration threshold** for the session.
   - Persisted focus duration fields must enforce `0 <= value <= 2,147,483,647` at Stage 5 service boundaries and via Migration `0004` (`FocusSession.total_active_seconds`, non-`NULL` `FocusSessionSegment.duration_seconds`, `FocusSessionReviewAudit.raw_elapsed_seconds`, `FocusSessionReviewAudit.approved_active_seconds`), while keeping `FocusSessionSegment.duration_seconds` nullable for open segments.
   - Zero-credit completion does not create `wallet_transactions` rows; therefore Stage 5 must make focus completion **terminal and atomic** so a zero-credit completed session cannot be rewarded again after the 7-day `idempotency_records` cache expires.

---

## 3. Proposed State Machine

### 3.1 Allowed Statuses
Existing DB `CHECK` constraint `ck_focus_sessions_status`:
- **Non-terminal (subject to `uq_focus_sessions_single_open`):** `active`, `paused`, `needs_review`
- **Terminal:** `completed`, `cancelled`

### 3.2 State Transition Diagram

```mermaid
stateDiagram-v2
    [*] --> active : POST /sessions (create segment #1; optional 7d Idempotency-Key)
    active --> paused : POST /pause (segment <= 14,400s)
    paused --> active : POST /resume (no active entertainment, new segment #k)
    active --> completed : POST /complete (segment <= 14,400s, calc + earn + 7d cache)
    paused --> completed : POST /complete (Q1 Approved: 0 open segs, calc + earn + 7d cache)
    active --> needs_review : Startup recovery OR >14,400s on pause/complete/cancel (Q3-B: commit + 409)
    active --> cancelled : POST /cancel (segment <= 14,400s, reward=0)
    paused --> cancelled : POST /cancel (reward=0)
    needs_review --> completed : POST /review (adjust_and_complete + audit + earn + 7d cache)
    needs_review --> cancelled : POST /review (discard_session + audit, reward=0 + 7d cache)
    completed --> [*]
    cancelled --> [*]
```

### 3.3 Complete Transition & Segment Matrix

| Operation | From Status | To Status | Segment & Duration Behavior | Wallet / Audit / Idempotency | On Invalid Source Status |
|---|---|---|---|---|---|
| `POST /sessions` (`start`) | *(none open)* | `active` | Creates segment `#1` (`ended_at=NULL`, `duration_seconds=NULL`); `total_active_seconds=0`; `started_at=now_utc`; `policy_id=active_policy.id` | Fails `409 ACTIVE_SESSION_EXISTS` if any open focus session; `409 CONFLICTING_ACTIVE_SESSION` if active entertainment session; honors optional `Idempotency-Key` via 7-day `idempotency_records` cache (`Q6` Approved) | N/A |
| `POST /sessions/{id}/pause` | `active` | `paused` *(or `needs_review` if `> 14,400s`)* | Finds open segment (`ended_at IS NULL`); computes `measured_seg_elapsed`; **if `> 14,400s`:** closes segment, updates bounded `total_active_seconds`, sets `needs_review`, commits & raises `409 SESSION_NEEDS_REVIEW`; if `<= 14,400s`, checks `prior_total + measured_seg_elapsed <= POSTGRES_INT32_MAX` (`422 VALIDATION_ERROR` + rollback if exceeded), then closes segment, increments `total_active_seconds`, sets `paused_at=now_utc` | None | `paused` / `completed` / `cancelled` → `409 INVALID_STATE_TRANSITION`; `needs_review` → `409 SESSION_NEEDS_REVIEW` |
| `POST /sessions/{id}/resume` | `paused` | `active` | Verifies zero open segments (`500 INTERNAL_ERROR` if corrupted); allocates `segment_index = MAX(segment_index) + 1`; inserts new open segment (`ended_at=NULL`, `duration_seconds=NULL`); clears `paused_at=NULL` | Checks `entertainment_sessions.status == 'active'` inside `BEGIN IMMEDIATE` → `409 CONFLICTING_ACTIVE_SESSION` | `active` / `completed` / `cancelled` → `409 INVALID_STATE_TRANSITION`; `needs_review` → `409 SESSION_NEEDS_REVIEW` |
| `POST /sessions/{id}/complete` | `active` *(or `paused`, `Q1` Approved)* | `completed` *(or `needs_review` if `> 14,400s`)* | If `active`: closes open segment, checks `> 14,400s` (commits `needs_review` + raises `409` if exceeded), checks `prior_total + measured_seg_elapsed <= POSTGRES_INT32_MAX` (`422 VALIDATION_ERROR` + rollback if exceeded), accumulates `total_active_seconds`. If `paused`: verifies zero open segments, clears `paused_at=NULL`. Sets `ended_at=now_utc` | Checks 7d cache first (`Idempotency-Key` required); evaluates `calculate_reward(total_active_seconds, session.policy)`; calls `earn_credits_in_tx`; sets `reward_seconds_granted`; caches `200 OK` | `needs_review` → `409 SESSION_NEEDS_REVIEW`; `cancelled` / `completed` (post-7d or diff key) → `409 INVALID_STATE_TRANSITION` |
| `POST /sessions/{id}/cancel` | `active`, `paused` *(`Q2` excludes `needs_review`)* | `cancelled` *(or `needs_review` if `active` segment `> 14,400s`, `Q3-B` Approved)* | If `active`: computes `measured_seg_elapsed`; **if `> 14,400s` (`Q3-B`):** closes segment, updates bounded `total_active_seconds`, sets `needs_review`, commits & raises `409 SESSION_NEEDS_REVIEW`; if `<= 14,400s`, checks `prior_total + measured_seg_elapsed <= POSTGRES_INT32_MAX` (`422 VALIDATION_ERROR` + rollback if exceeded), closes segment, updates `total_active_seconds`, enters `cancelled`. Clears `paused_at=NULL`, sets `ended_at=now_utc`, `reward_seconds_granted=0` | No wallet tx, no credit lot, no review audit (unless routed through `needs_review` -> `/review`) | `needs_review` → `409 SESSION_NEEDS_REVIEW` (`Q2` Approved); `completed` / `cancelled` → `409 INVALID_STATE_TRANSITION` |
| `POST /sessions/{id}/review` (`adjust_and_complete`) | `needs_review` | `completed` | Verifies zero open segments; reads bounded persisted baseline `raw_elapsed_seconds = session.total_active_seconds`; sets `session.total_active_seconds = approved_active_seconds`, `reviewed_at=now_utc`, `ended_at=now_utc` | Checks 7d cache first (`Idempotency-Key` required); writes `FocusSessionReviewAudit`; calls `calculate_reward(approved_active_seconds, session.policy)` + `earn_credits_in_tx`; sets `reward_seconds_granted`; caches `200 OK` | `active` / `paused` / `completed` / `cancelled` → `409 INVALID_STATE_TRANSITION` (post-7d or diff key) |
| `POST /sessions/{id}/review` (`discard_session`) | `needs_review` | `cancelled` | Verifies zero open segments; reads bounded persisted baseline `raw_elapsed_seconds = session.total_active_seconds`; sets `session.total_active_seconds = 0`, `reviewed_at=now_utc`, `ended_at=now_utc`, `reward_seconds_granted=0` | Checks 7d cache first (`Idempotency-Key` required); writes `FocusSessionReviewAudit(..., approved_active_seconds=0)`; no wallet call; caches `200 OK` | `active` / `paused` / `completed` / `cancelled` → `409 INVALID_STATE_TRANSITION` (post-7d or diff key) |
| Lifespan Startup Recovery | `active` | `needs_review` | Enforces startup invariant (no open segments on non-`active` sessions; `active` has open segment); closes open segment (`ended_at=now_utc`, `duration_seconds=min(measured_seg_elapsed, POSTGRES_INT32_MAX)`); sets bounded `total_active_seconds=min(POSTGRES_INT32_MAX, prior_total + measured_seg_elapsed)`; clears `paused_at=NULL`; sets `interruption_reason="server_restart_open_segment"` | Logs warning (`focus_session_id`, `raw_elapsed_seconds`); `paused` and existing `needs_review` remain unchanged | Raises `FocusRecoveryIntegrityError` on invariant violation |

### 3.4 Segment Duration, Measured Elapsed vs Persisted Bounds & Overflow Semantics
- **Measured Wall-Clock Segment Elapsed Calculation (zero floating-point math):**
  ```python
  delta = resolved_now - coerce_utc(segment.started_at)
  measured_seg_elapsed = (delta.days * 86_400) + delta.seconds
  ```
- **Clock skew / non-monotonic `now_utc`:**
  - During startup recovery (system clock): `measured_seg_elapsed = max(0, (delta.days * 86_400) + delta.seconds)` ensures an NTP backward step never crashes startup.
  - During explicit lifecycle API/service operations (`pause`, `complete`, `cancel`): if `resolved_now < coerce_utc(segment.started_at)`, raise `ValidationError` (`422 VALIDATION_ERROR`) inside the validation/guard step (rolling back cleanly).
- **Measured Wall-Clock Elapsed Time vs Bounded Persisted / Review Baseline:**
  - **Measured elapsed time** (`measured_seg_elapsed` or `prior_total + measured_seg_elapsed`) is an unbounded non-negative Python integer derived from UTC timestamps.
  - **Persisted durations and the review baseline** (`FocusSessionSegment.duration_seconds`, `FocusSession.total_active_seconds`, and `FocusSessionReviewAudit.raw_elapsed_seconds`) are constrained to `0..POSTGRES_INT32_MAX` (`2,147,483,647`) for PostgreSQL portability.
  - Whenever `measured_seg_elapsed <= POSTGRES_INT32_MAX` and `prior_total + measured_seg_elapsed <= POSTGRES_INT32_MAX` (all normal sessions and standard `> 14,400`s interruptions), the persisted values match exact wall-clock integer seconds. Whenever an extreme interruption exceeds `POSTGRES_INT32_MAX`, the persisted value is a **stable, bounded review baseline** (`min(POSTGRES_INT32_MAX, ...)`), **not** the exact uncapped wall-clock elapsed time.
- **Two Distinct Overflow Policies (Interruption vs Valid Segment Accumulation):**
  1. **Interruption / Recovery Paths (`> 14,400`s guard on `pause`/`complete`/`cancel` or Lifespan Startup Recovery):**
     - `persisted_seg_duration = min(measured_seg_elapsed, POSTGRES_INT32_MAX)`
     - `bounded_session_total = min(POSTGRES_INT32_MAX, prior_total + measured_seg_elapsed)`
     - **Segment-Sum vs Session-Total Rule:** While `prior_total + measured_seg_elapsed <= POSTGRES_INT32_MAX`, `session.total_active_seconds == SUM(segment.duration_seconds)`. **When clamping triggers (`prior_total + measured_seg_elapsed > POSTGRES_INT32_MAX`), the capped `session.total_active_seconds` (`2,147,483,647`) is NOT guaranteed to equal `SUM(persisted_segment.duration_seconds)`** (e.g., if `prior_total == 500` and `measured_seg_elapsed == 2_147_483_647`, the closed segment stores `2_147_483_647`, `session.total_active_seconds` stores `2_147_483_647`, and `SUM(segments) == 2_147_484_147`). After `/review`, `session.total_active_seconds` stores `approved_active_seconds` (`0` on discard), while `FocusSessionReviewAudit.raw_elapsed_seconds` permanently preserves the bounded pre-review baseline.
  2. **Normal Valid Segment Accumulation (`measured_seg_elapsed <= 14,400`s on `pause`, `complete`, or `cancel`):**
     - If adding a valid (`<= 14,400`s) segment causes `prior_total + measured_seg_elapsed > POSTGRES_INT32_MAX` (e.g., a synthetic session with `prior_total` near `2,147,483,647`), the service **must NOT silently clamp/truncate** valid accumulated time and **must NOT** let it fail as an unhandled `IntegrityError` (`500`).
     - Instead, inside `immediate_transaction(engine)`, raise **`ValidationError`** (`422 VALIDATION_ERROR`, e.g., `"Accumulated session duration exceeds maximum persisted limit of 2147483647 seconds."`).
     - **Transaction Outcome:** Because `ValidationError` is raised inside `immediate_transaction(engine)`, SQLite rolls back atomically: the open segment stays open, `session.total_active_seconds` retains its valid prior value (`<= 2_147_483_647`), and no wallet transaction or idempotency record is persisted.
- **`paused_at` invariant:** Populated when entering `paused`; set back to `None` when leaving `paused` (`resume`, `complete`, `cancel`).
- **Self-reported provenance (`FR-05`):** Every `FocusSession` created in v0.1 sets `is_self_reported = True` and `verification_status = "self_reported"` regardless of client input.

---

## 4. API Contracts (`/api/v1/sessions`)

### 4.1 Security, Headers & FastAPI Router Ordering
- All `POST /api/v1/sessions*` routes require `LocalhostSecurityMiddleware` validation (`Host`, `Origin`, `Sec-Fetch-Site`, `X-Tymora-Request` for browser clients).
- All `GET /api/v1/sessions*` routes are strictly read-only (zero writes, zero expiry materialization, zero idempotency pruning) and enforce `Host` validation.
- **Route Ordering Requirement:** In `backend/app/api/v1/sessions.py`, register `@router.get("/current", ...)` **before** `@router.get("/{session_id}", ...)` so `"current"` is routed accurately rather than failing UUIDv4 parsing.

### 4.2 Shared Response Schemas (`backend/app/schemas/focus.py`)

- **`FocusSessionSegmentResponse`** (`from_attributes=True`):
  `id: UUID`, `focus_session_id: UUID`, `segment_index: int`, `started_at: UtcDateTime`, `ended_at: UtcDateTime | None`, `duration_seconds: int | None`, `created_at: UtcDateTime`.
- **`FocusSessionReviewAuditResponse`** (`from_attributes=True`):
  `id: UUID`, `focus_session_id: UUID`, `action: Literal["adjust_and_complete", "discard_session"]`, `previous_status: str`, `raw_elapsed_seconds: int`, `approved_active_seconds: int`, `review_note: str`, `reviewed_at: UtcDateTime`, `created_at: UtcDateTime`.
- **`FocusSessionPolicyAuditResponse`** (`from_attributes=True`):
  `id: UUID`, `focus_session_id: UUID`, `sequence_number: int`, `previous_policy_id: UUID`, `new_policy_id: UUID`, `reason: str`, `reassigned_at: UtcDateTime`, `created_at: UtcDateTime`.
- **`FocusSessionResponse`** (`from_attributes=True` — summary fields for list & mutation headers):
  `id: UUID`, `policy_id: UUID`, `title: str`, `category: str`, `notes: str | None`, `session_mode: Literal["manual_online", "manual_offline"]`, `is_self_reported: bool`, `verification_status: Literal["self_reported"]`, `status: Literal["active", "paused", "needs_review", "completed", "cancelled"]`, `started_at: UtcDateTime`, `paused_at: UtcDateTime | None`, `ended_at: UtcDateTime | None`, `total_active_seconds: int`, `reward_seconds_granted: int | None`, `interruption_reason: str | None`, `reviewed_at: UtcDateTime | None`, `created_at: UtcDateTime`, `updated_at: UtcDateTime`.
- **`FocusSessionDetailResponse(FocusSessionResponse)`**:
  Adds:
  - `segments: list[FocusSessionSegmentResponse]` *(ordered `segment_index ASC`)*
  - `review_audits: list[FocusSessionReviewAuditResponse]` *(ordered `created_at ASC, id ASC`)*
  - `policy_audits: list[FocusSessionPolicyAuditResponse]` *(ordered `sequence_number ASC`)*

### 4.3 Endpoint Specifications

#### 1. `POST /api/v1/sessions` — Start Focus Session (`201 Created`)
- **Headers:** `X-Tymora-Request` (required for browser); `Idempotency-Key` (optional UUIDv4 `<= 64` chars; **Q6 Approved** — retained for **7 days** in `idempotency_records`; see §6.3 for post-expiry semantics).
- **Request Schema (`FocusSessionStartRequest`, `extra="forbid"`):**
  ```json
  {
    "title": "Implement Stage 5 focus lifecycle",
    "category": "coding",
    "notes": "Focus block 1",
    "session_mode": "manual_online"
  }
  ```
  - `title`: `StrictStr`, stripped, `1..120` non-whitespace chars.
  - `category`: `StrictStr`, stripped, `1..50` non-whitespace chars.
  - `notes`: `StrictStr | None = None` — single exact limit of **`2,000` characters**; trimmed (`whitespace`-only strings normalized to `None`); values exceeding `2,000` characters rejected with `422 VALIDATION_ERROR`.
  - `session_mode`: `Literal["manual_online", "manual_offline"] = "manual_online"` (**Q5 Approved**; records mode label only, with no offline-sync behavior in Stage 5).
- **Response (`201 Created`):** `FocusSessionDetailResponse` containing segment `#1`.
- **Errors:** `409 ACTIVE_SESSION_EXISTS` (existing `active`/`paused`/`needs_review` focus session), `409 CONFLICTING_ACTIVE_SESSION` (active entertainment session), `409 IDEMPOTENCY_KEY_CONFLICT` (if optional key reused with mismatched payload within 7-day retention), `422 VALIDATION_ERROR` (bad payload or malformed optional key), `500 INTERNAL_ERROR` (active policy missing/corrupted).

#### 2. `GET /api/v1/sessions` — Paginated Focus History (`200 OK`)
- **Query Params:**
  - `status`: optional `Literal["active", "paused", "needs_review", "completed", "cancelled"]`
  - `category`: optional trimmed string
  - `limit`: integer `1..100` (default `20`; booleans rejected)
  - `offset`: integer `>= 0` (default `0`; booleans rejected)
- **Ordering:** `started_at DESC, id DESC` (deterministic tie-break).
- **Response (`200 OK`, `FocusSessionListResponse`):** `{ "items": [FocusSessionResponse, ...], "total": int, "limit": int, "offset": int }`.

#### 3. `GET /api/v1/sessions/current` — Current Non-Terminal Session (`200 OK`)
- **Behavior:** Read-only lookup for the single focus session with `status IN ('active', 'paused', 'needs_review')`.
- **Response (`200 OK`, `CurrentFocusSessionResponse` — `Q4` Approved):**
  ```json
  {
    "session": { "...FocusSessionDetailResponse..." },
    "as_of": "2026-12-19T15:00:00Z"
  }
  ```
  When no non-terminal session exists, returns `200 OK` with `{"session": null, "as_of": "2026-12-19T15:00:00Z"}`.

#### 4. `GET /api/v1/sessions/{session_id}` — Session Detail (`200 OK`)
- **Path validation:** `session_id` validated via `parse_uuidv4()` (`422 VALIDATION_ERROR` on malformed/non-v4 UUID).
- **Response (`200 OK`):** `FocusSessionDetailResponse` (`segments` by `segment_index ASC`, `review_audits` by `created_at ASC, id ASC`, `policy_audits` by `sequence_number ASC`).
- **Errors:** `404 SESSION_NOT_FOUND` when UUIDv4 is valid and absent.

#### 5. `POST /api/v1/sessions/{session_id}/pause` — Pause Active Session (`200 OK`)
- **Headers:** `X-Tymora-Request` (browser); no `Idempotency-Key`. Empty/no body required.
- **Behavior:** Closes open segment; triggers 4h guard (`> 14,400s` commits bounded `needs_review` state + raises `409 SESSION_NEEDS_REVIEW`, `Q3-B` Approved); if `<= 14,400s` and `prior_total + measured_seg_elapsed > POSTGRES_INT32_MAX`, raises `422 VALIDATION_ERROR` and rolls back; otherwise updates `total_active_seconds` and enters `paused`.
- **Response (`200 OK`):** `FocusSessionDetailResponse`.

#### 6. `POST /api/v1/sessions/{session_id}/resume` — Resume Paused Session (`200 OK`)
- **Headers:** `X-Tymora-Request` (browser); no `Idempotency-Key`. Empty/no body required.
- **Behavior:** Validates `status == 'paused'`; inside `BEGIN IMMEDIATE`, checks `entertainment_sessions.status == 'active'` (`409 CONFLICTING_ACTIVE_SESSION`); verifies zero open segments (`500 INTERNAL_ERROR` if corrupted); opens `segment_index = MAX + 1` (`started_at=now_utc`, `ended_at=NULL`, `duration_seconds=NULL`); transitions `paused -> active`.
- **Response (`200 OK`):** `FocusSessionDetailResponse`.

#### 7. `POST /api/v1/sessions/{session_id}/complete` — Complete & Grant Reward (`200 OK`)
- **Headers:** `Idempotency-Key` (**required**, UUIDv4 <= 64 chars; missing/blank → `400 MISSING_IDEMPOTENCY_KEY`; malformed/non-v4 → `422 VALIDATION_ERROR`) + `X-Tymora-Request`. Empty/no body required.
- **Behavior (`Q1`, `Q3-B` Approved):** Allowed from both `active` and `paused`. If `active`, enforces `> 14,400s` Commit-Before-409 guard (`needs_review` + `409 SESSION_NEEDS_REVIEW`) and cumulative `<= POSTGRES_INT32_MAX` bound (`422 VALIDATION_ERROR` + rollback). Evaluates `reward_service.calculate_reward()` and `wallet_service.earn_credits_in_tx()`, sets terminal `completed`, and stores 7-day idempotency response atomically.
- **Response (`200 OK`, `FocusSessionCompleteResponse`):**
  ```json
  {
    "focus_session": { "...FocusSessionDetailResponse..." },
    "reward": {
      "total_active_seconds": 1800,
      "raw_reward_seconds": 3600,
      "threshold_met": true,
      "requested_reward_seconds": 3600,
      "credited_seconds": 3600,
      "forfeited_seconds": 0,
      "transaction_id": "a1111111-2222-4333-8444-555555555555",
      "credit_lot_id": "c1111111-2222-4333-8444-555555555555",
      "available_balance_seconds": 3600,
      "expires_at": "2026-12-21T15:30:00Z"
    }
  }
  ```
  *(For zero-credit completions such as `< 60s` or full wallet cap: `transaction_id: null`, `credit_lot_id: null`, `expires_at: null`, `credited_seconds: 0`, `focus_session.reward_seconds_granted: 0`.)*

#### 8. `POST /api/v1/sessions/{session_id}/cancel` — Cancel Without Reward (`200 OK`)
- **Headers:** `X-Tymora-Request` (browser); no `Idempotency-Key`. Empty/no body required.
- **Behavior (`Q2`, `Q3-B` Approved):** Valid from `active` or `paused` (rejected from `needs_review` with `409 SESSION_NEEDS_REVIEW`). If `active`, enforces the 4-hour guard (`> 14,400s` closes segment, persists bounded `needs_review`, and raises `409 SESSION_NEEDS_REVIEW`); if `<= 14,400s` and `prior_total + measured_seg_elapsed > POSTGRES_INT32_MAX`, raises `422 VALIDATION_ERROR` and rolls back; otherwise closes open segment, transitions to `cancelled` with `ended_at=now_utc`, `paused_at=NULL`, `reward_seconds_granted=0`.
- **Response (`200 OK`):** `FocusSessionDetailResponse`.

#### 9. `POST /api/v1/sessions/{session_id}/review` — Recovery Review (`200 OK`)
- **Headers:** `Idempotency-Key` (**required**, UUIDv4 <= 64 chars) + `X-Tymora-Request`.
- **Request Schema (`FocusSessionReviewRequest`, discriminated or `model_validator`, `extra="forbid"`):**
  - `action="adjust_and_complete"`: requires `approved_active_seconds: StrictInt` (`0 <= value <= raw_elapsed_seconds` and `<= POSTGRES_INT32_MAX`) and `review_note: StrictStr` (trimmed `1..1000` chars).
  - `action="discard_session"`: requires `review_note: StrictStr` (trimmed `1..1000` chars) and forbids providing a non-null `approved_active_seconds` (`422 VALIDATION_ERROR`).
- **Response (`200 OK`, `FocusSessionReviewResponse`):**
  - Includes `focus_session: FocusSessionDetailResponse`, `review_audit: FocusSessionReviewAuditResponse`, and `reward: FocusSessionRewardOutcomeResponse | None` (`FocusSessionRewardOutcomeResponse` for `adjust_and_complete`, `null` for `discard_session`).

---

## 5. Recovery Architecture & Commit-Before-409 Semantics

### 5.1 Lifespan Startup Recovery & Integrity Invariant (`backend/app/main.py`)
Tymora adds one synchronous startup hook in `_lifespan(application)` immediately **after** `initialize_default_policy(engine)` and before `yield`:

```python
default_policy_id = initialize_default_policy(engine)
recover_interrupted_focus_sessions(engine)
```

**Startup Segment/Status Invariant:**
- Every `paused`, `needs_review`, `completed`, and `cancelled` focus session **must have zero open segments (`ended_at IS NULL`)**.
- Every `active` focus session **must have exactly one open segment (`ended_at IS NULL`)**.

Inside `recover_interrupted_focus_sessions(engine, now_utc=None)` (`with immediate_transaction(engine) as session:`):
1. **Verify Invariant First (Deterministic Integrity Failure):**
   - Query any open segment (`ended_at IS NULL`) whose parent `FocusSession` has `status != "active"` (i.e., `paused`, `needs_review`, `completed`, `cancelled`). If any exist, log `ERROR` (`focus_session_id`, `status`, `segment_id`) and raise **`FocusRecoveryIntegrityError(RuntimeError)`** (mirroring Stage 2's `PolicyInitializationError`). `_lifespan` catches `BaseException`, clears `application.state`, disposes `engine`, and fails startup cleanly without mutating corrupted rows or leaving an undefined state.
2. Query all `FocusSession` rows where `status == "active"` (ordered deterministically by `created_at ASC, id ASC`).
3. For each `active` session:
   - Query its open segment (`ended_at IS NULL`). If missing, log `ERROR` (`focus_session_id`) and raise **`FocusRecoveryIntegrityError(RuntimeError)`** (aborting startup cleanly).
   - Compute `measured_seg_elapsed = max(0, (resolved_now - seg_started_at).days * 86_400 + (resolved_now - seg_started_at).seconds)`.
   - Close segment: `segment.ended_at = resolved_now`, `segment.duration_seconds = min(measured_seg_elapsed, POSTGRES_INT32_MAX)`.
   - Store bounded session baseline: `session.total_active_seconds = min(POSTGRES_INT32_MAX, session.total_active_seconds + measured_seg_elapsed)`.
   - Set `session.status = "needs_review"`, `session.interruption_reason = "server_restart_open_segment"`, `session.paused_at = None`, `session.updated_at = resolved_now`.
   - Flush and log `WARNING` with `focus_session_id` and `raw_elapsed_seconds = session.total_active_seconds`.
4. Clean `paused` sessions and clean `needs_review` sessions (with zero open segments) remain untouched.
5. No background worker or scheduled loop is created; recovery completes cleanly before FastAPI serves requests.

### 5.2 Commit-Before-409 Pattern (Avoiding Accidental Rollback)
In `backend/app/database/session.py`, `immediate_transaction(engine)` wraps `with conn.begin():` — **any Python exception raised inside the `with` block triggers an automatic SQLite `ROLLBACK`**.

If `pause`, `complete`, or `cancel` (`Q3-B`) raises `ConflictError("SESSION_NEEDS_REVIEW")` *inside* `with immediate_transaction(engine):`, SQLite rolls back closing the segment and updating `status = 'needs_review'`, leaving the session broken in `active`!

**Required Solution:**
Use an internal transaction outcome wrapper so the context manager exits cleanly and **commits** before the HTTP `409` exception is raised:

```python
with immediate_transaction(engine) as session:
    outcome = _complete_focus_session_in_tx(session, ...)
    # On >14,400s interruption: updates segment & sets status="needs_review",
    # then returns outcome with conflict_error = ConflictError(...) instead of raising!

if outcome.conflict_error is not None:
    raise outcome.conflict_error
```

```mermaid
sequenceDiagram
    participant Client
    participant API as POST /sessions/{id}/complete
    participant Svc as focus_service
    participant DB as SQLite (BEGIN IMMEDIATE)

    Client->>API: POST /complete (Idempotency-Key)
    API->>Svc: complete_focus_session(engine, id, key)
    Note over Svc: Pre-validate session_id & key BEFORE tx
    Svc->>DB: Enter immediate_transaction(engine)
    DB-->>Svc: Session (active) + OpenSegment (elapsed = 14,401s)
    Svc->>DB: Close segment (14,401s), total_active_seconds += 14,401
    Svc->>DB: Update session status = 'needs_review', reason = 'segment_exceeded_4h'
    Note over Svc,DB: Return Outcome(conflict_error=ConflictError(409)) without raising
    Svc->>DB: Exit immediate_transaction -> FLUSH & COMMIT
    Svc-->>API: Raise outcome.conflict_error (OUTSIDE tx)
    API-->>Client: 409 SESSION_NEEDS_REVIEW (DB safely persisted needs_review!)
```

### 5.3 Bounded Review Baseline (`raw_elapsed_seconds`) & `approved_active_seconds`
- Because **both** interruption paths (startup recovery and the `> 14,400`s guard across `pause`/`complete`/`cancel`) close the open segment at `resolved_now` and update `session.total_active_seconds` as `min(POSTGRES_INT32_MAX, prior_total + measured_seg_elapsed)`, a `needs_review` session has **zero open segments** and `session.total_active_seconds` holds a **frozen, database-bounded persisted review baseline** (`<= POSTGRES_INT32_MAX`) regardless of how long the user waits before calling `/review`.
  - When `prior_total + measured_seg_elapsed <= POSTGRES_INT32_MAX`, this baseline equals exact wall-clock integer elapsed seconds and `SUM(segment.duration_seconds)`.
  - When clamped at `POSTGRES_INT32_MAX` after an extreme clock jump (`prior_total + measured_seg_elapsed > POSTGRES_INT32_MAX`), it represents the **bounded persisted baseline** (`2,147,483,647`), **not** exact wall-clock elapsed time, and is not guaranteed to equal `SUM(segment.duration_seconds)` when `prior_total > 0`.
- When `/review` executes:
  - `raw_elapsed_seconds = session.total_active_seconds` (persisted on `FocusSessionReviewAudit.raw_elapsed_seconds` as the immutable bounded pre-review baseline).
  - For `adjust_and_complete`: service validates `not isinstance(v, bool) and isinstance(v, int)` and `0 <= approved_active_seconds <= raw_elapsed_seconds` (`<= POSTGRES_INT32_MAX`), returning `422 VALIDATION_ERROR` otherwise. Sets `session.total_active_seconds = approved_active_seconds` (audit preserves `raw_elapsed_seconds`).
  - For `discard_session`: sets `approved_active_seconds = 0` on the `FocusSessionReviewAudit` row, sets `session.total_active_seconds = 0`, `session.reward_seconds_granted = 0`, and `session.status = "cancelled"`.
- **Audit immutability:** `FocusSession.review_audits` retains `cascade="save-update, merge"` (already enforced in Stage 1), repository exposes `create_review_audit()` + read-only `list_review_audits()` only, and SQLite FK blocks deleting audited `focus_sessions`.

---

## 6. Reward Engine Integration & Idempotency

### 6.1 Atomic 7-Step Completion Sequence (`complete` & `review/adjust_and_complete`)
After validating path `session_id` (`parse_uuidv4`), validating/normalizing the `Idempotency-Key` header (`validate_idempotency_key`), validating the request payload, and computing `request_hash = idempotency_service.compute_request_hash(operation=..., target_resource_id=validated_session_id, payload=...)` **before** opening SQLite connections:

Inside `with immediate_transaction(engine) as session:`:
1. **7-Day Idempotency Lookup:** Call `idempotency_service.lookup_cached_response(session, operation=..., idempotency_key=normalized_key, request_hash=request_hash, now_utc=resolved_now, prune_expired=True)`.
   - Cache hit (same key & request hash within 7 days) → deserialize/return cached `200 OK` response immediately (commits any expired cache pruning).
   - Hash mismatch → raise `ConflictError(409 IDEMPOTENCY_KEY_CONFLICT)` (rolls back).
2. **Session, Segment & Status Validation:** Load `FocusSession` (`404 SESSION_NOT_FOUND` if missing). Enforce valid source state **here** (before any reward/wallet step):
   - For `/complete`: `needs_review` → `409 SESSION_NEEDS_REVIEW`; `completed` or `cancelled` → `409 INVALID_STATE_TRANSITION`.
   - For `/review`: anything other than `needs_review` → `409 INVALID_STATE_TRANSITION`.
3. **Segment Closure & Duration Accumulation:**
   - For `/complete`: if `active`, compute open-segment `elapsed`; if `elapsed > 14_400`, transition to `needs_review` and commit via Commit-Before-409; if `<= 14_400` and `prior_total + measured_seg_elapsed > POSTGRES_INT32_MAX`, raise `422 VALIDATION_ERROR` (rolling back atomically); otherwise close segment and accumulate `session.total_active_seconds`. If `paused` (`Q1` Approved), assert zero open segments (`500 INTERNAL_ERROR` if corrupted) and clear `paused_at = None`. Enforce `0 <= total_active_seconds <= POSTGRES_INT32_MAX`.
   - For `/review (adjust_and_complete)`: assert zero open segments, verify `0 <= approved_active_seconds <= raw_elapsed_seconds`, insert `FocusSessionReviewAudit`, update `session.total_active_seconds = approved_active_seconds`, `reviewed_at = resolved_now`.
4. **Pure Reward Calculation (Assigned Policy):**
   - Load `assigned_policy = policy_repository.get_policy_by_id(session, session.policy_id)` (`InternalError` if missing).
   - Build `RewardPolicyRules(earn_ratio_numerator=..., earn_ratio_denominator=..., min_earning_interval_seconds=...)` and call `reward_service.calculate_reward(effective_active_seconds, rules)` — zero duplicate math!
5. **Atomic Wallet Earning & Cap Clamping:**
   - Call `wallet_service.earn_credits_in_tx(session, focus_session_id=session.id, policy_id=session.policy_id, requested_reward_seconds=reward_calc.raw_reward_seconds, idempotency_key=normalized_key, description=..., now_utc=resolved_now)`.
   - Reuses Stage 3 overdue-lot expiry materialization, headroom clamping, zero-credit omission (no zero-value transactions/lots), and cross-session `idempotency_key` conflict detection.
6. **Terminal State Update:**
   - Set `session.status = "completed"`, `session.ended_at = resolved_now`, `session.reward_seconds_granted = earn_result.credited_seconds`, `session.updated_at = resolved_now`.
   - Flush ORM state so `uq_focus_sessions_single_open` frees the slot.
7. **Idempotency Cache Persistence:**
   - Serialize canonical `200 OK` JSON response and call `idempotency_service.store_cached_response(session, operation=..., idempotency_key=normalized_key, request_hash=request_hash, response_status=200, response_body=..., now_utc=resolved_now)`.
   - Exiting `immediate_transaction` commits steps 1–7 atomically; any failure rolls back segment closure, wallet transaction, credit lot, audit row, session completion, and cache record together.

### 6.2 Permanent Zero-Credit Protection & Post-7-Day Semantics
| Scenario | Within 7-Day Cache (`expires_at > now_utc`) | After 7-Day Cache Expiry (`expires_at <= now_utc`) |
|---|---|---|
| Retry `complete` / `review` with **same key + same payload** (positive or zero credit) | Replays cached `200 OK` JSON response verbatim | Cache row pruned/expired; sees `session.status IN ('completed', 'cancelled')` in Step 2 → rejects with **`409 INVALID_STATE_TRANSITION`**. **Never grants a second reward** (closes Stage 3's zero-credit post-cache-expiry replay gap). |
| Retry with **same key + different payload or different session** | `lookup_cached_response` raises **`409 IDEMPOTENCY_KEY_CONFLICT`** | If target session is already terminal → `409 INVALID_STATE_TRANSITION`; if another open session calls `earn_credits_in_tx` with an `idempotency_key` permanently recorded on a positive `earn` transaction in `wallet_transactions` → `wallet_service` raises **`409 IDEMPOTENCY_KEY_CONFLICT`**. |
| Retry with **different key** on completed session | Cache miss for new key → Step 2 sees terminal `completed` → **`409 INVALID_STATE_TRANSITION`** | Cache miss → Step 2 sees terminal `completed` → **`409 INVALID_STATE_TRANSITION`**. |
| Direct internal `earn_credits_in_tx()` replay after 7d cache pruning | N/A | Stage 3 permanent ledger replay returns `credited_seconds` with `requested_reward_seconds=None, forfeited_seconds=None`. |
| Concurrent duplicate `POST /complete` requests | Serialized via `BEGIN IMMEDIATE`; winner completes Steps 1–7 & caches `200`; loser immediately reads cached `200 OK` in Step 1 | Serialized via `BEGIN IMMEDIATE`; winner completes & returns `200`; loser sees `completed` in Step 2 → `409 INVALID_STATE_TRANSITION` (zero double grant). |

### 6.3 Start Idempotency (`POST /api/v1/sessions`) — 7-Day Retention & Post-Expiry Behavior (`Q6` Approved)
- When `Idempotency-Key` is **omitted** on `POST /api/v1/sessions`, no `idempotency_records` row is checked or stored; the endpoint creates a new focus session (or fails with `409 ACTIVE_SESSION_EXISTS` / `409 CONFLICTING_ACTIVE_SESSION`).
- When `Idempotency-Key` is **provided** on `POST /api/v1/sessions` (pre-validated with `validate_idempotency_key` before opening a transaction):
  - **Two-step fingerprinting & lookup sequence (matching Stage 2 `idempotency_service.py`):**
    1. Before opening `immediate_transaction(engine)` (or prior to lookup), compute:
       `request_hash = idempotency_service.compute_request_hash(operation="focus_session_start", target_resource_id=None, payload=normalized_start_payload)` *(over normalized `title`, `category`, `notes`, `session_mode`)*.
    2. Inside `immediate_transaction(engine)`, call:
       `idempotency_service.lookup_cached_response(session, operation="focus_session_start", idempotency_key=normalized_key, request_hash=request_hash, now_utc=resolved_now, prune_expired=True)`.
  - **Within 7 days (`expires_at > now_utc`):** An identical retry matches `request_hash` and replays the cached `201 Created` payload (preventing a false `409 ACTIVE_SESSION_EXISTS` on network-timeout retries); a mismatched payload raises `409 IDEMPOTENCY_KEY_CONFLICT`. On first success, `idempotency_service.store_cached_response(session, operation="focus_session_start", idempotency_key=normalized_key, request_hash=request_hash, response_status=201, response_body=..., now_utc=resolved_now)` persists the record for `7` days inside the same `BEGIN IMMEDIATE` transaction.
  - **After 7 days (`expires_at <= now_utc`):** There is **no permanent start-key table, column, or permanent start-key guarantee**. Once expired, `lookup_cached_response(..., prune_expired=True)` deletes the stale `idempotency_records` entry and returns `None`, so the call proceeds as a **new start request**: if a non-terminal focus session exists, it returns `409 ACTIVE_SESSION_EXISTS`; if an entertainment session is active, it returns `409 CONFLICTING_ACTIVE_SESSION`; otherwise it starts a new focus session (`201 Created`) and records a fresh 7-day `idempotency_records` row.

*(Note: Why cache only terminal `200 OK` completions/reviews and `201 Created` starts—not `409 SESSION_NEEDS_REVIEW`? Caching a `409` under `K1` isn't needed because `/review` uses a separate operation `"focus_session_review"`, and retrying `/complete` without resolving `/review` deterministically hits `status == 'needs_review'` in Step 2 and returns `409 SESSION_NEEDS_REVIEW` anyway.)*

---

## 7. ADR-010 Focus & Entertainment Mutual Exclusion

Both `start_focus_session()` and `resume_focus_session()` enforce `ADR-010` **inside the same `BEGIN IMMEDIATE` transaction** as the focus session / segment mutation:

1. Query `entertainment_sessions` for any row with `status == 'active'` (index `ix_entertainment_sessions_status`).
2. If found → raise `ConflictError(code="CONFLICTING_ACTIVE_SESSION", status_code=409, details={"conflicting_entertainment_session_id": str(active_ent.id)})`.
3. `paused` entertainment sessions (`status == 'paused'`) do **not** trigger a conflict, allowing paused entertainment + active focus coexistence.
4. **Concurrency Serialization Proof:** Because SQLite `BEGIN IMMEDIATE` acquires the reserved database write lock at transaction entry, two concurrent transactions (e.g., `POST /api/v1/sessions` and a concurrent DB write creating/resuming an `active` `EntertainmentSession` on another engine) cannot both inspect pre-commit state simultaneously (no TOCTOU race). Whichever acquires the `BEGIN IMMEDIATE` lock first commits its `active` state; the second waits up to `busy_timeout = 5000`ms, sees the committed `active` row, and fails deterministically with `409 CONFLICTING_ACTIVE_SESSION`.

---

## 8. Database Schema & Migration `0004_focus_persisted_duration_bounds`

### 8.1 ORM Changes (`backend/app/models/focus.py`)
Import `POSTGRES_INT32_MAX` from `app.core.constants` and add four named upper-bound `CheckConstraint`s alongside the existing lower-bound checks:

| Model / Column | Existing Constraint | Added Stage 5 Upper-Bound Constraint | Nullability Preserved? |
|---|---|---|---|
| `FocusSession.total_active_seconds` | `total_active_seconds >= 0` (`ck_focus_sessions_active_secs`) | `total_active_seconds <= 2147483647` (`ck_focus_sessions_active_secs_max`) | `NOT NULL` |
| `FocusSessionSegment.duration_seconds` | `duration_seconds IS NULL OR duration_seconds >= 0` (`ck_focus_segments_duration`) | `duration_seconds IS NULL OR duration_seconds <= 2147483647` (`ck_focus_segments_duration_max`) | **Yes (`NULL` for open segments)** |
| `FocusSessionReviewAudit.raw_elapsed_seconds` | `raw_elapsed_seconds >= 0` (`ck_focus_review_audits_raw`) | `raw_elapsed_seconds <= 2147483647` (`ck_focus_review_audits_raw_max`) | `NOT NULL` |
| `FocusSessionReviewAudit.approved_active_seconds` | `approved_active_seconds >= 0` (`ck_focus_review_audits_approved`) | `approved_active_seconds <= 2147483647` (`ck_focus_review_audits_approved_max`) | `NOT NULL` |

*(Note: `FocusSession.reward_seconds_granted` remains bounded at runtime via `policy.max_balance_seconds <= POSTGRES_INT32_MAX` in `wallet_service.earn_credits_in_tx()`.)*

### 8.2 Alembic Migration `0004_focus_persisted_duration_bounds.py`
- **Revision:** `0004_focus_persisted_duration_bounds` (`down_revision = "0003_focus_policy_reassignment_audit"`). Migrations `0001`, `0002`, and `0003` remain completely untouched.
- **Frozen Constant:** Embeds `_FROZEN_INT32_MAX = 2147483647` locally inside the migration module (never imports `app.core.constants.POSTGRES_INT32_MAX`).
- **Online-Only Guard:** `if context.is_offline_mode(): raise RuntimeError(...)` at the top of `upgrade()` prior to `op.get_bind()`.
- **Historical Data Preflight (before any schema rebuild):**
  - Queries `focus_sessions`, `focus_session_segments` (`WHERE duration_seconds IS NOT NULL`), and `focus_session_review_audits` for any `< 0` or `> _FROZEN_INT32_MAX` values.
  - Aborts cleanly with an actionable `RuntimeError` identifying the offending table/count without modifying or deleting any rows.
- **SQLite Batch Safety & Partial Unique Index Preservation:**
  - `migrations/env.py` already handles `PRAGMA foreign_keys = OFF` outside the migration transaction, runs `PRAGMA foreign_key_check == []` before commit, and restores/verifies `PRAGMA foreign_keys = ON`.
  - Runs `with op.batch_alter_table(...)` sequentially for `focus_sessions`, `focus_session_segments`, and `focus_session_review_audits`.
  - **Critical Safeguard (`DB-001`):** `focus_sessions` carries constant-expression partial unique index `uq_focus_sessions_single_open` (`WHERE status IN ('active', 'paused', 'needs_review')`), and `focus_session_segments` carries `uq_focus_segment_single_open` (`WHERE ended_at IS NULL`). Because SQLAlchemy/SQLite reflection skips expression indexes (`uq_focus_sessions_single_open`) or can lose partial predicates during batch table recreation, Migration `0004` must explicitly inspect/drop/recreate both partial unique indexes with exact `sqlite_where=sa.text(...)` definitions (and verify `ix_focus_sessions_status`, `ix_focus_sessions_started_at`, `ix_focus_review_audits_session`, `uq_focus_segment_order`) on both `upgrade()` and `downgrade()`, plus test `PRAGMA foreign_key_check` and exact `sqlite_master` SQL after upgrade and downgrade!

---

## 9. Service, Repository & Module Structure

Follows existing Stage 3/4 conventions:

| Layer | File | Responsibilities |
|---|---|---|
| Core | `backend/app/core/constants.py` *(existing)* | Reuse `POSTGRES_INT32_MAX`, optionally add `FOCUS_SEGMENT_MAX_CONTINUOUS_SECONDS = 14_400` or keep in `focus_service.py`. |
| Models | `backend/app/models/focus.py` *(modified)* | Add the 4 upper-bound `CheckConstraint`s using `POSTGRES_INT32_MAX`. |
| Migrations | `backend/migrations/versions/0004_focus_persisted_duration_bounds.py` *(new)* | Online-only historical preflight + batch upper-bound checks + partial index preservation. |
| Schemas | `backend/app/schemas/focus.py` *(new)* | `FocusSessionStartRequest`, `FocusSessionReviewRequest`, `FocusSessionSegmentResponse`, `FocusSessionReviewAuditResponse`, `FocusSessionPolicyAuditResponse`, `FocusSessionResponse`, `FocusSessionDetailResponse`, `CurrentFocusSessionResponse`, `FocusSessionListResponse`, `FocusSessionRewardOutcomeResponse`, `FocusSessionCompleteResponse`, `FocusSessionReviewResponse` (using `StrictInt`, `StrictStr`, `extra="forbid"`, `UtcDateTime` from `common.py`). |
| Repository | `backend/app/repositories/focus_repository.py` *(new)* | Non-committing queries/writes (flush only): `get_session_by_id`, `get_session_detail_by_id`, `get_open_session`, `list_active_sessions`, `list_sessions`, `count_sessions`, `create_session`, `get_open_segment`, `get_max_segment_index`, `create_segment`, `create_review_audit`, `get_active_entertainment_session`. |
| Services | `backend/app/services/focus_service.py` *(new)* | Owns `immediate_transaction` boundaries and Commit-Before-409 wrappers: `recover_interrupted_focus_sessions`, `start_focus_session`, `pause_focus_session`, `resume_focus_session`, `complete_focus_session`, `cancel_focus_session`, `review_focus_session`, strictly read-only `get_current_focus_session`, `get_focus_session_detail`, `list_focus_sessions`. Reuses `parse_uuidv4`, `validate_idempotency_key`, `compute_request_hash`, `lookup_cached_response`, `store_cached_response`, `reward_service.calculate_reward`, and `wallet_service.earn_credits_in_tx`. |
| API Router | `backend/app/api/v1/sessions.py` *(new)* + `router.py` *(modified)* | Registers `/sessions` endpoints (`/current` before `/{session_id}`); parses optional vs required `Idempotency-Key` header cleanly. |
| Lifespan | `backend/app/main.py` *(modified)* | Calls `recover_interrupted_focus_sessions(engine)` after `initialize_default_policy(engine)` inside `_lifespan`. |

---

## 10. Error & Validation Matrix

| HTTP Status | Error Code | Trigger Conditions |
|---|---|---|
| `400` | `MISSING_IDEMPOTENCY_KEY` | Missing or whitespace-blank `Idempotency-Key` header on `/complete` or `/review` |
| `403` | `INVALID_HOST` / `ORIGIN_NOT_ALLOWED` / `CSRF_FAILED` / `LOCAL_SERVICE_NOT_ENABLED` | `LocalhostSecurityMiddleware` protections |
| `404` | `SESSION_NOT_FOUND` | Valid UUIDv4 `session_id` does not match any `focus_sessions` row |
| `409` | `ACTIVE_SESSION_EXISTS` | `POST /sessions` when any `active`, `paused`, or `needs_review` focus session already exists |
| `409` | `CONFLICTING_ACTIVE_SESSION` | `POST /sessions` or `POST /sessions/{id}/resume` when an `entertainment_sessions` row is `active` |
| `409` | `SESSION_NEEDS_REVIEW` | `pause`, `resume`, `complete`, or `cancel` (`Q2` Approved) on a `needs_review` session — **or** open segment exceeding `14,400`s on `complete`, `pause`, or `cancel` (`Q3-B` Approved, after committing `needs_review`) |
| `409` | `INVALID_STATE_TRANSITION` | Any other illegal source state (e.g., pausing a `paused` session, completing `completed`/`cancelled` after 7d cache expiry or with a new key, reviewing non-`needs_review`) |
| `409` | `IDEMPOTENCY_KEY_CONFLICT` | Reused `Idempotency-Key` with different payload/session within 7d cache, or across sessions in `wallet_transactions` permanently |
| `422` | `VALIDATION_ERROR` | Malformed/non-v4 `session_id` or `Idempotency-Key`, blank `title`/`category`/`review_note`, `notes > 2,000` chars, booleans/floats/strings for integer fields, `approved_active_seconds < 0` or `> raw_elapsed_seconds`, valid-segment accumulation exceeding `POSTGRES_INT32_MAX`, non-monotonic `now_utc < segment.started_at`, `approved_active_seconds` on `discard_session`, extra unknown JSON keys, bad `status`/`limit`/`offset` |
| `500` | `INTERNAL_ERROR` | Zero or multiple active reward policies during `start`/`complete`/`review` reward lookup; corrupted `paused` or `needs_review` open-segment invariant detected during runtime transitions |

*(Selective `IntegrityError` handling in `focus_service`: translate only recognized `uq_focus_sessions_single_open` → `409 ACTIVE_SESSION_EXISTS` and `uq_idempotency_op_key` → `409 IDEMPOTENCY_KEY_CONFLICT`; propagate unexpected constraint failures and roll back.)*

---

## 11. Test Strategy (`backend/tests/test_focus_sessions.py` & `test_database.py`)

Using real temporary SQLite databases via `build_engine()` and Alembic `upgrade head`:

1. **Lifecycle, Input Limits & State Machine Transitions:**
   - Every valid path (`start`, `pause`, `resume`, `complete` from `active` and `paused` [`Q1`], `cancel` from `active`/`paused`, `review/adjust_and_complete`, `review/discard_session`) and every invalid path (`pause` from `paused`/`needs_review`/`completed`/`cancelled`, `resume` from `active`/`needs_review`/`completed`/`cancelled`, `complete` from `needs_review`/`completed`/`cancelled`, `cancel` from `needs_review` [`409 SESSION_NEEDS_REVIEW`, `Q2`]/`completed`/`cancelled`, `review` from `active`/`paused`/`completed`/`cancelled`).
   - Start `notes` boundary: `2,000` chars accepted, `2,001` chars rejected (`422 VALIDATION_ERROR`), whitespace-only normalized to `None`; `session_mode` defaults to `"manual_online"` (`"manual_offline"` accepted, invalid modes rejected `422`).
2. **Segment Arithmetic, Paused-Time Exclusion & Duration Overflow:**
   - Multi-segment session (`active` 40s → `paused` 600s → `active` 50s → `complete`) verifies `total_active_seconds == 90` (`600s` paused completely excluded) and `reward_seconds_granted == 180` (2:1 default policy).
   - `paused_at` lifecycle, monotonic `segment_index` (`1, 2, 3...`), and single open segment invariant.
   - Cumulative overflow on valid segment (`<= 14,400`s) where `prior_total + measured_seg_elapsed > POSTGRES_INT32_MAX` (tested across `pause`, `complete`, `cancel`): returns `422 VALIDATION_ERROR`, leaves open segment untouched, and rolls back atomically.
3. **Single Open Focus Session, Start 7-Day Idempotency (`Q6`) & Concurrency (`threading.Barrier(4)` + independent engines):**
   - Second `POST /sessions` while `active`, `paused`, or `needs_review` returns `409 ACTIVE_SESSION_EXISTS`.
   - Optional `Idempotency-Key` on `POST /sessions`: same key + payload within 7 days replays `201`; mismatch raises `409 IDEMPOTENCY_KEY_CONFLICT`; after 7-day expiry/pruning, same key is pruned and treated as a new start (`409 ACTIVE_SESSION_EXISTS` if open session exists, else `201` new session).
   - 4 concurrent `POST /sessions` calls: exactly 1 succeeds (`201`), 3 fail (`409 ACTIVE_SESSION_EXISTS`).
   - 4 concurrent `POST /sessions/{id}/complete` calls with same `Idempotency-Key` (and separately after 7-day cache pruning): at most 1 earn transaction and 1 credit lot created.
   - Concurrent `PUT /api/v1/policy` + `POST /sessions/{id}/complete` serialize cleanly (`complete` uses the policy assigned at commit time cleanly via `BEGIN IMMEDIATE`).
4. **Recovery, Four-Hour Boundary (`Q3-B`), Clamped Review Baselines & Startup Invariants:**
   - `14,400s` exact boundary succeeds across `pause`, `complete`, and `cancel`.
   - `14,401s` open segment triggers `needs_review` across `pause`, `complete`, AND `cancel` (`Q3-B`), returns `409 SESSION_NEEDS_REVIEW`, and **persists `needs_review` + closed segment + bounded `raw_elapsed_seconds` baseline in DB despite returning 409**.
   - Extreme clock jump (`prior_total > 0` + `measured_seg_elapsed > POSTGRES_INT32_MAX` on recovery or >4h trigger): persists bounded `POSTGRES_INT32_MAX` baseline cleanly without `IntegrityError`; review operates against that bounded `raw_elapsed_seconds` baseline.
   - Server lifespan startup (`create_app` + `TestClient` context enter): `active` session with open segment transitions to `needs_review` (`server_restart_open_segment`, open segment closed cleanly, bounded `raw_elapsed_seconds` captured); clean `paused` session remains `paused`; clean `needs_review` remains `needs_review`.
   - Startup integrity violation tests: `paused` session with open segment, `needs_review` session with open segment, or `active` session with zero open segments fails startup deterministically with `FocusRecoveryIntegrityError` and disposes the engine without mutating rows.
   - Review validation: empty/whitespace `review_note` rejected (`422`), `approved_active_seconds < 0` or `> raw_elapsed_seconds` or `bool` rejected (`422`), `approved_active_seconds` on `discard_session` rejected (`422`); immutable `focus_session_review_audits` written for both actions (`approved_active_seconds=0` on discard, FK blocks deleting parent session, `cascade="save-update, merge"`).
5. **Reward Integration, Wallet Clamping & Zero-Credit Idempotency After 7d Pruning:**
   - Policy provenance honored (including Stage 4 mid-session `PUT /api/v1/policy` reassignment `P1 → P2`, proving `complete` rewards under `P2`).
   - Full/partial cap clamping (`max_balance_seconds`) reflected accurately in `reward_seconds_granted` and wallet response.
   - **Zero-credit (`< 60s`, e.g., `59s` → `0`) completion:** returns `200`, sets `reward_seconds_granted = 0`, creates 0 `WalletTransaction`/`CreditLot` rows; retrying within 7d replays cached `200`; **after expiring/pruning `idempotency_records`, retrying `POST /complete` rejects with `409 INVALID_STATE_TRANSITION` and never rewards twice**.
   - **Positive-credit completion:** same key replays within 7d (`200`), mismatched key fails (`409 IDEMPOTENCY_KEY_CONFLICT`), post-7d retry rejects with `409 INVALID_STATE_TRANSITION`, and key reuse on a second focus session permanently rejects with `409 IDEMPOTENCY_KEY_CONFLICT`.
   - Atomic rollback: simulated failure in `earn_credits_in_tx` or `store_cached_response` rolls back segment closure, session `completed` status, and review audits cleanly.
6. **`ADR-010` Mutual Exclusion:**
   - Active `EntertainmentSession` blocks `POST /sessions` and `POST /sessions/{id}/resume` (`409 CONFLICTING_ACTIVE_SESSION`); `paused` `EntertainmentSession` allows both.
   - `threading.Barrier` concurrent focus start/resume vs active entertainment row creation serializes cleanly inside `BEGIN IMMEDIATE`.
7. **Strict Read-Only GETs, Pre-Tx UUID Validation & Localhost Security:**
   - `GET /sessions`, `/sessions/current`, `/sessions/{id}` perform zero DB writes, zero expiry materialization, zero idempotency pruning (`before == after` DB snapshots), validate `{session_id}` UUIDv4 before DB/tx access, and register `/current` before `/{session_id}`.
   - Localhost security middleware tests (`Host`, `Origin`, missing `X-Tymora-Request` `403`, wrong method `405`).
8. **Migration `0004` (`backend/tests/test_database.py`):**
   - Populated `upgrade` (`0003 → 0004`), `alembic check`, `downgrade -1` (`0004 → 0003`), re-upgrade: preserves rows, preserves `NULL` on open `FocusSessionSegment.duration_seconds`, preserves `uq_focus_sessions_single_open` and `uq_focus_segment_single_open` exact SQLite `WHERE` predicates, verifies `PRAGMA foreign_keys == 1` and `PRAGMA foreign_key_check == []`, enforces `> 2,147,483,647` runtime `IntegrityError` across all 4 columns.
   - Historical invalid duration preflight failure (`> 2,147,483,647`) rolls back cleanly without altering rows; offline `--sql` generation raises `RuntimeError`.

---

## 12. Owner Decisions — Approved (`Q1`–`Q6`)

All six Stage 5 design decisions have been explicitly approved by the repository owner:

| Question | Decision | Binding Contract |
|---|---|---|
| **Q1** | **Option A (OWNER APPROVED)** | Allow `POST /api/v1/sessions/{session_id}/complete` directly from both `active` and `paused`. When `paused`, verify zero open segments, clear `paused_at = None`, preserve closed `total_active_seconds`, and execute reward/wallet settlement cleanly. |
| **Q2** | **Option A (OWNER APPROVED)** | Disallow raw `POST /api/v1/sessions/{session_id}/cancel` when `status == 'needs_review'` (return `409 SESSION_NEEDS_REVIEW`). Discard/recovery of interrupted sessions must go through `POST /api/v1/sessions/{session_id}/review` with `action="discard_session"` and a mandatory `review_note` (`focus_session_review_audits`). |
| **Q3** | **Option B (OWNER APPROVED)** | Enforce the 4-hour (`> 14,400`s) open-segment interruption guard uniformly across **`complete`, `pause`, AND `cancel`**, preserving the literal `ADR-008` trigger without narrowing it to `pause`/`complete` only. |
| **Q4** | **Option A (OWNER APPROVED)** | Idle `GET /api/v1/sessions/current` returns `200 OK` with `{"session": null, "as_of": "<UTC ISO-8601 Z>"}`. |
| **Q5** | **Option A (OWNER APPROVED)** | `session_mode` on `POST /api/v1/sessions` is optional and defaults to `"manual_online"`, accepting `Literal["manual_online", "manual_offline"]`. This records the mode label only and implies no offline-sync behavior (`FEAT-105` remains post-v0.1). |
| **Q6** | **Option A (OWNER APPROVED)** | Honor an optional `Idempotency-Key` header on `POST /api/v1/sessions` using the existing **7-day** `idempotency_records` cache (`lookup_cached_response` / `store_cached_response`) inside the same `BEGIN IMMEDIATE` transaction. Records expire after `7` days; no permanent start-key guarantee is implied. |

*No unresolved architectural questions remain in Stage 5. The owner approved all six decisions and separately authorized implementation; the implementation is complete and merged through PR `#8`. PR `#9` subsequently added cross-stage integration/regression coverage. This document is retained as the accepted architecture decision record, not as a pending proposal.*

---

## 13. Stage 5 Definition of Done & Implementation Record

### Original Proposed Sequence (Completed in PR `#8`)
1. Create Stage 5 implementation branch from verified `main`.
2. Add ORM upper-bound `CheckConstraint`s in `backend/app/models/focus.py` and create self-contained online-only `0004_focus_persisted_duration_bounds.py` + `test_database.py` migration tests.
3. Implement `backend/app/schemas/focus.py` and `backend/app/repositories/focus_repository.py`.
4. Implement `backend/app/services/focus_service.py` (state machine, Commit-Before-409 recovery/4h guard, `ADR-010` mutual exclusion, `reward_service` + `wallet_service` integration, idempotency, startup recovery).
5. Wire `backend/app/api/v1/sessions.py`, `router.py`, and `_lifespan` startup recovery in `main.py`.
6. Wrote comprehensive `backend/tests/test_focus_sessions.py`, ran Stage 5 verification (`pytest -v`, `pip check`, temporary-DB Alembic lifecycle), and synchronized normative docs (`API_SPEC.md`, `DATABASE.md`, `FEATURE_BACKLOG.md`, `FEATURE_LOG.md`, `IMPLEMENTATION_STATUS.md`, `CHANGELOG.md`, `TEST_PLAN.md`, `TEST_RESULTS.md`, `KNOWN_ISSUES.md`, `CURRENT_HANDOFF.md`).

**Completion evidence:** PR `#8` merged the Stage 5 implementation; its reported verification included 29 focus-session tests and 239 passing backend tests. PR `#9` then merged the Stage 6 cross-stage integration suite (6 integration tests) and final regression record (245 passing backend tests reported). See [TEST_RESULTS.md](../testing/TEST_RESULTS.md) for the run-by-run evidence and its provenance.
