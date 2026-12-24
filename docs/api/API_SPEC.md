# Tymora API Specification (v0.1 Approved)

> **Status:** Approved v0.1 Contract + Milestone 3 Architecture Contract (**Stage 3.1 Wallet FIFO/Reservations & Stage 3.2 Extension/Debt APIs Implemented; Stage 3.3+ Entertainment Lifecycle, Device & Agent Endpoints Deferred**)  
> **Base URL:** `http://127.0.0.1:8000/api/v1`  
> **Content Type:** `application/json; charset=utf-8`  
> **Note:** Implemented endpoints are `/api/v1/health`, `/api/v1/sessions*` (including `Q5` debt repayment fields on reward responses), `/api/v1/wallet`, `/api/v1/wallet/transactions`, `/api/v1/policy`, `POST /api/v1/extension-requests`, `POST /api/v1/extension-requests/{request_id}/confirm`, `GET /api/v1/debt`, and `GET /api/v1/debt/transactions` (`PRs #12` & `#14`–`#18` merged). Stage 3.3+ entertainment lifecycle, device management, and agent endpoints below remain accepted future contracts and are not implemented yet. `EntertainmentPolicy` remains internal with no public policy APIs (`Q1`).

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
  - `POST /api/v1/sessions/{session_id}/complete`, `POST /api/v1/sessions/{session_id}/review`, `POST /api/v1/entertainment-sessions/{session_id}/pause`, `POST /api/v1/entertainment-sessions/{session_id}/stop`, `POST /api/v1/entertainment-sessions/{session_id}/recovery/waive`, extension request/confirmation, lease renewal/report, command completion, and device revocation require `Idempotency-Key: <uuid>` (max 64 chars). Initial enrollment (`POST /api/v1/agent/enrollments`) does **not** require `Idempotency-Key` and is never cached in `idempotency_records` (**D7**).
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

## 5. Endpoint Catalogue (Implemented Through Stage 3.2 + Stage 3.3+ Future Routes)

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
| Entertainment | `POST` | `/api/v1/entertainment-sessions/{session_id}/pause` | Create durable pause command (`202`; session stays `active` until agent completion) | **Required** |
| Entertainment | `POST` | `/api/v1/entertainment-sessions/{session_id}/resume` | Resume paused session (optional `device_id`; mandatory for legacy `NULL` device, **D1**) | No |
| Entertainment | `POST` | `/api/v1/entertainment-sessions/{session_id}/stop` | Create durable stop command (`202`) or synchronously finalize clean paused stop (`200`) | **Required** |
| Entertainment *(Future)* | `POST` | `/api/v1/entertainment-sessions/{session_id}/recovery/waive` | Owner-only audited waiver (`target_action` required if command-less, **D3**) | **Required** |
| Extensions *(Stage 3.2)* | `POST` | `/api/v1/extension-requests` | Create a non-binding extension quote | **Required** |
| Extensions *(Stage 3.2)* | `POST` | `/api/v1/extension-requests/{request_id}/confirm` | Explicitly confirm exact extension and create authorization | **Required** |
| Debt *(Stage 3.2)* | `GET` | `/api/v1/debt` | Read current outstanding debt and debt lots | No |
| Debt *(Stage 3.2)* | `GET` | `/api/v1/debt/transactions` | Read debt grants and repayment allocations | No |
| Agent *(Future)* | `POST` | `/api/v1/agent/enrollments` | Redeem one-time token under `BEGIN IMMEDIATE`; return secret once (`201`, **D7**) | No |
| Agent *(Future)* | `POST` | `/api/v1/agent/leases/renew` | Submit prior lease usage and receive next bounded lease or `200` cutoff (**D2**) | **Required** |
| Agent *(Future)* | `POST` | `/api/v1/agent/leases/{lease_id}/report` | Submit standalone natural-expiry/ordinary lease usage report | **Required** |
| Device Management *(Future)* | `GET` | `/api/v1/devices` | Read-only enrolled device list (`created_at DESC, id DESC`, non-secret fields) | No |
| Device Management *(Future)* | `POST` | `/api/v1/devices/{device_id}/revoke` | Owner revokes an enrolled enforcement device (`decommission` \| `compromise`) | **Required** |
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
- Otherwise, closes any open segment, computes reward via `reward_service.calculate_reward()` under the session's current `policy_id`, validates `raw_reward_seconds <= 2,147,483,647` (`422 VALIDATION_ERROR` atomic rollback on overflow), repays outstanding debt FIFO via `debt_service.plan_fifo_repayment_in_tx()`, grants only the post-debt remainder atomically via `wallet_service.earn_credits_in_tx()`, writes `FocusRewardSettlement` + append-only `DebtRepaymentAllocation` rows, sets `status: "completed"` and `reward_seconds_granted: wallet_granted_seconds`, exposes `debt_repaid_seconds` and `remaining_outstanding_debt_seconds` in `reward` (`Q5`), and caches the `200 OK` response for 7 days in the same `BEGIN IMMEDIATE` transaction.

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
- Writes an immutable row in `focus_session_review_audits`; `adjust_and_complete` runs the same shared atomic reward settlement (overflow check → FIFO debt repayment → wallet remainder earning → `FocusRewardSettlement` / `DebtRepaymentAllocation` → `Q5` reward response fields), while `discard_session` moves the session to `cancelled` with `total_active_seconds: 0` and `reward_seconds_granted: 0` without touching debt.

