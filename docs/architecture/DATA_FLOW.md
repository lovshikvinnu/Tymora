# Tymora Core Data Flows

> **Related:** [API_SPEC.md](../api/API_SPEC.md) · [DATABASE.md](../database/DATABASE.md) · [ADR-003](../decisions/ADR/ADR-003-ledger-credit-lots-and-fifo-expiry.md) · [ADR-004](../decisions/ADR/ADR-004-focus-session-segments-and-recovery-review.md) · [ADR-005](../decisions/ADR/ADR-005-timed-entertainment-sessions.md)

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
    SVC->>DB: BEGIN IMMEDIATE; check idempotency; materialize expired lots; close segment; compute exact seconds (>=60s) * 2; clamp to 10800s; insert earn tx + 48h credit_lot
    DB-->>API: 200 OK (reward summary + wallet balance)
```

### Interrupted Session Recovery Flow
1. If an `active` session is interrupted (e.g., server restart with an open segment or exceeding safe segment duration), it transitions to `needs_review`.
2. Direct `POST /sessions/{id}/complete` is rejected with `409 SESSION_NEEDS_REVIEW`.
3. The user resolves it explicitly via `POST /sessions/{id}/review` (`adjust_and_complete` or `discard_session`), ensuring interrupted sessions never silently earn unverified credits.

---

## 2. Timed Entertainment Spending & FIFO Lot Allocation

```mermaid
sequenceDiagram
    participant U as Dashboard
    participant API as FastAPI (/api/v1)
    participant SVC as Entertainment & Wallet Service
    participant DB as SQLite (WAL)

    U->>API: POST /entertainment-sessions (start)
    API->>SVC: start_entertainment_session()
    SVC->>DB: Read active non-expired balance > 0; insert entertainment_sessions (active)
    DB-->>API: 201 Created

    U->>API: POST /entertainment-sessions/{id}/stop (Idempotency-Key)
    API->>SVC: stop_entertainment_session()
    SVC->>DB: BEGIN IMMEDIATE; check idempotency; materialize expired lots; compute duration_seconds; deduct active lots ORDER BY expires_at ASC, created_at ASC; insert spend tx + wallet_allocations
    DB-->>API: 200 OK (or 409 INSUFFICIENT_CREDITS)
```

---

## 3. Read-Only `GET /wallet` Flow

1. `GET /api/v1/wallet` executes strictly inside a **read-only** query.
2. It sums `credit_lots.remaining_seconds` where `status = 'active'` AND `expires_at > now_utc`.
3. No `expire` rows are written and no `credit_lots` statuses are updated during any `GET` request.
