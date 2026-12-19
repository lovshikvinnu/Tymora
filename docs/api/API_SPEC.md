# Tymora API Specification (v0.1 Approved)

> **Status:** Approved Contract Specification (Milestone 1 + Milestone 2 Stages 1–5 Implemented)  
> **Base URL:** `http://127.0.0.1:8000/api/v1`  
> **Content Type:** `application/json; charset=utf-8`  
> **Note:** Currently implemented endpoints: `GET /api/v1/health`, `POST`/`GET /api/v1/sessions*`, `GET /api/v1/wallet`, `GET /api/v1/wallet/transactions`, `GET /api/v1/policy`, and `PUT /api/v1/policy`. Remaining entertainment-session endpoints (`entertainment-sessions`) are deferred to Milestone 3.

---

## 1. API Versioning & Client Resilience

- All endpoints are versioned under `/api/v1`.
- Breaking changes after v1 stabilization require `/api/v2`.
- OpenAPI docs are served locally at `/api/v1/docs` and `/api/v1/openapi.json`.
- **Read-Only GET Guarantee:** `GET` endpoints **never** mutate wallet state or write `expire` ledger entries.
- **Eventual Sync Readiness:** Responses return server UTC timestamps, UUIDs, and policy timestamps/IDs so future clients can cache policies and recover safely from temporary disconnections; `Idempotency-Key` applies only to mutating endpoints explicitly listed in §3 and their individual endpoint contracts (explicitly excluding `PUT /api/v1/policy`, which does not require `Idempotency-Key` and uses identical-policy detection to return the existing active policy with zero database writes, no new policy row, no session reassignment, and no audit records when all five fields are unchanged).

---

## 2. Security & CSRF Controls (`ADR-006`)

- **Loopback Binding:** Backend binds strictly to `127.0.0.1:8000` (never `0.0.0.0` or public internet).
- **Defense-in-Depth for State-Changing Browser Requests (`POST`, `PUT`, `PATCH`, `DELETE`):**
  - **Host Validation:** Allow only approved loopback `Host` values (prevents DNS rebinding).
  - **Origin Validation:** Allow only explicit local dashboard origins.
  - **Sec-Fetch-Site Validation (where sent):** Reject cross-site browser requests.
  - **Required Custom Header:** Must include `X-Tymora-Request` (e.g., `X-Tymora-Request: 1`).
  - **Strict CORS Allowlist:** Configured via `TYMORA_CORS_ORIGINS`; Vite dev proxy forwards `/api` → `http://127.0.0.1:8000`.
  - **CSRF Rejection:** Invalid Host/Origin/Sec-Fetch-Site or missing `X-Tymora-Request` returns `403 Forbidden`.
- **No Frontend Secrets:** Permanent API secrets are never embedded in `dashboard/` bundles.
- **Browser vs Trusted Local Service Requests:** See [SECURITY.md](../architecture/SECURITY.md) for how future non-browser local agents are authenticated separately from browser CSRF rules.

---

## 3. Common Conventions

- **Identifiers:** UUIDv4 strings.
- **Timestamps:** UTC ISO-8601 strings ending in `Z` (e.g., `"2026-12-19T09:15:30Z"`).
- **Time & Credit Units:** Integer seconds everywhere (`60`, `10800`, `14400`, `172800`).
- **Idempotency:**
  - `POST /api/v1/sessions/{session_id}/complete`, `POST /api/v1/sessions/{session_id}/review`, and `POST /api/v1/entertainment-sessions/{session_id}/stop` require `Idempotency-Key: <uuid>` (max 64 chars).
  - Replaying the same `Idempotency-Key` with an identical payload returns the cached response.
  - Reusing the same `Idempotency-Key` with a **mismatched payload or target resource** returns `HTTP 409 Conflict` (`IDEMPOTENCY_KEY_CONFLICT`).

---

## 4. Standard Error Handling

```json
{
  "error": {
    "code": "INSUFFICIENT_CREDITS",
    "message": "Available unexpired wallet balance is 0s; cannot start entertainment session.",
    "details": {
      "available_seconds": 0
    }
  }
}
```

