# Tymora Database Design Specification (v0.1 Proposed)

> **Status:** Proposed Schema — Awaiting Architecture Review  
> **Engine:** SQLite initially (`sqlite:///./data/tymora.db`), designed for clean future migration to PostgreSQL via SQLAlchemy 2.x + Alembic.

---

## 1. Design Goals & Conventions

1. **UUID Primary Keys:** Every table uses a UUIDv4 primary key (`UUID` / `CHAR(36)` in SQLite).
2. **UTC Timestamps:** All datetime columns store UTC timestamps (`created_at`, `updated_at`, `started_at`, `expires_at`, etc.).
3. **Integer Seconds:** All time quantities (`accumulated_active_seconds`, `amount_seconds`, `remaining_seconds`, `max_balance_seconds`, etc.) are stored as `INTEGER` seconds.
4. **Ledger-Derived Balance:** The wallet balance is never an arbitrary mutable column on a `wallet` table; it is derived from the immutable `wallet_transactions` ledger and reconciled `credit_lots`.
5. **Earliest-Expiring-First Spending:** Tracking individual `credit_lots` linked to `earn` transactions and `wallet_allocations` linked to `spend`/`expire` transactions makes partial lot consumption and expiry 100% auditable.
6. **Foreign Key Enforcement:** SQLite disables foreign keys by default per connection; the database module must execute `PRAGMA foreign_keys = ON;` on every SQLite connection.

---

## 2. Entity-Relationship Overview

```mermaid
erDiagram
    REWARD_POLICIES ||--o{ FOCUS_SESSIONS : "governs"
    FOCUS_SESSIONS ||--o| WALLET_TRANSACTIONS : "earns"
    WALLET_TRANSACTIONS ||--o| CREDIT_LOTS : "creates (for earn)"
    WALLET_TRANSACTIONS ||--o{ WALLET_ALLOCATIONS : "debits (for spend/expire)"
    CREDIT_LOTS ||--o{ WALLET_ALLOCATIONS : "consumed by"

    REWARD_POLICIES {
        uuid id PK
        int earn_ratio_numerator
        int earn_ratio_denominator
        int max_balance_seconds
        int credit_expiry_seconds
        int min_earning_interval_seconds
        bool is_active
        datetime created_at
    }

    FOCUS_SESSIONS {
        uuid id PK
        uuid policy_id FK
        string title
        string category
        string session_mode
        bool is_self_reported
        string verification_status
        string status
        datetime started_at
        datetime last_resumed_at
        datetime paused_at
        datetime ended_at
        int accumulated_active_seconds
        int reward_seconds_granted
        datetime created_at
        datetime updated_at
    }

    WALLET_TRANSACTIONS {
        uuid id PK
        uuid session_id FK
        uuid policy_id FK
        string transaction_type
        int amount_seconds
        string activity_label
        string description
        string idempotency_key
        datetime created_at
    }

    CREDIT_LOTS {
        uuid id PK
        uuid earn_transaction_id FK
        int initial_seconds
        int remaining_seconds
        datetime expires_at
        string status
        datetime created_at
        datetime updated_at
    }

    WALLET_ALLOCATIONS {
        uuid id PK
        uuid transaction_id FK
        uuid credit_lot_id FK
        int seconds_deducted
        datetime created_at
    }

    IDEMPOTENCY_RECORDS {
        uuid id PK
        string operation
        string idempotency_key
        string request_hash
        int response_status
        text response_body
        datetime created_at
        datetime expires_at
    }
```

---

## 3. Proposed Tables

### 3.1 `reward_policies`

Stores versioned reward policies. Updating a policy inserts a new active row and marks the previous row inactive so historical sessions retain exact policy provenance.

| Column | SQLAlchemy Type | SQLite Type | Constraints | Notes |
| --- | --- | --- | --- | --- |
| `id` | `Uuid` | `CHAR(36)` | `PRIMARY KEY` | UUIDv4 |
| `earn_ratio_numerator` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (earn_ratio_numerator >= 1)` | Default `2` |
| `earn_ratio_denominator` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (earn_ratio_denominator >= 1)` | Default `1` (`2/1` = 2x) |
| `max_balance_seconds` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (max_balance_seconds >= 60)` | Default `10800` (180 min) |
| `credit_expiry_seconds` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (credit_expiry_seconds >= 60)` | Default `172800` (48 hours) |
| `min_earning_interval_seconds` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (min_earning_interval_seconds >= 1)` | Default `60` |
| `is_active` | `Boolean` | `BOOLEAN` | `NOT NULL` | Only one row active at a time |
| `created_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |

**Constraints & Indexes:**
- Partial unique index (SQLite `>= 3.8.0` & PostgreSQL): `UNIQUE INDEX uq_reward_policies_single_active ON reward_policies (is_active) WHERE is_active = 1`.

---

### 3.2 `focus_sessions`

Tracks manual focus sessions and their lifecycle.

| Column | SQLAlchemy Type | SQLite Type | Constraints | Notes |
| --- | --- | --- | --- | --- |
| `id` | `Uuid` | `CHAR(36)` | `PRIMARY KEY` | UUIDv4 |
| `policy_id` | `Uuid` | `CHAR(36)` | `NOT NULL`, `FOREIGN KEY -> reward_policies(id)` | Policy active when session started/completed |
| `title` | `String(120)` | `VARCHAR(120)` | `NOT NULL` | User-supplied label |
| `category` | `String(50)` | `VARCHAR(50)` | `NOT NULL` | e.g., `coding`, `reading`, `exercise` |
| `notes` | `Text` | `TEXT` | `NULL` | Optional notes |
| `session_mode` | `String(24)` | `VARCHAR(24)` | `NOT NULL` | `manual_online` \| `manual_offline` |
| `is_self_reported` | `Boolean` | `BOOLEAN` | `NOT NULL`, default `True` | Always `True` for manual sessions |
| `verification_status` | `String(24)` | `VARCHAR(24)` | `NOT NULL` | `self_reported` for v0.1 |
| `status` | `String(20)` | `VARCHAR(20)` | `NOT NULL` | `active` \| `paused` \| `completed` \| `cancelled` |
| `started_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |
| `last_resumed_at` | `DateTime(timezone=True)` | `DATETIME` | `NULL` | UTC; set on start and resume; cleared on pause/end |
| `paused_at` | `DateTime(timezone=True)` | `DATETIME` | `NULL` | UTC; set when paused |
| `ended_at` | `DateTime(timezone=True)` | `DATETIME` | `NULL` | UTC; set on complete/cancel |
| `accumulated_active_seconds` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (accumulated_active_seconds >= 0)` | Integer active seconds banked prior to current running segment |
| `reward_seconds_granted` | `Integer` | `INTEGER` | `NULL`, `CHECK (reward_seconds_granted >= 0)` | Set on completion/cancellation |
| `created_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |
| `updated_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |

**Indexes:**
- `ix_focus_sessions_status` on `(status)`
- `ix_focus_sessions_started_at` on `(started_at DESC)`
- Optional partial unique index (if single active/paused session is enforced): `UNIQUE INDEX uq_focus_sessions_single_open ON focus_sessions ((1)) WHERE status IN ('active', 'paused')`.

---

### 3.3 `wallet_transactions`

Immutable append-only ledger of all balance-affecting events. Rows are never updated or deleted.

| Column | SQLAlchemy Type | SQLite Type | Constraints | Notes |
| --- | --- | --- | --- | --- |
| `id` | `Uuid` | `CHAR(36)` | `PRIMARY KEY` | UUIDv4 |
| `session_id` | `Uuid` | `CHAR(36)` | `NULL`, `FOREIGN KEY -> focus_sessions(id)` | Present for `earn` from focus session |
| `policy_id` | `Uuid` | `CHAR(36)` | `NULL`, `FOREIGN KEY -> reward_policies(id)` | Policy applied |
| `transaction_type` | `String(20)` | `VARCHAR(20)` | `NOT NULL` | `earn` \| `spend` \| `expire` |
| `amount_seconds` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (amount_seconds != 0)` | Positive for `earn`, negative for `spend`/`expire` |
| `activity_label` | `String(80)` | `VARCHAR(80)` | `NULL` | Present for `spend` (e.g., `YouTube`) |
| `description` | `Text` | `TEXT` | `NULL` | Human-readable audit note |
| `idempotency_key` | `String(64)` | `VARCHAR(64)` | `NULL` | Populated for API-triggered `earn`/`spend` |
| `created_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |

**Constraints & Indexes:**
- `UNIQUE (session_id)` where `session_id IS NOT NULL` (guarantees a session can never earn twice).
- `UNIQUE (transaction_type, idempotency_key)` where `idempotency_key IS NOT NULL`.
- `ix_wallet_transactions_created_at` on `(created_at DESC)`.
- `ix_wallet_transactions_type_created` on `(transaction_type, created_at DESC)`.

