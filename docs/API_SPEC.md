# Tymora API Specification (v0.1 Approved Direction)

> **Status:** Updated with Approved Architecture Decisions — Awaiting Final Sign-Off  
> **Base URL:** `http://127.0.0.1:8000/api/v1`  
> **Content Type:** `application/json; charset=utf-8`  
> **Note:** Only `GET /api/v1/health` exists as an initialization stub. Domain endpoints below will be implemented after final review.

---

## 1. API Versioning & Client Resilience

- All endpoints are versioned under `/api/v1`.
- Breaking contract changes after v1 stabilization require `/api/v2`.
- OpenAPI specs are served locally at `/api/v1/docs` and `/api/v1/openapi.json`.
- **Read-Only GET Guarantee:** `GET` endpoints **never** mutate wallet state, expire rows in the database, or trigger side effects.
- **Eventual Sync Readiness:** Responses return server UTC timestamps, UUIDs, and policy versions/timestamps; mutating endpoints use `Idempotency-Key` so future clients can cache policies and recover cleanly from temporary disconnections.

---

## 2. Security & CSRF Strategy

- **Loopback Binding:** Backend binds strictly to `127.0.0.1:8000` and is never exposed publicly.
- **Host & Origin Validation:** Requests with unexpected `Host` headers (DNS rebinding defense) or disallowed `Origin`/`Referer` headers are rejected.
- **Restricted CORS:** Only explicit local dashboard origins are permitted; Vite proxies `/api` → `http://127.0.0.1:8000` during development.
- **CSRF Protection:** State-changing requests (`POST`, `PUT`, `PATCH`, `DELETE`) enforce CSRF validation without embedding any permanent API secret in the frontend bundle.
- **No Frontend Secrets:** `dashboard/` never bundles static API keys or tokens.

---

## 3. Common Conventions

- **Identifiers:** UUIDv4 strings.
- **Timestamps:** UTC ISO-8601 strings ending in `Z` (e.g., `"2026-12-19T09:15:30Z"`).
- **Time & Credit Units:** Integer seconds everywhere (`60`, `10800`, `172800`).
- **Idempotency:**
  - `POST /api/v1/sessions/{session_id}/complete`, `POST /api/v1/sessions/{session_id}/review`, and `POST /api/v1/entertainment-sessions/{session_id}/stop` require an `Idempotency-Key` header (UUIDv4 string, max 64 chars).
  - Replaying the same `Idempotency-Key` with an identical payload returns the original status code and body without re-executing mutations.
  - Reusing the same `Idempotency-Key` with a **mismatched payload or target resource** returns `HTTP 409 Conflict` (`IDEMPOTENCY_KEY_CONFLICT`).

---

## 4. Standard Error Handling

All `4xx` and `5xx` responses use a consistent JSON error envelope:

```json
{
  "error": {
    "code": "INSUFFICIENT_CREDITS",
    "message": "Available balance (600s) is less than required credits (1800s).",
    "details": {
      "available_seconds": 600,
      "requested_seconds": 1800
    }
  }
}
```

### Standard HTTP Status Codes

| Status | Meaning | Typical Error Codes |
| --- | --- | --- |
| `400 Bad Request` | Malformed request or missing `Idempotency-Key` | `MISSING_IDEMPOTENCY_KEY`, `INVALID_REQUEST` |
| `403 Forbidden` | Failed `Host`, `Origin`, or CSRF check | `INVALID_HOST`, `CSRF_FAILED`, `ORIGIN_NOT_ALLOWED` |
| `404 Not Found` | Resource ID does not exist | `SESSION_NOT_FOUND`, `ENTERTAINMENT_SESSION_NOT_FOUND`, `POLICY_NOT_FOUND` |
| `409 Conflict` | Invalid state transition, concurrent open session, insufficient balance, idempotency mismatch | `INVALID_STATE_TRANSITION`, `ACTIVE_SESSION_EXISTS`, `SESSION_NEEDS_REVIEW`, `INSUFFICIENT_CREDITS`, `IDEMPOTENCY_KEY_CONFLICT` |
| `422 Unprocessable Entity` | Schema/field validation failure | `VALIDATION_ERROR` |
| `500 Internal Server Error` | Unexpected server or transaction failure | `INTERNAL_ERROR` |