| Status | Meaning | Typical Error Codes |
| --- | --- | --- |
| `400 Bad Request` | Malformed request or missing `Idempotency-Key` | `MISSING_IDEMPOTENCY_KEY`, `INVALID_REQUEST` |
| `403 Forbidden` | Failed `Host`, `Origin`, `Sec-Fetch-Site`, or `X-Tymora-Request` CSRF check | `INVALID_HOST`, `ORIGIN_NOT_ALLOWED`, `CSRF_FAILED` |
| `404 Not Found` | Resource ID does not exist | `SESSION_NOT_FOUND`, `ENTERTAINMENT_SESSION_NOT_FOUND`, `POLICY_NOT_FOUND` |
| `409 Conflict` | Invalid state transition, concurrent open session, active cross-session mutual exclusion conflict, insufficient balance on start, review required, idempotency mismatch | `INVALID_STATE_TRANSITION`, `ACTIVE_SESSION_EXISTS`, `ACTIVE_ENTERTAINMENT_SESSION_EXISTS`, `CONFLICTING_ACTIVE_SESSION`, `SESSION_NEEDS_REVIEW`, `INSUFFICIENT_CREDITS`, `IDEMPOTENCY_KEY_CONFLICT` |
| `422 Unprocessable Entity` | Schema/field validation failure | `VALIDATION_ERROR` |
| `500 Internal Server Error` | Unexpected server or transaction failure | `INTERNAL_ERROR` |

---

## 5. Endpoint Catalogue (v0.1)

| Domain | Method | Path | Purpose | Idempotency Key |
| --- | --- | --- | --- | --- |
| System | `GET` | `/api/v1/health` | Liveness check | No |
| Focus Sessions | `POST` | `/api/v1/sessions` | Start focus session (max 1 non-terminal) | Optional |
| Focus Sessions | `GET` | `/api/v1/sessions` | List focus sessions (paginated) | No |
| Focus Sessions | `GET` | `/api/v1/sessions/current` | Get current non-terminal focus session | No |
| Focus Sessions | `GET` | `/api/v1/sessions/{session_id}` | Get focus session, segments & review audit | No |
| Focus Sessions | `POST` | `/api/v1/sessions/{session_id}/pause` | Close active segment; enter `paused` | No |
| Focus Sessions | `POST` | `/api/v1/sessions/{session_id}/resume` | Open new active segment; enter `active` | No |
| Focus Sessions | `POST` | `/api/v1/sessions/{session_id}/complete` | Complete session & grant reward | **Required** |
| Focus Sessions | `POST` | `/api/v1/sessions/{session_id}/review` | Resolve `needs_review` session with audit | **Required** |
| Focus Sessions | `POST` | `/api/v1/sessions/{session_id}/cancel` | Cancel focus session without reward | No |
| Entertainment | `POST` | `/api/v1/entertainment-sessions` | Start timed entertainment session (requires balance > 0; max 1 non-terminal) | Optional |
| Entertainment | `GET` | `/api/v1/entertainment-sessions` | List entertainment sessions (paginated) | No |
| Entertainment | `GET` | `/api/v1/entertainment-sessions/current` | Get current non-terminal entertainment session | No |
| Entertainment | `GET` | `/api/v1/entertainment-sessions/{session_id}` | Get entertainment session & segments | No |
| Entertainment | `POST` | `/api/v1/entertainment-sessions/{session_id}/pause` | Close active segment; enter `paused` | No |
| Entertainment | `POST` | `/api/v1/entertainment-sessions/{session_id}/resume` | Open new active segment; enter `active` | No |
| Entertainment | `POST` | `/api/v1/entertainment-sessions/{session_id}/stop` | Stop session & settle consumed credits (FIFO + overdraft audit) | **Required** |
| Wallet | `GET` | `/api/v1/wallet` | Read-only balance & non-expired credit lots | No |
| Wallet | `GET` | `/api/v1/wallet/transactions` | Read-only paginated ledger history | No |
| Policy | `GET` | `/api/v1/policy` | Get active reward policy | No |
| Policy | `PUT` | `/api/v1/policy` | Create new active reward policy version | No |

*(Note: Entertainment sessions intentionally have **no `cancel` endpoint** in v0.1; previous consumption must never be erased.)*

---

## 6. Key Endpoint Specifications

### 6.1 Focus Sessions (`Implemented in Stage 5`)

