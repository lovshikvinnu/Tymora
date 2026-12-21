# Tymora API Specification (v0.1 Approved)

> **Status:** Approved v0.1 Contract + Milestone 3 Architecture Contract (Milestone 3 endpoints are specified but not implemented)  
> **Base URL:** `http://127.0.0.1:8000/api/v1`  
> **Content Type:** `application/json; charset=utf-8`  
> **Note:** Implemented endpoints remain `/api/v1/health`, `/api/v1/sessions*`, `/api/v1/wallet` (extended with Stage 3.1 `reserved_balance_seconds`, `reserved_seconds`, and `spendable_seconds` via merged PR `#12`), `/api/v1/wallet/transactions`, and `/api/v1/policy`. Milestone 3 extension, debt, entertainment lifecycle, device, and agent endpoints below remain accepted future contracts and are not implemented yet.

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
  - `POST /api/v1/sessions/{session_id}/complete`, `POST /api/v1/sessions/{session_id}/review`, `POST /api/v1/entertainment-sessions/{session_id}/stop`, extension request/confirmation, agent enrollment, lease renewal/report, and device revocation require `Idempotency-Key: <uuid>` (max 64 chars).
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
| `409 Conflict` | Invalid state transition, concurrent open session, active cross-session mutual exclusion conflict, insufficient balance, extension/debt policy limit, invalid or unreconciled lease/device, idempotency mismatch | `INVALID_STATE_TRANSITION`, `ACTIVE_SESSION_EXISTS`, `ACTIVE_ENTERTAINMENT_SESSION_EXISTS`, `CONFLICTING_ACTIVE_SESSION`, `SESSION_NEEDS_REVIEW`, `INSUFFICIENT_CREDITS`, `DEBT_LIMIT_EXCEEDED`, `EXTENSION_NOT_AVAILABLE`, `LEASE_UNRECONCILED`, `DEVICE_REVOKED`, `IDEMPOTENCY_KEY_CONFLICT` |
| `422 Unprocessable Entity` | Schema/field validation failure | `VALIDATION_ERROR` |
| `500 Internal Server Error` | Unexpected server or transaction failure | `INTERNAL_ERROR` |

---

## 5. Endpoint Catalogue (v0.1 Implemented + Milestone 3 Accepted Future Routes)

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
| Entertainment | `POST` | `/api/v1/entertainment-sessions/{session_id}/stop` | Stop session and reconcile the final lease; no implicit debt | **Required** |
| Extensions | `POST` | `/api/v1/extension-requests` | Create a non-binding extension quote | **Required** |
| Extensions | `POST` | `/api/v1/extension-requests/{request_id}/confirm` | Explicitly confirm exact extension and create authorization | **Required** |
| Debt | `GET` | `/api/v1/debt` | Read current outstanding debt and debt lots | No |
| Debt | `GET` | `/api/v1/debt/transactions` | Read debt grants and repayment allocations | No |
| Agent | `POST` | `/api/v1/agent/enrollments` | Redeem one-time enrollment and provision device credential | **Required** |
| Agent | `POST` | `/api/v1/agent/leases/renew` | Submit prior lease usage and receive next bounded lease | **Required** |
| Agent | `POST` | `/api/v1/agent/leases/{lease_id}/report` | Submit final/early lease usage report | **Required** |
| Device Management | `POST` | `/api/v1/devices/{device_id}/revoke` | Owner revokes an enrolled enforcement device | **Required** |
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

### 6.2 Timed Entertainment Sessions (Milestone 3 — Accepted Architecture; Not Implemented)

#### Start, pause, resume, and stop

- `POST /api/v1/entertainment-sessions` requires positive unexpired spendable wallet credit, no active focus session, and an enrolled/available Windows enforcement agent for the selected device.
- Only one non-terminal entertainment session (`active` or `paused`) may exist. ADR-010 checks remain atomic inside `BEGIN IMMEDIATE`.
- The session is enforced only against the user's configured Windows desktop-app targets. Website/browser blocking is out of Milestone 3 scope.
- Active time is counted once when one or more configured target processes are running. Multiple configured apps do not multiply the debit. The agent records process identity/running state only.
- Pausing closes and reconciles the current lease. Paused periods consume no credit. Resuming requires a new lease and rechecks credit-lot expiry.
- `stop` closes/reconciles the final lease, releases unused reservations, and completes the session. It does not create an aggregate duplicate spend transaction and never creates debt merely because the user stopped late or the agent was delayed.

#### Agent lease and normal-credit settlement

- The backend issues sequential, bounded leases of at most `30` seconds. There may be only one unsettled lease per device/session.
- A normal-credit lease reserves a specific amount from eligible FIFO `credit_lots` using `credit_lot_reservations`. The lease expiry must be no later than the next applicable lot-expiry boundary.
- A lease never extends a credit lot's original `expires_at`. Credit expiry continues on wall-clock time, including while an entertainment session is paused.
- The agent uses a monotonic clock to enforce its received lease, then reports the exact lease ID, sequence, and active seconds used. The backend validates the report against the lease's allowed seconds and time window, creates one negative spend WalletTransaction linked to that lease for positive normal-credit usage, allocates it FIFO across the reserved lots, updates lot balances, and releases unused reservation atomically. A zero-use report creates no zero-value transaction. A session can therefore have multiple spend transactions, but a lease can settle only once.
- Lease reports must be reconciled before reserved amounts are materialized as expired. A valid report can settle only its own lease window; it cannot make a credit spendable after the original lot expiry.
- If a report is missing or cannot be reconciled, the session/device enters an unresolved recovery state. The backend issues no new entertainment lease/session until an audited recovery action resolves it. Missing/uncertain usage is never treated as debt.
- When normal credit reaches zero, no further normal lease is issued and configured apps are blocked unless a separately confirmed extension authorization is active (ADR-012).

