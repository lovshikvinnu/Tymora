# Tymora API Specification (v0.1 Proposed)

> **Status:** Proposed Specification — Awaiting Architecture Review  
> **Base URL:** `http://127.0.0.1:8000/api/v1`  
> **Content Type:** `application/json; charset=utf-8`  
> **Note:** Only `GET /api/v1/health` exists as an initialization stub. None of the domain endpoints below are implemented yet.

---

## 1. API Versioning

- All endpoints are versioned under the `/api/v1` URL prefix.
- Breaking changes to request/response contracts after v1 stabilization must introduce `/api/v2` rather than breaking `/api/v1` clients.
- OpenAPI documentation is served locally at `/api/v1/docs` and `/api/v1/openapi.json` when enabled.

---

## 2. Authentication Strategy

- **v0.1 (Localhost-only):** Tymora binds strictly to `127.0.0.1:8000` and is never exposed publicly.
  - Option A (Unauthenticated localhost): Rely on loopback binding + strict CORS allowlist + `Host` validation.
  - Option B (Static local token): Require `Authorization: Bearer <TYMORA_API_TOKEN>` on all endpoints except `/api/v1/health`.
  - *See Pending Architecture Decisions (Section 7) to finalize Option A vs Option B.*
- **Future Releases (Windows Agent, Browser Extension, Android Companion):** Will require explicit client/device authentication (e.g., scoped API tokens or short-lived JWTs) over encrypted local/tunnel transport.

---

## 3. Common Conventions

- **Identifiers:** UUIDv4 strings (e.g., `"8f14e45f-eaab-4c6b-8b10-4c9a8d2e1100"`).
- **Timestamps:** UTC ISO-8601 strings ending in `Z` (e.g., `"2026-12-19T09:15:30Z"`).
- **Time & Credit Units:** All durations, balances, caps, and intervals are **non-negative integers representing seconds**.
- **Idempotency:**
  - Mutating reward/spend endpoints (`POST /sessions/{session_id}/complete` and `POST /wallet/spend`) require an `Idempotency-Key` HTTP header (UUIDv4 string, max 64 chars).
  - Replaying the same `Idempotency-Key` with the identical request body returns the original HTTP status code and response payload without re-executing the mutation.
  - Reusing the same `Idempotency-Key` with a **different** request payload or target resource returns `409 Conflict` (`IDEMPOTENCY_KEY_CONFLICT`).

---

## 4. Standard Error Handling

All `4xx` and `5xx` responses use a consistent JSON error envelope:

```json
{
  "error": {
    "code": "INSUFFICIENT_CREDITS",
    "message": "Available balance (600s) is less than requested spend (1800s).",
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
| `400 Bad Request` | Malformed request or missing required header | `MISSING_IDEMPOTENCY_KEY`, `INVALID_REQUEST` |
| `401 Unauthorized` | Missing or invalid token (if local auth enabled) | `UNAUTHORIZED` |
| `404 Not Found` | Resource ID does not exist | `SESSION_NOT_FOUND`, `POLICY_NOT_FOUND` |
| `409 Conflict` | Invalid state transition, insufficient funds, idempotency mismatch | `INVALID_STATE_TRANSITION`, `ACTIVE_SESSION_EXISTS`, `INSUFFICIENT_CREDITS`, `IDEMPOTENCY_KEY_CONFLICT` |
| `422 Unprocessable Entity` | Schema/field validation failure | `VALIDATION_ERROR` |
| `500 Internal Server Error` | Unexpected server or transaction failure | `INTERNAL_ERROR` |

---

## 5. Endpoint Catalogue (v0.1 Proposed)

| Domain | Method | Path | Purpose | Idempotency Key |
| --- | --- | --- | --- | --- |
| System | `GET` | `/api/v1/health` | Liveness check | No |
| Sessions | `POST` | `/api/v1/sessions` | Start a manual focus session | Recommended / Optional |
| Sessions | `GET` | `/api/v1/sessions` | List focus sessions (paginated) | No |
| Sessions | `GET` | `/api/v1/sessions/{session_id}` | Get session details | No |
| Sessions | `POST` | `/api/v1/sessions/{session_id}/pause` | Pause an active session | No |
| Sessions | `POST` | `/api/v1/sessions/{session_id}/resume` | Resume a paused session | No |
| Sessions | `POST` | `/api/v1/sessions/{session_id}/complete` | Complete session & grant reward | **Required** |
| Sessions | `POST` | `/api/v1/sessions/{session_id}/cancel` | Cancel session without reward | No |
| Wallet | `GET` | `/api/v1/wallet` | Get current computed balance & active lots | No |
| Wallet | `POST` | `/api/v1/wallet/spend` | Spend entertainment credits (FIFO expiry) | **Required** |
| Wallet | `GET` | `/api/v1/wallet/transactions` | List immutable wallet ledger transactions | No |
| Policy | `GET` | `/api/v1/policy` | Get active reward policy configuration | No |
| Policy | `PUT` | `/api/v1/policy` | Update active reward policy configuration | No |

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

Starts a new manual focus session in `active` status. Manual sessions are always marked `is_self_reported: true` and `verification_status: "self_reported"`.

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
- `category`: required string, 1–50 characters (e.g., `coding`, `reading`, `study`, `exercise`).
- `notes`: optional string, max 1000 characters.
- `session_mode`: enum `"manual_online"` | `"manual_offline"` (default `"manual_online"`). Client cannot set verification status.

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
  "accumulated_active_seconds": 0,
  "current_elapsed_seconds": 0,
  "reward_seconds_granted": null,
  "policy_id": "2c91a4a2-7b1c-4a0d-b532-99c1d2e3f4a5",
  "created_at": "2026-12-19T09:00:00Z",
  "updated_at": "2026-12-19T09:00:00Z"
}
```

---

#### `GET /api/v1/sessions` — List Focus Sessions

**Query Parameters:**
- `status` (optional): `active` | `paused` | `completed` | `cancelled`
- `limit` (optional): integer `1..100`, default `20`
- `offset` (optional): integer `>= 0`, default `0`

**Response `200 OK`:**
```json
{
  "items": [
    {
      "id": "b7b7c2d0-8f4d-4c4e-9f35-1c2d3e4f5a6b",
      "title": "Deep work on Tymora backend design",
      "category": "coding",
      "session_mode": "manual_online",
      "is_self_reported": true,
      "verification_status": "self_reported",
      "status": "completed",
      "started_at": "2026-12-19T09:00:00Z",
      "ended_at": "2026-12-19T09:30:00Z",
      "accumulated_active_seconds": 1800,
      "reward_seconds_granted": 3600
    }
  ],
  "total": 1,
  "limit": 20,
  "offset": 0
}
```

---

#### `GET /api/v1/sessions/{session_id}` — Get Focus Session

**Validation Rules:** `session_id` must be a valid UUID.

**Response `200 OK`:** Same schema as `POST /api/v1/sessions` response, with `current_elapsed_seconds` dynamically computed if `status == "active"`.

---

#### `POST /api/v1/sessions/{session_id}/pause` — Pause Active Session

Transitions `active` → `paused`. Accumulates elapsed integer seconds since `started_at` / `last_resumed_at` into `accumulated_active_seconds`.

**Validation Rules:** Session must exist (`404`) and currently be in `active` status (`409 INVALID_STATE_TRANSITION`).

**Response `200 OK`:** Updated session object with `status: "paused"` and `paused_at` set.

---

#### `POST /api/v1/sessions/{session_id}/resume` — Resume Paused Session

Transitions `paused` → `active`. Sets `last_resumed_at = now_utc` and clears `paused_at`.

**Validation Rules:** Session must exist (`404`) and currently be in `paused` status (`409 INVALID_STATE_TRANSITION`).

**Response `200 OK`:** Updated session object with `status: "active"`.

---

#### `POST /api/v1/sessions/{session_id}/complete` — Complete Session & Earn Credits