#### `POST /api/v1/sessions` (`201 Created`)
Requires `X-Tymora-Request` (browser); `Idempotency-Key` is **optional** (UUIDv4 `<= 64` chars, retained **7 days** in `idempotency_records` with no permanent start-key guarantee after expiry).
- Payload (`extra="forbid"`): `title` (`1..120` chars), `category` (`1..50` chars), optional `notes` (`<= 2,000` chars; whitespace-only normalized to `None`), optional `session_mode` (`"manual_online" | "manual_offline"`, defaulting to `"manual_online"` — mode label only, not offline sync).
- Starts a new manual focus session in `active` status and creates segment `#1` (`ended_at: null`, `duration_seconds: null`).
- Returns `409 ACTIVE_SESSION_EXISTS` if any focus session is `active`, `paused`, or `needs_review`, and `409 CONFLICTING_ACTIVE_SESSION` if an entertainment session is currently `active` (`ADR-010`). Manual sessions are always `is_self_reported: true` and `verification_status: "self_reported"`.

#### `GET /api/v1/sessions`, `GET /api/v1/sessions/current`, and `GET /api/v1/sessions/{session_id}`
Strictly read-only (`Host` check only; zero DB writes, zero expiry materialization, zero idempotency pruning):
- `GET /api/v1/sessions`: Paginated (`limit` `1..100` default `20`; `offset >= 0` default `0`), optional `status` and `category` filters, ordered `started_at DESC, id DESC`.
- `GET /api/v1/sessions/current`: Returns `200 OK` with `{"session": FocusSessionDetailResponse | null, "as_of": "<UTC Z>"}` (`session: null` when idle per `Q4`).
- `GET /api/v1/sessions/{session_id}`: Validates UUIDv4 (`422 VALIDATION_ERROR` if malformed/non-v4; `404 SESSION_NOT_FOUND` if missing) and returns full detail including `segments` (`segment_index ASC`), `review_audits`, and `policy_audits` (`sequence_number ASC`).

#### `POST /api/v1/sessions/{session_id}/pause`, `/resume`, and `/cancel`
- `pause` (`active` → `paused`): Closes the open `focus_session_segments` row; if open segment `> 14,400`s, commits bounded `needs_review` state (`interruption_reason = "segment_exceeded_4h"`) before returning `409 SESSION_NEEDS_REVIEW`; if valid segment accumulation (`<= 14,400`s) would exceed `2,147,483,647`, rolls back and returns `422 VALIDATION_ERROR`. Paused sessions remain `paused` across server restarts and never earn rewards for paused time.
- `resume` (`paused` → `active`): Checks inside `BEGIN IMMEDIATE` that no entertainment session is currently `active` (`409 CONFLICTING_ACTIVE_SESSION` otherwise), clears `paused_at`, and opens a new `focus_session_segments` row.
- `cancel` (`active` | `paused` → `cancelled`): Disallowed from `needs_review` (`409 SESSION_NEEDS_REVIEW`, `Q2`; must use `/review` `discard_session`). On `active`, enforces the same `> 14,400`s Commit-Before-409 guard (`Q3-B`) and `<= 2,147,483,647` bound; otherwise sets `reward_seconds_granted: 0` without wallet mutations.