---

## 5. Endpoint Catalogue (v0.1 Proposed)

| Domain | Method | Path | Purpose | Idempotency Key |
| --- | --- | --- | --- | --- |
| System | `GET` | `/api/v1/health` | Liveness check | No |
| Focus Sessions | `POST` | `/api/v1/sessions` | Start manual focus session (only 1 non-terminal allowed) | Optional |
| Focus Sessions | `GET` | `/api/v1/sessions` | List focus sessions (paginated) | No |
| Focus Sessions | `GET` | `/api/v1/sessions/current` | Get current non-terminal focus session (if any) | No |
| Focus Sessions | `GET` | `/api/v1/sessions/{session_id}` | Get focus session & active segments | No |
| Focus Sessions | `POST` | `/api/v1/sessions/{session_id}/pause` | Close active segment; enter `paused` | No |
| Focus Sessions | `POST` | `/api/v1/sessions/{session_id}/resume` | Open new active segment; enter `active` | No |
| Focus Sessions | `POST` | `/api/v1/sessions/{session_id}/complete` | Complete session & grant reward | **Required** |
| Focus Sessions | `POST` | `/api/v1/sessions/{session_id}/review` | Resolve an interrupted (`needs_review`) session | **Required** |
| Focus Sessions | `POST` | `/api/v1/sessions/{session_id}/cancel` | Cancel session without reward | No |
| Entertainment | `POST` | `/api/v1/entertainment-sessions` | Start a timed entertainment session | Optional |
| Entertainment | `GET` | `/api/v1/entertainment-sessions` | List entertainment sessions | No |
| Entertainment | `GET` | `/api/v1/entertainment-sessions/{session_id}` | Get entertainment session details | No |
| Entertainment | `POST` | `/api/v1/entertainment-sessions/{session_id}/stop` | Stop session & deduct actual duration credits (FIFO expiry) | **Required** |
| Wallet | `GET` | `/api/v1/wallet` | Read-only computed balance & non-expired credit lots | No |
| Wallet | `GET` | `/api/v1/wallet/transactions` | List immutable ledger transactions | No |
| Policy | `GET` | `/api/v1/policy` | Get active reward policy configuration | No |
| Policy | `PUT` | `/api/v1/policy` | Create new active reward policy version | No |

---

## 6. Endpoint Specifications

### 6.1 System Health

#### `GET /api/v1/health`

**Response `200 OK`:**
```json
{
  "status": "ok"
}
```

---

### 6.2 Focus Sessions

#### `POST /api/v1/sessions` — Start Manual Focus Session

Starts a new manual focus session in `active` status and creates segment #1 in `focus_session_segments`. Returns `409 ACTIVE_SESSION_EXISTS` if any session is currently `active`, `paused`, or `needs_review`.

**Request Body:**
```json
{
  "title": "Deep work on Tymora backend design",
  "category": "coding",
  "notes": "Drafting database schema",
  "session_mode": "manual_online"
}
```

**Validation Rules:**
- `title`: required string, 1–120 characters, trimmed non-empty.
- `category`: required string, 1–50 characters.
- `notes`: optional string, max 1000 characters.
- `session_mode`: `"manual_online"` | `"manual_offline"`. Manual sessions are always `is_self_reported: true` and `verification_status: "self_reported"`.

**Response `201 Created`:**
```json
{
  "id": "b7b7c2d0-8f4d-4c4e-9f35-1c2d3e4f5a6b",
  "title": "Deep work on Tymora backend design",
  "category": "coding",
  "notes": "Drafting database schema",
  "session_mode": "manual_online",
  "is_self_reported": true,
  "verification_status": "self_reported",
  "status": "active",
  "started_at": "2026-12-19T09:00:00Z",
  "paused_at": null,
  "ended_at": null,
  "total_active_seconds": 0,
  "current_elapsed_seconds": 0,
  "reward_seconds_granted": null,
  "interruption_reason": null,
  "policy_id": "2c91a4a2-7b1c-4a0d-b532-99c1d2e3f4a5",
  "segments": [
    {
      "id": "11111111-2222-4333-8444-555555555555",
      "segment_index": 1,
      "started_at": "2026-12-19T09:00:00Z",
      "ended_at": null,
      "duration_seconds": null
    }
  ],
  "created_at": "2026-12-19T09:00:00Z",
  "updated_at": "2026-12-19T09:00:00Z"
}
```