Transitions `active` or `paused` → `completed`. Inside a single database transaction:
1. Finalizes `accumulated_active_seconds`.
2. Evaluates minimum earning interval (`60` seconds default) and reward ratio (`1:2` default).
3. Expires any overdue credit lots.
4. Clamps earned reward against remaining headroom under `max_balance_seconds` (`10800`s = 180 min).
5. Appends an `earn` transaction to the wallet ledger and creates a `credit_lot` with `expires_at = now + 48h` (if granted seconds > 0).

**Headers:**
- `Idempotency-Key: <uuid>` (required)

**Request Body:** Optional `{}` (or `{ "notes": "Updated final notes" }`).

**Response `200 OK`:**
```json
{
  "session": {
    "id": "b7b7c2d0-8f4d-4c4e-9f35-1c2d3e4f5a6b",
    "status": "completed",
    "accumulated_active_seconds": 1800,
    "reward_seconds_granted": 3600,
    "ended_at": "2026-12-19T09:30:00Z"
  },
  "reward": {
    "raw_reward_seconds": 3600,
    "credited_seconds": 3600,
    "capped_forfeited_seconds": 0,
    "below_minimum_interval": false,
    "expires_at": "2026-12-21T09:30:00Z",
    "transaction_id": "a1111111-2222-4333-8444-555555555555"
  },
  "wallet_balance_seconds": 3600
}
```

---

#### `POST /api/v1/sessions/{session_id}/cancel` — Cancel Session

Transitions `active` or `paused` → `cancelled`. Grants **0** credits.

**Validation Rules:** Cannot cancel an already `completed` or `cancelled` session (`409 INVALID_STATE_TRANSITION`).

**Response `200 OK`:** Updated session object with `status: "cancelled"`, `reward_seconds_granted: 0`, `ended_at` set.

---

### 6.3 Entertainment Wallet & Transactions

#### `GET /api/v1/wallet` — Get Wallet Balance & Active Lots

Reconciles/ignores expired lots, computes current balance strictly from ledger/active lots, and returns active credit lots ordered earliest-expiring-first.

**Response `200 OK`:**
```json
{
  "balance_seconds": 3600,
  "max_balance_seconds": 10800,
  "remaining_capacity_seconds": 7200,
  "next_expiry_at": "2026-12-21T09:30:00Z",
  "next_expiry_seconds": 3600,
  "active_lots": [
    {
      "id": "c9999999-1111-4222-8333-444444444444",
      "remaining_seconds": 3600,
      "initial_seconds": 3600,
      "created_at": "2026-12-19T09:30:00Z",
      "expires_at": "2026-12-21T09:30:00Z"
    }
  ],
  "computed_at": "2026-12-19T09:35:00Z"
}
```

---

#### `POST /api/v1/wallet/spend` — Spend Entertainment Credits

Spends `amount_seconds` from active non-expired lots in **earliest-expiring-first** order (`expires_at ASC, created_at ASC`).

**Headers:**
- `Idempotency-Key: <uuid>` (required)

**Request Body:**
```json
{
  "amount_seconds": 1800,
  "activity_label": "YouTube",
  "notes": "Watching tech talk"
}
```

**Validation Rules:**
- `amount_seconds`: required integer `> 0`.
- `activity_label`: required string, 1–80 characters.
- `notes`: optional string, max 500 characters.
- Available non-expired balance must be `>= amount_seconds` (otherwise `409 INSUFFICIENT_CREDITS`).

**Response `200 OK`:**
```json
{
  "transaction": {
    "id": "d2222222-3333-4444-8555-666666666666",
    "transaction_type": "spend",
    "amount_seconds": -1800,
    "activity_label": "YouTube",
    "created_at": "2026-12-19T10:00:00Z"
  },
  "allocations": [
    {
      "credit_lot_id": "c9999999-1111-4222-8333-444444444444",
      "seconds_deducted": 1800
    }
  ],
  "wallet_balance_seconds": 1800
}
```

---

#### `GET /api/v1/wallet/transactions` — Transaction History

