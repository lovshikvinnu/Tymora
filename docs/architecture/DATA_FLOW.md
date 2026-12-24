# Tymora Core Data Flows

> **Related:** [API_SPEC.md](../api/API_SPEC.md) · [DATABASE.md](../database/DATABASE.md) · [ADR-003](../adr/ADR-003-ledger-credit-lots-and-fifo-expiry.md) · [ADR-004](../adr/ADR-004-focus-session-segments-and-recovery-review.md) · [ADR-008](../adr/ADR-008-interrupted-focus-recovery-and-audit.md) · [ADR-010](../adr/ADR-010-focus-entertainment-mutual-exclusion.md) · [ADR-011](../adr/ADR-011-server-authoritative-entertainment-entitlements.md) · [ADR-012](../adr/ADR-012-explicit-extension-debt-accounting.md) · [ADR-013](../adr/ADR-013-windows-enforcement-agent.md) · [ADR-014](../adr/ADR-014-dashboard-controlled-session-transitions.md)–[ADR-018](../adr/ADR-018-device-hmac-and-ed25519-lease-signing.md) *(Note: ADR-005 and ADR-007 are superseded)*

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
    SVC->>DB: BEGIN IMMEDIATE; check idempotency & settlement guard; verify segment <= 4h; materialize expired lots; close segment; compute exact gross reward (>=60s)*2; check <= INT32_MAX; plan/repay FIFO debt first; clamp remainder to cap; insert earn tx + credit_lot + settlement + debt allocations
    DB-->>API: 200 OK (reward summary incl. debt_repaid_seconds & remaining_outstanding_debt_seconds)
```

*(Note: Milestone 2 Stages 1–6 implemented focus completion and wallet earning; Milestone 3 Stage 3.2 (`PR #17` @ `a036878`) integrated `POSTGRES_INT32_MAX` overflow rollback, atomic FIFO debt repayment (`plan_fifo_repayment_in_tx`), `FocusRewardSettlement`, and `DebtRepaymentAllocation` ahead of wallet earning inside `focus_service._settle_completion_reward_in_tx()` across both `/complete` and `/review` `adjust_and_complete` per [ADR-012](../adr/ADR-012-explicit-extension-debt-accounting.md).)*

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

## 2. Controlled Entertainment Lease & Explicit Extension Flow (`ADR-011`, `ADR-012`, `ADR-013` — Stage 3.2 Extensions/Debt Implemented; Stage 3.3 HTTP Lifecycle & Stage 3.4 Agent Pending)

> **Supersedes `ADR-007` stop-time overdraft:** The earlier `v0.1` stop-only overdraft flow is superseded. Milestone 3 uses sequential backend-authorized leases, FIFO credit-lot reservations, automatic cutoff, and explicit extension debt.

```mermaid
sequenceDiagram
    participant U as Dashboard
    participant AG as Windows Agent (ADR-013)
    participant API as FastAPI (/api/v1)
    participant SVC as Entertainment, Lease & Wallet Service
    participant DB as SQLite (WAL)

    U->>API: POST /entertainment-sessions (start)
    API->>SVC: start_entertainment_session()
    SVC->>DB: BEGIN IMMEDIATE; ADR-010 check; verify spendable credit > 0 & enrolled device; insert session + segment #1
    DB-->>API: 201 Created

    AG->>API: POST /agent/leases/renew (HMAC + nonce + Idempotency-Key)
    API->>SVC: renew_lease()
    SVC->>DB: BEGIN IMMEDIATE; check unresolved command; settle prior lease; reserve <= 30s FIFO (or commit settlement & return 200 cutoff_required=true)
    DB-->>AG: Signed Ed25519 lease (or 200 cutoff: INSUFFICIENT_CREDITS / EXTENSION_NOT_AVAILABLE)

    U->>API: POST /entertainment-sessions/{id}/pause (Idempotency-Key)
    API->>SVC: request_pause_command()
    SVC->>DB: BEGIN IMMEDIATE; insert durable pause command; block renewals; session stays active
    DB-->>API: 202 Accepted (command_id, session_status=active, transition_pending=true)

    AG->>API: POST /agent/commands/{cmd_id}/complete (HMAC + nonce + Idempotency-Key)
    API->>SVC: complete_command()
    SVC->>DB: BEGIN IMMEDIATE; settle bound lease; close segment; status=paused; command=completed
    DB-->>AG: 200 OK (session_status=paused)

    Note over U,AG: When spendable == 0, agent blocks configured apps unless user quotes & confirms extension (max 900s, debt cap 3600s)

    U->>API: POST /entertainment-sessions/{id}/stop (Idempotency-Key)
    API->>SVC: request_stop_command()
    SVC->>DB: BEGIN IMMEDIATE; insert durable stop command (or finalize synchronously if cleanly paused)
    DB-->>API: 202 Accepted (active) / 200 OK (already paused & clean)
```

