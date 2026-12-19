# Tymora Database Design Specification (v0.1 Approved Direction)

> **Status:** Updated with Approved Architecture Decisions (Tymora v0.1)  
> **Engine:** SQLite (`WAL` mode, `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout = 5000`) via **synchronous SQLAlchemy 2.x** and **Alembic** migrations. Designed for clean future portability to PostgreSQL.

---

## 1. Approved Database Foundations

1. **Synchronous SQLAlchemy 2.x:** Uses Python's synchronous `sqlite3` DBAPI (`Session`, `sessionmaker`) rather than `aiosqlite`.
2. **SQLite Connection Pragmas (enforced on every connection):**
   - `PRAGMA journal_mode = WAL;`
   - `PRAGMA foreign_keys = ON;`
   - `PRAGMA busy_timeout = 5000;`
3. **Atomic Transactions:** All wallet and session mutations execute inside explicit atomic transactions (`BEGIN IMMEDIATE` on SQLite write sessions) to eliminate write-skew and concurrent double-spend races.
4. **UUID Primary Keys & UTC Timestamps:** All primary keys use UUIDv4 (`Uuid` / `CHAR(36)`), and all datetime columns store UTC timestamps (`DateTime(timezone=True)`).
5. **Integer Seconds Everywhere:** All durations, balances, caps, and credit amounts are stored as `INTEGER` seconds.
6. **Non-Mutating GET Reads:** `GET` queries never insert `expire` ledger entries or update `credit_lots`. Live available balance during reads filters `expires_at > now_utc`.

---

## 2. Entity-Relationship Overview

```mermaid
erDiagram
    REWARD_POLICIES ||--o{ FOCUS_SESSIONS : "governs"
    FOCUS_SESSIONS ||--|{ FOCUS_SESSION_SEGMENTS : "tracks active work"
    FOCUS_SESSIONS ||--o| WALLET_TRANSACTIONS : "earns"
    ENTERTAINMENT_SESSIONS ||--o| WALLET_TRANSACTIONS : "spends"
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
        datetime paused_at
        datetime ended_at
        int total_active_seconds
        int reward_seconds_granted
        string interruption_reason
        datetime created_at
        datetime updated_at
    }

    FOCUS_SESSION_SEGMENTS {
        uuid id PK
        uuid focus_session_id FK
        int segment_index
        datetime started_at
        datetime ended_at
        int duration_seconds
        datetime created_at
    }

    ENTERTAINMENT_SESSIONS {
        uuid id PK
        string activity_label
        text notes
        string status
        datetime started_at
        datetime ended_at
        int duration_seconds
        int credits_deducted_seconds
        datetime created_at
        datetime updated_at
    }

    WALLET_TRANSACTIONS {
        uuid id PK
        uuid focus_session_id FK
        uuid entertainment_session_id FK
        uuid policy_id FK
        string transaction_type
        int amount_seconds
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

## 3. Table Specifications

### 3.1 `reward_policies`

Versioned reward policies. Updating the policy creates a new active row and marks the prior row inactive so historical sessions retain exact policy provenance.

| Column | SQLAlchemy Type | SQLite Type | Constraints | Notes |
| --- | --- | --- | --- | --- |
| `id` | `Uuid` | `CHAR(36)` | `PRIMARY KEY` | UUIDv4 |
| `earn_ratio_numerator` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (earn_ratio_numerator >= 1)` | Default `2` |
| `earn_ratio_denominator` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (earn_ratio_denominator >= 1)` | Default `1` (1 min work = 2 min entertainment) |
| `max_balance_seconds` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (max_balance_seconds >= 60)` | Default `10800` (180 min) |
| `credit_expiry_seconds` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (credit_expiry_seconds >= 60)` | Default `172800` (48 hours) |
| `min_earning_interval_seconds` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (min_earning_interval_seconds >= 1)` | Default `60` |
| `is_active` | `Boolean` | `BOOLEAN` | `NOT NULL` | Single active row enforced by partial unique index |
| `created_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |

**Indexes:**
- `UNIQUE INDEX uq_reward_policies_single_active ON reward_policies (is_active) WHERE is_active = 1`

---

### 3.2 `focus_sessions`

Tracks manual focus sessions. Only **one non-terminal session** (`active`, `paused`, or `needs_review`) may exist at any time.

| Column | SQLAlchemy Type | SQLite Type | Constraints | Notes |
| --- | --- | --- | --- | --- |
| `id` | `Uuid` | `CHAR(36)` | `PRIMARY KEY` | UUIDv4 |
| `policy_id` | `Uuid` | `CHAR(36)` | `NOT NULL`, `FOREIGN KEY -> reward_policies(id)` | Policy active for session |
| `title` | `String(120)` | `VARCHAR(120)` | `NOT NULL` | User-supplied label |
| `category` | `String(50)` | `VARCHAR(50)` | `NOT NULL` | e.g., `coding`, `reading`, `exercise` |
| `notes` | `Text` | `TEXT` | `NULL` | Optional notes |
| `session_mode` | `String(24)` | `VARCHAR(24)` | `NOT NULL` | `manual_online` \| `manual_offline` |
| `is_self_reported` | `Boolean` | `BOOLEAN` | `NOT NULL`, default `True` | Always `True` for manual v0.1 sessions |
| `verification_status` | `String(24)` | `VARCHAR(24)` | `NOT NULL` | Always `self_reported` for v0.1 |
| `status` | `String(20)` | `VARCHAR(20)` | `NOT NULL` | `active` \| `paused` \| `needs_review` \| `completed` \| `cancelled` |
| `started_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |
| `paused_at` | `DateTime(timezone=True)` | `DATETIME` | `NULL` | UTC; populated when paused |
| `ended_at` | `DateTime(timezone=True)` | `DATETIME` | `NULL` | UTC; populated when terminal (`completed`/`cancelled`) |
| `total_active_seconds` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (total_active_seconds >= 0)` | Sum of finalized active segments (0 until segments close) |
| `reward_seconds_granted` | `Integer` | `INTEGER` | `NULL`, `CHECK (reward_seconds_granted >= 0)` | Populated on terminal state |
| `interruption_reason` | `String(120)` | `VARCHAR(120)` | `NULL` | Populated if transitioned to `needs_review` |
| `reviewed_at` | `DateTime(timezone=True)` | `DATETIME` | `NULL` | UTC; populated when recovery review resolved |
| `created_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |
| `updated_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |

**Constraints & Indexes:**
- `UNIQUE INDEX uq_focus_sessions_single_open ON focus_sessions ((1)) WHERE status IN ('active', 'paused', 'needs_review')` — enforces the single non-terminal focus session invariant at the database level.
- `ix_focus_sessions_status` on `(status)`
- `ix_focus_sessions_started_at` on `(started_at DESC)`

---

### 3.3 `focus_session_segments`

Records each continuous active work interval for a `focus_sessions` row. Paused periods do **not** create segments and never earn rewards.

| Column | SQLAlchemy Type | SQLite Type | Constraints | Notes |
| --- | --- | --- | --- | --- |
| `id` | `Uuid` | `CHAR(36)` | `PRIMARY KEY` | UUIDv4 |
| `focus_session_id` | `Uuid` | `CHAR(36)` | `NOT NULL`, `FOREIGN KEY -> focus_sessions(id) ON DELETE CASCADE` | Parent session |
| `segment_index` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (segment_index >= 1)` | 1-based monotonic index within session |
| `started_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC segment start (on session start or resume) |
| `ended_at` | `DateTime(timezone=True)` | `DATETIME` | `NULL` | UTC segment end (on pause, complete, cancel, or review resolution) |
| `duration_seconds` | `Integer` | `INTEGER` | `NULL`, `CHECK (duration_seconds >= 0)` | `int((ended_at - started_at).total_seconds())` or reviewed duration |
| `created_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |

**Constraints & Indexes:**
- `UNIQUE (focus_session_id, segment_index)`
- `UNIQUE INDEX uq_focus_segment_single_open ON focus_session_segments (focus_session_id) WHERE ended_at IS NULL` — at most one open segment per session.

---

### 3.4 `entertainment_sessions`

Tracks manually controlled timed entertainment sessions that consume wallet credits upon completion (`stop`).

| Column | SQLAlchemy Type | SQLite Type | Constraints | Notes |
| --- | --- | --- | --- | --- |
| `id` | `Uuid` | `CHAR(36)` | `PRIMARY KEY` | UUIDv4 |
| `activity_label` | `String(80)` | `VARCHAR(80)` | `NOT NULL` | e.g., `YouTube`, `Gaming`, `Netflix` |
| `notes` | `Text` | `TEXT` | `NULL` | Optional user notes |
| `status` | `String(20)` | `VARCHAR(20)` | `NOT NULL` | `active` \| `completed` \| `cancelled` |
| `started_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |
| `ended_at` | `DateTime(timezone=True)` | `DATETIME` | `NULL` | UTC |
| `duration_seconds` | `Integer` | `INTEGER` | `NULL`, `CHECK (duration_seconds >= 0)` | Actual elapsed integer seconds |
| `credits_deducted_seconds` | `Integer` | `INTEGER` | `NULL`, `CHECK (credits_deducted_seconds >= 0)` | Actual credits deducted from wallet |
| `created_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |
| `updated_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |

**Constraints & Indexes:**
- `ix_entertainment_sessions_status` on `(status)`
- `ix_entertainment_sessions_started_at` on `(started_at DESC)`

---

### 3.5 `wallet_transactions`

Immutable append-only ledger of all balance-affecting events.

| Column | SQLAlchemy Type | SQLite Type | Constraints | Notes |
| --- | --- | --- | --- | --- |
| `id` | `Uuid` | `CHAR(36)` | `PRIMARY KEY` | UUIDv4 |
| `focus_session_id` | `Uuid` | `CHAR(36)` | `NULL`, `FOREIGN KEY -> focus_sessions(id)` | Present for `earn` |
| `entertainment_session_id` | `Uuid` | `CHAR(36)` | `NULL`, `FOREIGN KEY -> entertainment_sessions(id)` | Present for `spend` |
| `policy_id` | `Uuid` | `CHAR(36)` | `NULL`, `FOREIGN KEY -> reward_policies(id)` | Policy applied on `earn` |
| `transaction_type` | `String(20)` | `VARCHAR(20)` | `NOT NULL` | `earn` \| `spend` \| `expire` |
| `amount_seconds` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (amount_seconds != 0)` | Positive for `earn`; negative for `spend` / `expire` |
| `description` | `Text` | `TEXT` | `NULL` | Human-readable audit note |
| `idempotency_key` | `String(64)` | `VARCHAR(64)` | `NULL` | Client UUID header for API mutations |
| `created_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |

**Constraints & Indexes:**
- `UNIQUE INDEX uq_wallet_tx_focus_session ON wallet_transactions (focus_session_id) WHERE focus_session_id IS NOT NULL`
- `UNIQUE INDEX uq_wallet_tx_entertainment_session ON wallet_transactions (entertainment_session_id) WHERE entertainment_session_id IS NOT NULL`
- `UNIQUE INDEX uq_wallet_tx_idempotency ON wallet_transactions (transaction_type, idempotency_key) WHERE idempotency_key IS NOT NULL`
- `ix_wallet_transactions_created_at` on `(created_at DESC)`

---

### 3.6 `credit_lots`

Each `earn` transaction (> 0 credited seconds) creates one `credit_lot` expiring 48 hours (`172,800`s) after earning.

| Column | SQLAlchemy Type | SQLite Type | Constraints | Notes |
| --- | --- | --- | --- | --- |
| `id` | `Uuid` | `CHAR(36)` | `PRIMARY KEY` | UUIDv4 |
| `earn_transaction_id` | `Uuid` | `CHAR(36)` | `NOT NULL`, `UNIQUE`, `FOREIGN KEY -> wallet_transactions(id)` | 1:1 with `earn` row |
| `initial_seconds` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (initial_seconds > 0)` | Credited seconds |
| `remaining_seconds` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (remaining_seconds >= 0 AND remaining_seconds <= initial_seconds)` | Available unspent seconds |
| `expires_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC (`created_at + credit_expiry_seconds`) |
| `status` | `String(20)` | `VARCHAR(20)` | `NOT NULL` | `active` \| `depleted` \| `expired` |
| `created_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |
| `updated_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |

**Indexes:**
- `ix_credit_lots_fifo` on `(status, expires_at ASC, created_at ASC)`

---

### 3.7 `wallet_allocations`

Audit bridge linking every `spend` or `expire` transaction to the `credit_lots` it deducted from.

| Column | SQLAlchemy Type | SQLite Type | Constraints | Notes |
| --- | --- | --- | --- | --- |
| `id` | `Uuid` | `CHAR(36)` | `PRIMARY KEY` | UUIDv4 |
| `transaction_id` | `Uuid` | `CHAR(36)` | `NOT NULL`, `FOREIGN KEY -> wallet_transactions(id)` | `spend` or `expire` transaction |
| `credit_lot_id` | `Uuid` | `CHAR(36)` | `NOT NULL`, `FOREIGN KEY -> credit_lots(id)` | Deducted lot |
| `seconds_deducted` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (seconds_deducted > 0)` | Positive deducted amount |
| `created_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |

**Constraints & Indexes:**
- `UNIQUE (transaction_id, credit_lot_id)`
- `ix_wallet_allocations_lot` on `(credit_lot_id)`

---

### 3.8 `idempotency_records`

Stores completed mutation results keyed by `(operation, idempotency_key)`. Replaying the same key with a matching `request_hash` returns the cached response; replaying with a different `request_hash` returns `HTTP 409 Conflict`.

| Column | SQLAlchemy Type | SQLite Type | Constraints | Notes |
| --- | --- | --- | --- | --- |
| `id` | `Uuid` | `CHAR(36)` | `PRIMARY KEY` | UUIDv4 |
| `operation` | `String(40)` | `VARCHAR(40)` | `NOT NULL` | e.g., `focus_complete`, `entertainment_stop` |
| `idempotency_key` | `String(64)` | `VARCHAR(64)` | `NOT NULL` | Client UUID header |
| `request_hash` | `String(64)` | `VARCHAR(64)` | `NOT NULL` | SHA-256 of canonical request + target ID |
| `response_status` | `Integer` | `INTEGER` | `NOT NULL` | Cached HTTP status code |
| `response_body` | `Text` | `TEXT` | `NOT NULL` | Cached JSON response |
| `created_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |
| `expires_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | Retention window |