**Query Parameters:**
- `transaction_type` (optional): `earn` | `spend` | `expire`
- `from_utc` (optional): ISO-8601 UTC datetime
- `to_utc` (optional): ISO-8601 UTC datetime
- `limit` (optional): integer `1..100`, default `20`
- `offset` (optional): integer `>= 0`, default `0`

**Response `200 OK`:**
```json
{
  "items": [
    {
      "id": "d2222222-3333-4444-8555-666666666666",
      "transaction_type": "spend",
      "amount_seconds": -1800,
      "session_id": null,
      "activity_label": "YouTube",
      "description": "Watching tech talk",
      "created_at": "2026-12-19T10:00:00Z"
    },
    {
      "id": "a1111111-2222-4333-8444-555555555555",
      "transaction_type": "earn",
      "amount_seconds": 3600,
      "session_id": "b7b7c2d0-8f4d-4c4e-9f35-1c2d3e4f5a6b",
      "activity_label": null,
      "description": "Completed focus session: Deep work on Tymora backend design",
      "created_at": "2026-12-19T09:30:00Z"
    }
  ],
  "total": 2,
  "limit": 20,
  "offset": 0
}
```

---

### 6.4 Reward Policy Configuration

#### `GET /api/v1/policy` — Get Active Reward Policy

**Response `200 OK`:**
```json
{
  "id": "2c91a4a2-7b1c-4a0d-b532-99c1d2e3f4a5",
  "earn_ratio_numerator": 2,
  "earn_ratio_denominator": 1,
  "max_balance_seconds": 10800,
  "credit_expiry_seconds": 172800,
  "min_earning_interval_seconds": 60,
  "updated_at": "2026-12-19T08:00:00Z"
}
```

---

#### `PUT /api/v1/policy` — Update Reward Policy

Creates a new active policy version (or updates policy config cleanly without altering historical transactions or already-issued credit lot expiry timestamps).

**Request Body:**
```json
{
  "earn_ratio_numerator": 2,
  "earn_ratio_denominator": 1,
  "max_balance_seconds": 10800,
  "credit_expiry_seconds": 172800,
  "min_earning_interval_seconds": 60
}
```

**Validation Rules:**
- `earn_ratio_numerator`: integer `>= 1` (upper bound TBD, e.g., `<= 60`).
- `earn_ratio_denominator`: integer `>= 1` (upper bound TBD, e.g., `<= 60`).
- `max_balance_seconds`: integer `>= 60` (e.g., up to `86400`).
- `credit_expiry_seconds`: integer `>= 60`.
- `min_earning_interval_seconds`: integer `>= 1`.

**Response `200 OK`:** Updated active policy object.

---

## 7. Pending Architecture Decisions

1. **Authentication for v0.1:** Decide between no-auth localhost vs mandatory `TYMORA_API_TOKEN` bearer header.
2. **Idempotency on Session Start:** Should `POST /api/v1/sessions` also accept/require `Idempotency-Key`, or rely on single-active-session constraints?
3. **Spend Granularity & Behavior:**
   - Should `POST /api/v1/wallet/spend` reject when `amount_seconds > balance_seconds` (`409 Conflict`), or support an optional `allow_partial` mode?
   - Should v0.1 also include a live entertainment timer (start/stop spend session) or only explicit duration debits?
4. **Reward Quantization vs Continuous Seconds:** Confirm whether `min_earning_interval_seconds = 60` is a **minimum session threshold** (e.g., `< 60s` yields `0`, `90s` yields `90 * 2 = 180s`) OR a **discrete earning step** (e.g., `90s` floors to `1` full 60s block = `120s`).
5. **Policy Versioning Behavior:** Confirm whether `PUT /api/v1/policy` creates a new immutable `reward_policies` row (marking prior row inactive so historical sessions keep exact FK reference) vs mutating a singleton row and snapshotting policy numbers onto `focus_sessions`.
6. **Pagination Format:** Confirm `limit`/`offset` vs cursor-based pagination for `sessions` and `wallet/transactions`.