---

#### `POST /api/v1/sessions/{session_id}/pause` & `/resume`

- **`pause` (`active` → `paused`):** Closes the open `focus_session_segments` row (`ended_at = now_utc`, `duration_seconds = int((ended_at - started_at).total_seconds())`) and updates `total_active_seconds`. Paused periods do not create segments and never earn rewards.
- **`resume` (`paused` → `active`):** Opens a new `focus_session_segments` row with `segment_index + 1` and `started_at = now_utc`.

---

#### `POST /api/v1/sessions/{session_id}/complete` — Complete Session & Earn Credits

Transitions `active` or `paused` → `completed`. Rejects `needs_review` sessions with `409 SESSION_NEEDS_REVIEW` (must use `/review` instead).

**Headers:** `Idempotency-Key: <uuid>` (required)

Inside an atomic transaction:
1. Materializes overdue expired credit lots.
2. Closes any open segment and sums all `focus_session_segments.duration_seconds` into `total_active_seconds`.
3. Applies reward rules:
   - If `total_active_seconds < 60`: `raw_reward_seconds = 0`.
   - Else (`total_active_seconds >= 60`): `raw_reward_seconds = (total_active_seconds * 2) // 1` (exact active seconds × 2).
4. Clamps against `max_balance_seconds` (`10800`s); excess is forfeited at grant time.
5. Inserts `earn` ledger transaction and `credit_lot` (`expires_at = now_utc + 172800s`) if `credited_seconds > 0`.

**Response `200 OK`:**
```json
{
  "session": {
    "id": "b7b7c2d0-8f4d-4c4e-9f35-1c2d3e4f5a6b",
    "status": "completed",
    "total_active_seconds": 1830,
    "reward_seconds_granted": 3660,
    "ended_at": "2026-12-19T09:30:30Z"
  },
  "reward": {
    "raw_reward_seconds": 3660,
    "credited_seconds": 3660,
    "capped_forfeited_seconds": 0,
    "below_minimum_threshold": false,
    "expires_at": "2026-12-21T09:30:30Z",
    "transaction_id": "a1111111-2222-4333-8444-555555555555"
  },
  "wallet_balance_seconds": 3660
}
```

---

#### `POST /api/v1/sessions/{session_id}/review` — Recovery Review for Interrupted Sessions

Resolves a session in `needs_review` status so interrupted sessions never silently earn unverified credits.

**Headers:** `Idempotency-Key: <uuid>` (required)

**Request Body:**
```json
{
  "action": "adjust_and_complete",
  "approved_active_seconds": 1500,
  "notes": "Laptop slept during final 2 hours; only 25m was actual work"
}
```

**Validation Rules:**
- `action`: `"adjust_and_complete"` | `"discard_session"`
- `approved_active_seconds`: required integer `>= 0` when `action == "adjust_and_complete"` (cannot exceed raw elapsed wall-clock seconds).
- If `discard_session`, transitions to `cancelled` with `0` reward.

---

#### `POST /api/v1/sessions/{session_id}/cancel` — Cancel Session

Transitions `active`, `paused`, or `needs_review` → `cancelled` with `reward_seconds_granted = 0`.

---

### 6.3 Timed Entertainment Sessions (Spending)

#### `POST /api/v1/entertainment-sessions` — Start Entertainment Session

Starts a manually controlled timed entertainment session in `active` status. Checks live read-only available balance; returns `409 INSUFFICIENT_CREDITS` if balance is `<= 0`.

**Request Body:**
```json
{
  "activity_label": "YouTube",
  "notes": "Watching documentary"
}
```

**Validation Rules:**
- `activity_label`: required string, 1–80 characters.
- `notes`: optional string, max 500 characters.