**Constraints & Indexes:**
- `UNIQUE (operation, idempotency_key)`

---

## 4. Wallet Ledger, Reward, and Expiry Semantics

### 4.1 Read-Only Balance Calculation (`GET` Paths)

`GET` endpoints **never** write to the database. To compute the live spendable balance:

$$\text{available\_balance\_seconds} = \sum_{\substack{\text{status='active'} \\ \text{expires\_at} > \text{now\_utc}}} \text{credit\_lots.remaining\_seconds}$$

When all overdue lots have been materialized on write paths, this value equals $\sum \text{wallet\_transactions.amount\_seconds}$ minus any newly elapsed unexpired-flag lots.

### 4.2 Expiry Materialization (Write Paths Only)

At the start of any wallet-mutating transaction (`focus_complete`, `entertainment_stop`, or future scheduled maintenance write job) inside `BEGIN IMMEDIATE`:

1. Find `credit_lots` where `status = 'active'` AND `expires_at <= now_utc` AND `remaining_seconds > 0`.
2. For each overdue lot:
   - Append `wallet_transactions` (`transaction_type = 'expire'`, `amount_seconds = -lot.remaining_seconds`).
   - Append `wallet_allocations(transaction_id, lot.id, lot.remaining_seconds)`.
   - Set `lot.remaining_seconds = 0`, `lot.status = 'expired'`, `lot.updated_at = now_utc`.

### 4.3 Reward Calculation on Focus Session Completion

Inside an atomic write transaction:

1. Materialize any overdue expired lots first.
2. Close any open `focus_session_segments` row (`ended_at = now_utc`, `duration_seconds = int((now_utc - started_at).total_seconds())`).
3. Compute `total_active_seconds = sum(segment.duration_seconds for segment in session.segments)`.
4. Evaluate against policy:
   - If `total_active_seconds < policy.min_earning_interval_seconds` (`60`s): `raw_reward_seconds = 0`.
   - Else: `raw_reward_seconds = (total_active_seconds * policy.earn_ratio_numerator) // policy.earn_ratio_denominator` (exact integer seconds; with `2/1`, `90s` → `180s`).
5. Compute `current_balance = SUM(active non-expired credit_lots.remaining_seconds)`.
6. Compute `headroom = max(0, policy.max_balance_seconds - current_balance)` (`max_balance_seconds = 10800`).
7. `credited_seconds = min(raw_reward_seconds, headroom)`. Excess `(raw_reward_seconds - credited_seconds)` is forfeited at grant time.
8. If `credited_seconds > 0`, insert `wallet_transactions` (`earn`, `+credited_seconds`) and `credit_lots` (`expires_at = now_utc + policy.credit_expiry_seconds`).

### 4.4 Earliest-Expiring-First Deduction on Entertainment Stop

Inside an atomic write transaction:

1. Materialize any overdue expired lots first.
2. Compute `duration_seconds = int((now_utc - entertainment_session.started_at).total_seconds())`.
3. Verify `available_balance >= duration_seconds`; if insufficient (subject to overdraft settlement rule in Section 5), fail cleanly with `HTTP 409 Conflict` (`INSUFFICIENT_CREDITS`) without mutating ledger rows.
4. Select `credit_lots` where `status = 'active'` and `remaining_seconds > 0` ordered by `expires_at ASC, created_at ASC`.
5. Insert `wallet_transactions` (`spend`, `-deducted_seconds`, `entertainment_session_id = session.id`).
6. Deduct across lots earliest-expiring-first, inserting `wallet_allocations` and marking depleted lots `status = 'depleted'`.

---

## 5. Remaining Unresolved Details

1. **Entertainment Session Overdraft Settlement on Stop:** If an active entertainment session runs longer than the user's current balance (e.g., balance was `1,200s` and elapsed duration on stop reaches `1,800s`), confirm whether stopping should:
   - **Option A:** Deduct up to available balance (`1,200s`, bringing wallet to `0`) and close the session with an `overdraft_seconds` audit note (preventing the session from being stuck open), **OR**
   - **Option B:** Strictly reject with `HTTP 409` (requiring a manual adjustment/force-stop flow).
2. **Single Active Entertainment Session:** Confirm whether at most one `active` entertainment session should be enforced via a partial unique index (matching `focus_sessions`).
3. **Focus Session Interruption Detection Threshold:** Confirm exact rules for moving an `active` session into `needs_review` (e.g., startup sweep on server restart + configurable max segment age threshold).