#### Extension request and confirmation

- `POST /api/v1/extension-requests` creates a non-binding quote only. It does not create debt, reserve extension time, or extend an agent lease.
- The quote is available only when ordinary spendable wallet credit is zero. It shows requested seconds, resulting outstanding debt, productive focus time required to repay, current policy limits, and quote expiry.
- `POST /api/v1/extension-requests/{request_id}/confirm` is a separate explicit user action. It confirms the exact quoted duration; the backend rejects an expired quote, a changed policy/limit, or a request that would exceed the maximum.
- Maximum extension is `900` seconds per authorization; maximum outstanding debt is `3,600` seconds. These are versioned policy values. A request over a limit is rejected, never silently shortened. At most one extension authorization with unconsumed approved seconds may exist for the single open entertainment session; once fully consumed, another authorization may be confirmed if limits permit. Confirmation checks outstanding debt plus unused authorized extension exposure plus the new authorization against the `3,600`-second cap; exposure reserves headroom but is not debt.
- Unused authorization is released when the session ends or authorization is revoked. Only actual active seconds reported against valid extension leases create debt lots. A late stop, missing report, agent/network failure, or enforcement overrun never creates debt.

#### Debt read APIs

- `GET /api/v1/debt` returns a read-only outstanding total and debt lots ordered oldest-first.
- `GET /api/v1/debt/transactions` returns a read-only, paginated history of extension debt grants and focus-reward repayment allocations.
- Both routes are strictly read-only: no expiry materialization, debt mutation, lease reconciliation, or idempotency pruning.

#### Agent device APIs and authentication

- `POST /api/v1/agent/enrollments` redeems a one-time enrollment token and provisions a unique per-device credential. The server stores a verifier/hash; the Windows agent stores the credential using Windows-protected local storage.
- `POST /api/v1/agent/leases/renew` submits the previous lease's usage report and, only after successful settlement, returns the next bounded lease.
- `POST /api/v1/agent/leases/{lease_id}/report` finalizes an early-ended lease or reports usage before pause/stop.
- `POST /api/v1/devices/{device_id}/revoke` is an owner-authorized dashboard operation protected by browser CSRF checks; it revokes the device credential and prevents future lease issuance.
- Agent mutations require device authentication, lease/sequence validation, replay protection, and idempotency. `X-Tymora-Request` is not agent authentication. The browser dashboard never receives the device credential. An agent credential cannot revoke another device.

#### Failure behavior

- If the backend is unavailable, the agent honors only the remaining part of the last valid lease. When the lease expires, it blocks configured apps; no offline extension is possible.
- On agent startup/restart, the agent reconciles device, session, and outstanding lease state before allowing configured entertainment apps.
- At exhaustion the agent requests graceful close, then uses the configured blocked state to prevent relaunch/continued interaction. Force termination is opt-in per app and disabled by default.
- User-space enforcement is best-effort and not tamper-proof. The product must disclose that a sufficiently privileged user may stop or bypass the agent.

### 6.3 Wallet (Read-Only) & Policy

- **`GET /api/v1/wallet`** *(Implemented in Stage 3; extended for reservations in Stage 3.1)*: Strictly read-only; never materializes expirations, mutates lots, reconciles leases, or prunes `idempotency_records`. Reads active `RewardPolicy` (returns `500 INTERNAL_ERROR` and logs if missing/corrupted), sums active unexpired lots satisfying `status = 'active' AND expires_at > now_utc AND remaining_seconds > 0` net of active reservations (`spendable_seconds = remaining_seconds - reserved_seconds`), and returns `available_balance_seconds` (spendable unreserved unexpired credit), `reserved_balance_seconds` (sum of all `'active'` `credit_lot_reservations`, including reservations on overdue lots), `max_balance_seconds`, `active_lots` (sorted `expires_at ASC, created_at ASC, id ASC`, with per-lot `reserved_seconds` and `spendable_seconds`), and UTC `as_of`. `active_lots` items intentionally omit `status` because all returned lots are active, unexpired, and positive-balance, and omit `overdue_unmaterialized_seconds` from the HTTP payload (kept in internal reconciliation diagnostics).

**Response `200 OK` (`GET /api/v1/wallet`):**
```json
{
  "available_balance_seconds": 620,
  "reserved_balance_seconds": 30,
  "max_balance_seconds": 10800,
  "active_lots": [
    {
      "id": "c9999999-1111-4222-8333-444444444444",
      "earn_transaction_id": "a1111111-2222-4333-8444-555555555555",
      "initial_seconds": 250,
      "remaining_seconds": 250,
      "reserved_seconds": 30,
      "spendable_seconds": 220,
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

### 6.4 Policy (`Implemented in Stage 4`)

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

See [ADR Index](../adr/README.md) (`ADR-003`, `ADR-004`, `ADR-006`, `ADR-008`, `ADR-010`, `ADR-011`, `ADR-012`, `ADR-013`).