#### `POST /api/v1/sessions/{session_id}/complete`
Requires `Idempotency-Key` (`400 MISSING_IDEMPOTENCY_KEY` if missing/blank; `422 VALIDATION_ERROR` if malformed/non-v4) and `X-Tymora-Request`.
- Allowed from both `active` and `paused` (`Q1`).
- Rejects `needs_review` sessions with `409 SESSION_NEEDS_REVIEW` and already-terminal sessions with `409 INVALID_STATE_TRANSITION` (closing Stage 3's zero-credit post-7d replay gap).
- If `active` and open segment `> 14,400`s, commits bounded `needs_review` (`interruption_reason = "segment_exceeded_4h"`) and returns `409 SESSION_NEEDS_REVIEW`.
- Otherwise, closes any open segment, computes reward via `reward_service.calculate_reward()` under the session's current `policy_id`, grants credits atomically via `wallet_service.earn_credits_in_tx()`, sets `status: "completed"` and `reward_seconds_granted`, and caches the `200 OK` response for 7 days in the same `BEGIN IMMEDIATE` transaction.

#### `POST /api/v1/sessions/{session_id}/review` — Recovery Review (`needs_review`)
Requires `Idempotency-Key` and `X-Tymora-Request`.

**Request Body (`adjust_and_complete`):**
```json
{
  "action": "adjust_and_complete",
  "approved_active_seconds": 1500,
  "review_note": "Laptop slept during final 3 hours; confirmed 25 minutes of actual work."
}
```

**Request Body (`discard_session`):**
```json
{
  "action": "discard_session",
  "review_note": "Left timer running overnight by mistake."
}
```

**Validation Rules:**
- Session must be in `needs_review` (`409 INVALID_STATE_TRANSITION` otherwise).
- `review_note`: **mandatory** trimmed non-empty string (`1..1000` chars) for both actions.
- `approved_active_seconds`: required strict integer `0..raw_elapsed_seconds` (`<= 2,147,483,647`) for `adjust_and_complete`, and **forbidden** (`null` / omitted) for `discard_session`.
- Writes an immutable row in `focus_session_review_audits`; `adjust_and_complete` settles reward and credits atomically, while `discard_session` moves the session to `cancelled` with `total_active_seconds: 0` and `reward_seconds_granted: 0`.

---

### 6.2 Timed Entertainment Sessions

#### `POST /api/v1/entertainment-sessions` — Start Entertainment Session
Requires `X-Tymora-Request`.
- Returns `409 ACTIVE_ENTERTAINMENT_SESSION_EXISTS` if an entertainment session is already `active` or `paused`.
- Returns `409 CONFLICTING_ACTIVE_SESSION` if a focus session is currently `active`.
- Checks live non-expired wallet balance; returns `409 INSUFFICIENT_CREDITS` if balance is `<= 0`.
- Creates `entertainment_sessions` (`status: "active"`) and `entertainment_session_segments` #1.

#### `POST /api/v1/entertainment-sessions/{session_id}/pause` & `/resume`
- `pause` (`active` → `paused`): Closes the open `entertainment_session_segments` row. Paused periods do not consume credits.
- `resume` (`paused` → `active`): Checks that no focus session is currently `active` (`409 CONFLICTING_ACTIVE_SESSION` otherwise), then opens a new segment.

#### `POST /api/v1/entertainment-sessions/{session_id}/stop` — Stop & Settle
Requires `Idempotency-Key` and `X-Tymora-Request`.
- Materializes overdue expired credit lots.
- Closes any open segment and computes `total_active_seconds`.
- Deducts `min(total_active_seconds, available_unexpired_balance)` earliest-expiring-first.
- Closes session (`status: "completed"`) even if `total_active_seconds > available_balance`, recording `credits_deducted_seconds` and `overdraft_seconds`. Wallet balance never drops below `0`.

**Response `200 OK` (including overdraft settlement example):**
```json
{
  "entertainment_session": {
    "id": "e4444444-5555-4666-8777-888888888888",
    "activity_label": "YouTube",
    "status": "completed",
    "started_at": "2026-12-19T10:00:00Z",
    "ended_at": "2026-12-19T10:35:00Z",
    "total_active_seconds": 2100,
    "credits_deducted_seconds": 1800,
    "overdraft_seconds": 300
  },
  "transaction": {
    "id": "d2222222-3333-4444-8555-666666666666",
    "transaction_type": "spend",
    "amount_seconds": -1800,
    "created_at": "2026-12-19T10:35:00Z"
  },
  "allocations": [
    {
      "credit_lot_id": "c9999999-1111-4222-8333-444444444444",
      "seconds_deducted": 1800
    }
  ],
  "wallet_balance_seconds": 0
}
```

---

### 6.3 Wallet (Read-Only) & Policy

- **`GET /api/v1/wallet`** *(Implemented in Stage 3)*: Strictly read-only; never materializes expirations, mutates lots, or prunes `idempotency_records`. Reads active `RewardPolicy` (returns `500 INTERNAL_ERROR` and logs if missing/corrupted), sums active lots satisfying `status = 'active' AND expires_at > now_utc AND remaining_seconds > 0`, and returns `available_balance_seconds`, `max_balance_seconds`, `active_lots` (sorted `expires_at ASC, created_at ASC, id ASC`), and UTC `as_of`. `active_lots` items intentionally omit `status` because all returned lots are active, unexpired, and positive-balance.

**Response `200 OK` (`GET /api/v1/wallet`):**
```json
{
  "available_balance_seconds": 650,
  "max_balance_seconds": 10800,
  "active_lots": [
    {
      "id": "c9999999-1111-4222-8333-444444444444",
      "earn_transaction_id": "a1111111-2222-4333-8444-555555555555",
      "initial_seconds": 250,
      "remaining_seconds": 250,
      "expires_at": "2026-12-21T09:00:00Z",
      "created_at": "2026-12-19T09:00:00Z"
    }
  ],
  "as_of": "2026-12-19T10:00:00Z"
}
```

- **`GET /api/v1/wallet/transactions`** *(Implemented in Stage 3)*: Strictly read-only paginated ledger query. Supports optional `transaction_type` (`earn` | `spend` | `expire`), `limit` (default `20`, `1..100`), `offset` (default `0`, `>= 0`). Ordered by `created_at DESC, id DESC`; returns `{ items, total, limit, offset }`. Never exposes `idempotency_key`.

- **Permanent Earning Replay vs. 7-Day Cache Contract:**
  - While the 7-day `idempotency_records` cache retains a response (Stage 5 completion endpoints), identical retries return the exact cached HTTP response (preserving original requested/forfeited amounts).
  - Once the 7-day cache expires or is unavailable, `wallet_service.earn_credits` / `earn_credits_in_tx` permanently protects **positive** earnings via `wallet_transactions`: same `(focus_session_id, idempotency_key)` replays `credited_seconds` from the ledger with `requested_reward_seconds: null` and `forfeited_seconds: null` (`replayed: true`), rather than fabricating unavailable historical request values.
  - Zero-credit earnings create no `wallet_transactions` or `credit_lots` rows; their replay protection relies on the 7-day `idempotency_records` cache and, in Stage 5, terminal `focus_sessions` state persisted atomically in the same transaction.

### 6.3 Policy (`Implemented in Stage 4`)

- **`GET /api/v1/policy`** *(Implemented in Stage 4)*: Strictly read-only retrieval of the single active `RewardPolicy`. Returns `500 INTERNAL_ERROR` (and logs the integrity error) if zero or multiple active policies exist. Performs zero database writes, expiry materializations, or idempotency pruning.
- **`PUT /api/v1/policy`** *(Implemented in Stage 4; requires `X-Tymora-Request` and localhost security checks)*: Full-replacement payload (`extra="forbid"`, `StrictInt` rejecting booleans/floats/strings):
  - `earn_ratio_numerator`: `1 .. 2,147,483,647`
  - `earn_ratio_denominator`: `1 .. 2,147,483,647`
  - `max_balance_seconds`: `60 .. 2,147,483,647`
  - `credit_expiry_seconds`: `60 .. 2,147,483,647`
  - `min_earning_interval_seconds`: `1 .. 2,147,483,647` *(historically named column representing the minimum cumulative active focus duration threshold in seconds required to earn credits)*
- **Owner-Approved Versioning & Reassignment Rules:**
  - **Identical submission (`Q3`):** If all five fields match the current active policy, returns `200 OK` with the existing policy and performs zero database writes.
  - **Changed submission (`Q1`, `Q2`, `Q4`):** Inside `BEGIN IMMEDIATE`, atomically deactivates the old policy, inserts the new active policy, immediately reassigns all non-terminal focus sessions (`active`, `paused`, `needs_review`) to the new policy ID, and appends a `focus_session_policy_audits` row per reassigned session with a contiguous per-session `sequence_number` (`MAX(sequence_number) + 1` or `1`, ordered by `sequence_number ASC`).
  - **Historical & Wallet Preservation:** Terminal focus sessions (`completed`, `cancelled`), existing `wallet_transactions`, existing `credit_lots`, live wallet balance, and lot `expires_at` timestamps remain untouched. Lowering `max_balance_seconds` below live wallet balance is allowed without forfeiting existing credits; new earnings clamp to headroom.

#### Example `GET /api/v1/policy` & `PUT /api/v1/policy` Response (`200 OK`)

```json
{
  "id": "b1111111-2222-4333-8444-555555555555",
  "earn_ratio_numerator": 2,
  "earn_ratio_denominator": 1,
  "max_balance_seconds": 10800,
  "credit_expiry_seconds": 172800,
  "min_earning_interval_seconds": 60,
  "is_active": true,
  "created_at": "2026-12-19T12:00:00Z"
}
```

---

## 7. Related Decisions

See [ADR Index](../adr/README.md) (`ADR-003`, `ADR-004`, `ADR-005`, `ADR-006`, `ADR-007`, `ADR-008`).