---

### 3.4 `credit_lots`

Represents each earned batch of credits with its own expiration timestamp so spending can consume credits **earliest-expiring-first**.

| Column | SQLAlchemy Type | SQLite Type | Constraints | Notes |
| --- | --- | --- | --- | --- |
| `id` | `Uuid` | `CHAR(36)` | `PRIMARY KEY` | UUIDv4 |
| `earn_transaction_id` | `Uuid` | `CHAR(36)` | `NOT NULL`, `UNIQUE`, `FOREIGN KEY -> wallet_transactions(id)` | 1:1 with `earn` ledger entry |
| `initial_seconds` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (initial_seconds > 0)` | Original credited seconds |
| `remaining_seconds` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (remaining_seconds >= 0 AND remaining_seconds <= initial_seconds)` | Remaining unspent/unexpired seconds |
| `expires_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC (`created_at + credit_expiry_seconds`) |
| `status` | `String(20)` | `VARCHAR(20)` | `NOT NULL` | `active` \| `depleted` \| `expired` |
| `created_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |
| `updated_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |

**Indexes:**
- `ix_credit_lots_fifo` on `(status, expires_at ASC, created_at ASC)` — optimizes earliest-expiring-first selection and expiry sweeps.

---

### 3.5 `wallet_allocations`

Audit bridge linking every `spend` or `expire` transaction to the specific `credit_lots` it deducted from.

| Column | SQLAlchemy Type | SQLite Type | Constraints | Notes |
| --- | --- | --- | --- | --- |
| `id` | `Uuid` | `CHAR(36)` | `PRIMARY KEY` | UUIDv4 |
| `transaction_id` | `Uuid` | `CHAR(36)` | `NOT NULL`, `FOREIGN KEY -> wallet_transactions(id)` | `spend` or `expire` transaction |
| `credit_lot_id` | `Uuid` | `CHAR(36)` | `NOT NULL`, `FOREIGN KEY -> credit_lots(id)` | Lot deducted |
| `seconds_deducted` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (seconds_deducted > 0)` | Positive deduction amount |
| `created_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |

**Constraints & Indexes:**
- `UNIQUE (transaction_id, credit_lot_id)`.
- `ix_wallet_allocations_lot` on `(credit_lot_id)`.

---

### 3.6 `idempotency_records`

Stores completed mutation responses keyed by `(operation, idempotency_key)` so retries return identical responses without duplicating side effects.

| Column | SQLAlchemy Type | SQLite Type | Constraints | Notes |
| --- | --- | --- | --- | --- |
| `id` | `Uuid` | `CHAR(36)` | `PRIMARY KEY` | UUIDv4 |
| `operation` | `String(40)` | `VARCHAR(40)` | `NOT NULL` | e.g., `session_complete`, `wallet_spend` |
| `idempotency_key` | `String(64)` | `VARCHAR(64)` | `NOT NULL` | Client UUID header |
| `request_hash` | `String(64)` | `VARCHAR(64)` | `NOT NULL` | SHA-256 of canonical request parameters |
| `response_status` | `Integer` | `INTEGER` | `NOT NULL` | HTTP status code |
| `response_body` | `Text` | `TEXT` | `NOT NULL` | JSON response payload |
| `created_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |
| `expires_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | Retention window (e.g., 7 days) |

**Constraints & Indexes:**
- `UNIQUE (operation, idempotency_key)`

---

## 4. Wallet Ledger & Expiry Logic

### 4.1 Ledger Invariants

To guarantee that the wallet balance is always calculated from the transaction ledger and remains consistent with credit lots:

1. **Invariant 1 (Ledger Sum = Active Lot Sum):**
   $$\sum \text{wallet\_transactions.amount\_seconds} = \sum_{\text{status='active'}} \text{credit\_lots.remaining\_seconds}$$
2. **Invariant 2 (Lot Conservation):** For every `credit_lot`:
   $$\text{initial\_seconds} - \sum \text{wallet\_allocations.seconds\_deducted} = \text{remaining\_seconds}$$
3. **Invariant 3 (Cap Enforcement):** After any `earn` transaction settles:
   $$\text{wallet\_balance\_seconds} \le \text{policy.max\_balance\_seconds}$$

### 4.2 Expiry Reconciliation (Materialized Lazy Sweep)

Before reading wallet balance, completing a session (earning), or spending credits:

1. Acquire a write transaction (`BEGIN IMMEDIATE` on SQLite) when mutating (or materialize expiry on read/write consistently — see Pending Decisions).
2. Query all `credit_lots` where `status = 'active'` AND `expires_at <= now_utc` AND `remaining_seconds > 0`.
3. For each expired lot (or aggregated per sweep):
   - Insert an immutable `wallet_transactions` row with `transaction_type = 'expire'` and `amount_seconds = -lot.remaining_seconds`.
   - Insert a `wallet_allocations` row linking the `expire` transaction to `lot.id` for `lot.remaining_seconds`.
   - Update `lot.remaining_seconds = 0`, `lot.status = 'expired'`, `lot.updated_at = now_utc`.

This guarantees `SUM(wallet_transactions.amount_seconds)` always matches the real spendable balance without relying on fragile background cron jobs.

### 4.3 Earning & Cap Calculation

Inside an atomic transaction on `POST /sessions/{id}/complete`:

1. Reconcile expired lots first (so newly expired credits do not falsely consume cap headroom).
2. Compute `current_balance = SUM(wallet_transactions.amount_seconds)`.
3. Compute `raw_reward_seconds` from `accumulated_active_seconds` and active policy rules.
4. Compute `headroom = max(0, policy.max_balance_seconds - current_balance)`.
5. `credited_seconds = min(raw_reward_seconds, headroom)`.
6. If `credited_seconds > 0`:
   - Insert `wallet_transactions` (`earn`, `+credited_seconds`).
   - Insert `credit_lots` (`initial_seconds = credited_seconds`, `remaining_seconds = credited_seconds`, `expires_at = now_utc + policy.credit_expiry_seconds`, `status = 'active'`).

### 4.4 Earliest-Expiring-First Spending

Inside an atomic transaction on `POST /wallet/spend`:

1. Check `idempotency_records` for `(wallet_spend, idempotency_key)`.
2. Reconcile expired lots (`expires_at <= now_utc`).
3. Verify `SUM(wallet_transactions.amount_seconds) >= requested_amount_seconds`; otherwise roll back and return `409 INSUFFICIENT_CREDITS`.
4. Select `credit_lots` where `status = 'active'` and `remaining_seconds > 0` ordered by `expires_at ASC, created_at ASC`.
5. Insert `wallet_transactions` (`spend`, `-requested_amount_seconds`).
6. Iterate through ordered lots, deducting `take = min(needed, lot.remaining_seconds)`:
   - Decrement `lot.remaining_seconds -= take`.
   - If `lot.remaining_seconds == 0`, set `lot.status = 'depleted'`.
   - Insert `wallet_allocations(transaction_id, lot.id, take)`.
   - Decrement `needed -= take` until `needed == 0`.
7. Persist `idempotency_records` entry and commit.

---

## 5. Pending Architecture Decisions

1. **SQLite Transaction Locking (`BEGIN IMMEDIATE`):** SQLite's default `DEFERRED` transactions upgrade read locks to write locks mid-transaction, which can cause `SQLITE_BUSY` failures or race conditions under concurrent requests. Confirm using `BEGIN IMMEDIATE` (plus `PRAGMA busy_timeout = 5000` and `PRAGMA journal_mode = WAL`) for all wallet-mutating transactions.
2. **Expiry Materialization on `GET /wallet`:** Should `GET /wallet` materialize `expire` transactions in the DB when expired lots are detected (making `GET` write to the DB), or only compute/display expired status on `GET` and materialize `expire` rows during write operations (or via an optional background sweep)?
3. **Focus Session Pause/Resume Audit Granularity:** Is storing `accumulated_active_seconds` + `last_resumed_at` on `focus_sessions` sufficient for v0.1, or should a `focus_session_segments` table track every individual start/pause/resume timestamp pair for future analytics?
4. **Wallet Cap Overflow Behavior:** When `current_balance + raw_reward_seconds > max_balance_seconds`, confirm that excess earned seconds are **clamped/forfeited** at grant time (rather than queued as pending overflow).
5. **Single Open Session Constraint:** Confirm whether the database should enforce a partial unique index limiting the user to at most one `active` or `paused` focus session at a time.
6. **UUID Storage Format:** SQLAlchemy's `Uuid` type stores 32-char hex or 36-char string in SQLite (`CHAR(36)`/`CHAR(32)`). Confirm standard string representation (`as_uuid=True` with SQLAlchemy `Uuid`) for clean Alembic portability to PostgreSQL later.