---

### 6.2 Controlled Entertainment, Extensions & Debt (`Stage 3.2 Extensions & Debt Implemented; Stage 3.3 Entertainment Lifecycle & Agent APIs Future Work`)

#### Start, pause, resume, and stop *(Future Stage 3.3 — Not Implemented)*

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

#### Extension request and confirmation *(Implemented in Stage 3.2 — `PR #18`, requires `X-Tymora-Request` & `Idempotency-Key`)*

- **`POST /api/v1/extension-requests` (`201 Created` on create, `200 OK` on identical replay via cached response / `replayed: true`):** Creates a non-binding quote only (`300s` TTL, snapshotting active `EntertainmentPolicy` & `RewardPolicy`). It does not create debt, exposure, or extend a lease. Payload (`extra="forbid"`): `entertainment_session_id` (UUIDv4), `requested_seconds` (`StrictInt`, `1 .. 2,147,483,647`).
  - Rejected unless ordinary spendable wallet credit is zero (`available_balance_seconds == 0`, `reserved_balance_seconds == 0`) and no unsettled lease (`active` / `unsettled_missing`) exists (`409 EXTENSION_NOT_AVAILABLE`). Allowed for both `active` and `paused` entertainment sessions (`Q3`).
  - Enforces `requested_seconds <= max_extension_seconds` (`900`) and `outstanding_debt + active_exposure + requested_seconds <= max_outstanding_debt_seconds` (`3600`, `409 DEBT_LIMIT_EXCEEDED`).
  - Returns `request_id`, `entertainment_session_id`, `policy_id`, `reward_policy_id`, `requested_seconds`, `quoted_outstanding_debt_seconds` (`outstanding_debt + requested_seconds`), `quoted_productive_repayment_seconds` (estimated under the snapshotted `RewardPolicy`), `max_extension_seconds`, `max_outstanding_debt_seconds`, `created_at`, `expires_at`, and `replayed` (omits `idempotency_key`).
- **`POST /api/v1/extension-requests/{request_id}/confirm` (`201 Created` on confirmation, `200 OK` on replay):** Accepts **only an empty JSON object `{}`** (`extra="forbid"`), confirming the exact immutable quoted duration. Never resumes a paused session or issues a lease (`Q3`).
  - Re-verifies quote non-expiry (`409 QUOTE_EXPIRED`), zero wallet/reservation/unsettled lease (`409 EXTENSION_NOT_AVAILABLE`), unchanged active `EntertainmentPolicy` & `RewardPolicy` (`409 POLICY_CHANGED`), single active authorization per session (`409 EXTENSION_ALREADY_ACTIVE`), and `outstanding_debt + active_exposure + approved_seconds <= max_outstanding_debt_seconds` (`409 DEBT_LIMIT_EXCEEDED`).
  - Returns `authorization_id`, `request_id`, `entertainment_session_id`, `policy_id`, `approved_seconds`, `consumed_seconds`, `released_seconds`, `remaining_exposure_seconds`, `status` (`active` | `consumed` | `released` | `revoked`), `confirmed_at`, `released_at`, `resolved_at`, `revocation_reason`, and `replayed` (omits `idempotency_key`).
- Unused authorization is released/revoked via service primitives (`debt_service.release_extension_authorization`, `revoke_extension_authorization` requiring non-empty `revocation_reason`) without creating debt. Only actual positive accepted active seconds from trusted internal extension leases create `DebtLot` records; missing reports (`unsettled_missing`), agent/network failures, or overruns never create debt.

#### Debt read APIs *(Implemented in Stage 3.2 — `PR #18`, Strictly Read-Only)*