**Response `201 Created`:**
```json
{
  "id": "e4444444-5555-4666-8777-888888888888",
  "activity_label": "YouTube",
  "notes": "Watching documentary",
  "status": "active",
  "started_at": "2026-12-19T10:00:00Z",
  "ended_at": null,
  "duration_seconds": null,
  "credits_deducted_seconds": null,
  "available_balance_seconds_at_start": 3660,
  "created_at": "2026-12-19T10:00:00Z",
  "updated_at": "2026-12-19T10:00:00Z"
}
```

---

#### `POST /api/v1/entertainment-sessions/{session_id}/stop` — Stop Entertainment Session & Deduct Credits

Stops an `active` entertainment session, records actual integer `duration_seconds = int((ended_at - started_at).total_seconds())`, and atomically deducts credits from non-expired `credit_lots` in **earliest-expiring-first** order.

**Headers:** `Idempotency-Key: <uuid>` (required)

**Request Body:** Optional `{}` (or `{ "notes": "Finished episode" }`).

**Response `200 OK`:**
```json
{
  "entertainment_session": {
    "id": "e4444444-5555-4666-8777-888888888888",
    "activity_label": "YouTube",
    "status": "completed",
    "started_at": "2026-12-19T10:00:00Z",
    "ended_at": "2026-12-19T10:25:00Z",
    "duration_seconds": 1500,
    "credits_deducted_seconds": 1500
  },
  "transaction": {
    "id": "d2222222-3333-4444-8555-666666666666",
    "transaction_type": "spend",
    "amount_seconds": -1500,
    "created_at": "2026-12-19T10:25:00Z"
  },
  "allocations": [
    {
      "credit_lot_id": "c9999999-1111-4222-8333-444444444444",
      "seconds_deducted": 1500
    }
  ],
  "wallet_balance_seconds": 2160
}
```

---

### 6.4 Entertainment Wallet (Read-Only Queries)

#### `GET /api/v1/wallet` — Get Wallet Balance & Active Lots

Strictly read-only (`GET` never mutates database state). Excludes lots with `expires_at <= now_utc` from `balance_seconds` and `active_lots`.

**Response `200 OK`:**
```json
{
  "balance_seconds": 2160,
  "max_balance_seconds": 10800,
  "remaining_capacity_seconds": 8640,
  "next_expiry_at": "2026-12-21T09:30:30Z",
  "next_expiry_seconds": 2160,
  "active_lots": [
    {
      "id": "c9999999-1111-4222-8333-444444444444",
      "remaining_seconds": 2160,
      "initial_seconds": 3660,
      "created_at": "2026-12-19T09:30:30Z",
      "expires_at": "2026-12-21T09:30:30Z"
    }
  ],
  "computed_at": "2026-12-19T10:26:00Z"
}
```

---

#### `GET /api/v1/wallet/transactions` — Ledger History

Read-only paginated ledger query supporting `transaction_type` (`earn` | `spend` | `expire`), `from_utc`, `to_utc`, `limit` (`1..100`), and `offset` (`>= 0`).

---

### 6.5 Reward Policy Configuration

#### `GET /api/v1/policy` & `PUT /api/v1/policy`

- `GET /api/v1/policy`: Returns the active policy (`earn_ratio_numerator: 2`, `earn_ratio_denominator: 1`, `max_balance_seconds: 10800`, `credit_expiry_seconds: 172800`, `min_earning_interval_seconds: 60`).
- `PUT /api/v1/policy`: Creates a new active policy version without altering historical sessions or existing credit lot expiry timestamps.

---

## 7. Remaining Unresolved Details

1. **Entertainment Overdraft Behavior on `stop`:** If a timed entertainment session runs longer than the available balance at stop time, confirm whether `stop` clamps deduction to available balance (with audit flag) vs returning `HTTP 409` (and if `409`, what fallback closes the open session).
2. **Entertainment Session Pause/Cancel:** Confirm whether `entertainment-sessions` in v0.1 need `pause`/`resume`/`cancel` endpoints or strictly `start`/`stop`.
3. **Exact CSRF Header/Token Contract:** Confirm whether Vite dev + localhost production uses `Origin`/`Sec-Fetch-Site` + custom header (`X-Tymora-Request`) or double-submit CSRF cookie/header.