- Paused entertainment intervals do not create segments and do not consume credits; wall-clock lot expiry continues during pauses.
- Each accepted positive normal-credit lease report writes one negative `spend` row in `wallet_transactions` linked to that lease (`entertainment_lease_id`) and allocates FIFO across its `credit_lot_reservations`.
- No `cancel` endpoint exists; previous consumption is never erased, and wallet balance never becomes negative (`>= 0`).
- Late stops, missing lease reports, agent delays, or backend outages never create debt automatically. Missing reports block new authorization until audited recovery resolves them.

---

## 3. Focus & Entertainment Mutual Exclusion (`ADR-010`)

Both `start` and `resume` operations must check for conflicts and apply session/segment state changes within the **same** atomic `BEGIN IMMEDIATE` write transaction (`immediate_transaction`):
- `start` or `resume` on a **focus session** acquires `BEGIN IMMEDIATE`, queries `entertainment_sessions` for `status = 'active'`, and rejects with `HTTP 409 Conflict` if found before inserting/updating `focus_sessions` and `focus_session_segments`.
- `start` or `resume` on an **entertainment session** acquires `BEGIN IMMEDIATE`, queries `focus_sessions` for `status = 'active'`, and rejects with `HTTP 409 Conflict` if found before inserting/updating `entertainment_sessions` and `entertainment_session_segments`.
- `paused` sessions do not count as actively running and may coexist with a running session of the other type, but cannot resume until the active conflicting session stops/pauses/completes.
- **Concurrency Race Prevented:** Acquiring SQLite's write lock upfront via `BEGIN IMMEDIATE` prevents two simultaneous `start`/`resume` calls from both reading "no conflict" before either commits (TOCTOU race) and prevents mid-transaction `DEFERRED` lock-upgrade failures.

---

## 4. Read-Only `GET /wallet` & `GET /debt` Flows

1. `GET /api/v1/wallet`, `GET /api/v1/wallet/transactions`, `GET /api/v1/debt`, and `GET /api/v1/debt/transactions` execute strictly inside **read-only** queries.
2. `GET /api/v1/wallet` (`Stage 3.1`) returns spendable unreserved unexpired balance (`available_balance_seconds = SUM(remaining_seconds - active_reserved_seconds)` where `expires_at > now_utc`) alongside `reserved_balance_seconds`; `GET /api/v1/debt` (`Stage 3.2`) returns `outstanding_debt_seconds`, `active_extension_exposure_seconds`, `total_debt_and_exposure_seconds`, `remaining_debt_capacity_seconds`, and oldest-first `open_debt_lots`; `GET /api/v1/debt/transactions` returns signed (`+` grant / `-` repay) paginated history.
3. No `expire` rows are written, no debt lots/repayments are created, no leases are reconciled, no `credit_lots` statuses are updated, and no `idempotency_records` are pruned during any `GET` request.

---

## 5. Application Startup Lifespan & Idempotency Flows *(Implemented in Milestone 2 Stages 2 & 5; Extended in Stage 3.2 T2)*

1. **FastAPI Lifespan (`app/main.py`):**
   - `create_app()` attaches no engine at module import time; `_lifespan()` builds one SQLAlchemy `Engine` via `build_engine()` during startup, calls `initialize_default_policy(engine)` inside `BEGIN IMMEDIATE`, calls `initialize_default_entertainment_policy(engine)` (`Stage 3.2`, defaults `900s` / `3600s` / `30s`) inside `BEGIN IMMEDIATE`, runs `recover_interrupted_focus_sessions(engine)` (`Stage 5`), creates `sessionmaker`, and stores `db_engine`, `db_session_factory`, and `default_policy_id` on `application.state`.
   - Application startup does **not** run Alembic migrations or `Base.metadata.create_all()`; an unmigrated DB or invalid policy state (`total > 0` with zero active rows, or `> 1` active rows) fails startup cleanly and disposes the engine. On shutdown, `engine.dispose()` releases resources and clears `application.state`.
2. **Idempotency Cache Flow (`idempotency_service.py`):**
   - Keys must be UUIDv4 strings (`<= 64` chars, no whitespace padding). Fingerprints hash canonical JSON (`operation`, optional `target_resource_id`, normalized `payload`) via SHA-256.
   - Inside a **caller-owned** `BEGIN IMMEDIATE` transaction (`immediate_transaction`), write endpoints prune expired cache rows (`expires_at <= now_utc`), look up `(operation, idempotency_key)` to replay or raise `409 IDEMPOTENCY_KEY_CONFLICT`, execute the domain write, and store the response (`expires_at = now_utc + 7 days`). Rolling back the caller transaction reverts both business writes and the cached idempotency record atomically. Read-only `GET` paths never prune idempotency rows.