- **`GET /api/v1/debt`:** Returns read-only `outstanding_debt_seconds`, `active_extension_exposure_seconds`, `total_debt_and_exposure_seconds`, `max_outstanding_debt_seconds`, `remaining_debt_capacity_seconds`, FIFO-ordered (`created_at ASC, id ASC`) `open_debt_lots` (`debt_lot_id`, `extension_authorization_id`, `lease_report_id`, `amount_seconds`, `repaid_seconds`, `remaining_seconds`, `created_at`), and UTC `as_of`. Fails closed (`500 INTERNAL_ERROR`) if active `EntertainmentPolicy` is missing or debt ledger corruption exists.
- **`GET /api/v1/debt/transactions`:** Returns strictly read-only paginated union history ordered newest-first (`created_at DESC, id DESC`), supporting `transaction_type` (`grant` | `repay`), `limit` (`1..100`, default `20`), and `offset` (`>= 0`, default `0`). Returns `{ items, total, limit, offset }`, where each item exposes `id`, `transaction_type`, signed `amount_seconds` (**positive `+` seconds** for `"grant"`, **negative `-` seconds** for `"repay"`, per `Q4`), `debt_lot_id`, nullable source foreign keys (`extension_authorization_id`, `lease_report_id`, `repayment_allocation_id`, `settlement_id`, `focus_session_id`), and `created_at`. Never exposes `idempotency_key`.
- Both routes perform zero DB writes, expiry materialization, lease reconciliation, or idempotency pruning (verified by full 20-table snapshots).

#### Agent device APIs and authentication *(Future Stages 3.3–3.4 — Not Implemented)*

- `POST /api/v1/agent/enrollments` redeems a one-time enrollment token under `BEGIN IMMEDIATE` (**D7**; no mandatory `Idempotency-Key`, no device HMAC auth, never cached in `idempotency_records`) and returns the plaintext 256-bit HMAC secret only in the initial HTTP `201` response. The backend stores it encrypted with AES-256-GCM (OS-protected master key; decrypted internally in memory solely for HMAC verification per [ADR-018](../adr/ADR-018-device-hmac-and-ed25519-lease-signing.md)); the Windows agent stores it with DPAPI. Lost enrollment responses recover via trusted local read-only owner CLI `token_id` inspection (`redeemed_device_id`), revocation, and fresh re-enrollment with `replaces_device_id` (**D4**).
- `GET /api/v1/devices` is read-only (`created_at DESC, id DESC`), returns non-secret fields only (`device_id`, `display_name`, `status`, `created_at`, `replaced_device_id`, `last_seen_at`, `revoked_at`, `revoke_reason`, `target_version`, `target_hash`), and excludes secrets, ciphertext, `credential_key_id`, and token values/verifiers.
- `POST /api/v1/agent/leases/renew` submits the previous lease's usage report; if settlement commits but the next lease cannot be issued, it returns HTTP `200` with `next_lease: null`, `cutoff_required: true`, and `denial_reason` (`"INSUFFICIENT_CREDITS"` or `"EXTENSION_NOT_AVAILABLE"`, **D2**).
- `POST /api/v1/agent/leases/{lease_id}/report` finalizes a standalone natural-expiry/ordinary lease report (command-bound final leases settle via `POST /api/v1/agent/commands/{command_id}/complete`).
- `POST /api/v1/devices/{device_id}/revoke` is an owner-authorized dashboard operation protected by browser CSRF checks; it revokes the device (`decommission` or `compromise`), never reactivates it, and prevents future lease issuance.
- Authenticated agent routes require HMAC-SHA256 device authentication, lease/sequence validation, ±60s timestamp/10-minute nonce replay protection, and idempotency where specified. `X-Tymora-Request` is not agent authentication. The browser dashboard never receives the device credential. An agent credential cannot revoke another device.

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


## Stage 3.3 Future Contract Addendum (Contract Frozen; Not Implemented)

The Stage 3.3 future routes and their authentication, idempotency, **D1–D7**, `GET /api/v1/devices`, cutoff, waiver, and atomic completion semantics are defined in [STAGE_3_3_API_ADDENDUM.md](STAGE_3_3_API_ADDENDUM.md). That addendum reconciles and supersedes the provisional Stage 3.3 route candidates in §5 and the provisional entertainment lifecycle notes in §6.2. It does not change any implemented Stage 3.1/3.2 endpoint. Stage 3.3 implementation (PR B–H) remains unimplemented and requires explicit owner authorization per stage.
