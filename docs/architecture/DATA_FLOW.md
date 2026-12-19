# Tymora Core Data Flows

> **Related:** [API_SPEC.md](../api/API_SPEC.md) · [DATABASE.md](../database/DATABASE.md) · [ADR-003](../adr/ADR-003-ledger-credit-lots-and-fifo-expiry.md) · [ADR-004](../adr/ADR-004-focus-session-segments-and-recovery-review.md) · [ADR-007](../adr/ADR-007-entertainment-overdraft-and-session-lifecycle.md) · [ADR-008](../adr/ADR-008-interrupted-focus-recovery-and-audit.md)

---

## 1. Focus Session & Reward Earning Flow

```mermaid
sequenceDiagram
    participant U as Dashboard
    participant API as FastAPI (/api/v1)
    participant SVC as Session & Wallet Service
    participant DB as SQLite (WAL)

    U->>API: POST /sessions (start)
    API->>SVC: start_focus_session()
    SVC->>DB: BEGIN IMMEDIATE; verify no non-terminal session; insert focus_sessions + segment #1
    DB-->>API: 201 Created

    U->>API: POST /sessions/{id}/pause
    API->>SVC: pause_focus_session()
    SVC->>DB: BEGIN IMMEDIATE; close open segment; update total_active_seconds; status=paused
    DB-->>API: 200 OK

    U->>API: POST /sessions/{id}/resume
    API->>SVC: resume_focus_session()
    SVC->>DB: BEGIN IMMEDIATE; insert segment #2; status=active
    DB-->>API: 200 OK

    U->>API: POST /sessions/{id}/complete (Idempotency-Key)
    API->>SVC: complete_focus_session()
    SVC->>DB: BEGIN IMMEDIATE; check idempotency; verify segment <= 4h; materialize expired lots; close segment; compute exact seconds (>=60s) * 2; clamp to 10800s; insert earn tx + 48h credit_lot
    DB-->>API: 200 OK (reward summary + wallet balance)
```

### Interrupted Session Recovery Flow (`ADR-008`)
1. A session transitions to `needs_review` if:
   - The server restarts while a `focus_session_segments` row has `ended_at IS NULL` (startup sweep), OR
   - An active segment remains open beyond **4 hours** (`14,400`s).
2. Sessions in `paused` status have no open segment and remain `paused` across restarts.
3. Direct `POST /sessions/{id}/complete` on a `needs_review` session is rejected with `409 SESSION_NEEDS_REVIEW`.
4. The user resolves it via `POST /sessions/{id}/review`:
   - `adjust_and_complete`: requires explicit `approved_active_seconds` + mandatory `review_note`; writes an immutable row in `focus_session_review_audits`, calculates reward from `approved_active_seconds`, and completes the session.
   - `discard_session`: writes an immutable row in `focus_session_review_audits` and marks the session `cancelled` with `0` reward.

---

## 2. Timed Entertainment Session & Overdraft Settlement (`ADR-007`)

```mermaid
sequenceDiagram
    participant U as Dashboard
    participant API as FastAPI (/api/v1)
    participant SVC as Entertainment & Wallet Service
    participant DB as SQLite (WAL)

    U->>API: POST /entertainment-sessions (start)
    API->>SVC: start_entertainment_session()
    SVC->>DB: Verify no non-terminal entertainment session & unexpired balance > 0; insert session + segment #1
    DB-->>API: 201 Created

    U->>API: POST /entertainment-sessions/{id}/pause
    API->>SVC: pause_entertainment_session()
    SVC->>DB: BEGIN IMMEDIATE; close open segment; update total_active_seconds; status=paused
    DB-->>API: 200 OK

    U->>API: POST /entertainment-sessions/{id}/resume
    API->>SVC: resume_entertainment_session()
    SVC->>DB: BEGIN IMMEDIATE; insert segment #2; status=active
    DB-->>API: 200 OK

    U->>API: POST /entertainment-sessions/{id}/stop (Idempotency-Key)
    API->>SVC: stop_entertainment_session()
    SVC->>DB: BEGIN IMMEDIATE; check idempotency; materialize expired lots; close open segment; sum total_active_seconds; deduct min(total_active_seconds, available_balance) FIFO; record overdraft_seconds = max(0, total_active_seconds - deducted); status=completed
    DB-->>API: 200 OK (deducted + overdraft_seconds + balance >= 0)
```

- Paused entertainment intervals do not create segments and do not consume credits.
- No `cancel` operation exists in v0.1; previous consumption is never erased.
- Wallet balance is never negative (`>= 0`), and `stop` never leaves the session trapped open due to insufficient credits.

---

## 3. Focus & Entertainment Mutual Exclusion (`ADR-010`)

Both `start` and `resume` operations must check for conflicts and apply session/segment state changes within the **same** atomic `BEGIN IMMEDIATE` write transaction (`immediate_transaction`):
- `start` or `resume` on a **focus session** acquires `BEGIN IMMEDIATE`, queries `entertainment_sessions` for `status = 'active'`, and rejects with `HTTP 409 Conflict` if found before inserting/updating `focus_sessions` and `focus_session_segments`.
- `start` or `resume` on an **entertainment session** acquires `BEGIN IMMEDIATE`, queries `focus_sessions` for `status = 'active'`, and rejects with `HTTP 409 Conflict` if found before inserting/updating `entertainment_sessions` and `entertainment_session_segments`.
- `paused` sessions do not count as actively running and may coexist with a running session of the other type, but cannot resume until the active conflicting session stops/pauses/completes.
- **Concurrency Race Prevented:** Acquiring SQLite's write lock upfront via `BEGIN IMMEDIATE` prevents two simultaneous `start`/`resume` calls from both reading "no conflict" before either commits (TOCTOU race) and prevents mid-transaction `DEFERRED` lock-upgrade failures.

---

## 4. Read-Only `GET /wallet` Flow

1. `GET /api/v1/wallet` executes strictly inside a **read-only** query.
2. It sums `credit_lots.remaining_seconds` where `status = 'active'` AND `expires_at > now_utc`.
3. No `expire` rows are written and no `credit_lots` statuses are updated during any `GET` request.
