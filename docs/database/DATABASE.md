# Tymora Database Design Specification (v0.1 Approved)

> **Status:** Approved Schema Design (Milestone 1 `0001`, Milestone 2 `0002`–`0004`, Milestone 3 Stage 3.1 `0005`, and **Milestone 3 Stage 3.2 `0006` Implemented & Merged**; Stage 3.3+ Device/Entertainment Lifecycle Schema Additions Planned)  
> **Engine:** SQLite (`WAL` mode, `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout = 5000`) via **synchronous SQLAlchemy 2.x** (`sqlite` / `sqlite+pysqlite` only in v0.1) and **Alembic** migrations. Designed for clean future portability to PostgreSQL (`2,147,483,647` signed 32-bit upper bounds on policy rule and persisted focus duration integers).

---

## 1. Approved Database Foundations

1. **Synchronous SQLAlchemy 2.x:** Uses Python's synchronous `sqlite3` DBAPI (`Session`, `sessionmaker`); `Settings` and `build_engine()` explicitly reject async SQLite drivers (such as `sqlite+aiosqlite`) and non-SQLite URLs in v0.1 ([ADR-002](../adr/ADR-002-synchronous-sqlalchemy-sqlite-wal.md)).
2. **SQLite Connection Pragmas (enforced on every runtime connection):**
   - `PRAGMA journal_mode = WAL;`
   - `PRAGMA foreign_keys = ON;`
   - `PRAGMA busy_timeout = 5000;`
3. **Migration Foreign-Key Rebuild Strategy (`migrations/env.py`):** During online SQLite schema migrations (`render_as_batch=True`), `env.py` temporarily disables `PRAGMA foreign_keys` outside any active transaction using `connection.connection.driver_connection`, runs migrations inside a single Alembic transaction, verifies `PRAGMA foreign_key_check` returns zero rows before commit, and restores/verifies `PRAGMA foreign_keys = ON` after commit/rollback (invalidating the connection and disposing the engine if restoration fails). Normal runtime application connections always retain `PRAGMA foreign_keys = ON`.
   - **Online-Only Migrations `0002`–`0006` Scope:** Online Alembic execution (`alembic upgrade head`) is supported and tested locally. Migrations `0002_wallet_tx_sign_invariant`, `0003_focus_policy_reassignment_audit`, `0004_focus_persisted_duration_bounds`, `0005_wallet_fifo_and_lease_reservations`, and `0006_debt_accounting_and_extensions` explicitly require online execution because their historical-data preflights (and `0005`/`0006` index verification & downgrade safety checks) query existing rows and SQLite index metadata before applying batch schema changes; full offline SQL generation (`alembic upgrade head --sql` and `downgrade --sql`) is intentionally unsupported and raises a clear `RuntimeError`. Migrations `0003`–`0006` embed their own frozen `2147483647` numeric bound rather than importing runtime application constants. Migrations `0001` (`89e152c6d99e`) through `0006` remain merged and untouched.
4. **Atomic Transactions:** All wallet and session mutations execute inside explicit atomic transactions (`BEGIN IMMEDIATE` on SQLite write sessions).
5. **UUID Primary Keys & UTC Timestamps:** All primary keys use UUIDv4 (`Uuid` / `CHAR(36)`), and all datetime columns store UTC timestamps (`DateTime(timezone=True)`).
6. **Integer Seconds Everywhere:** All durations, balances, caps, overdrafts, and credit amounts are stored as `INTEGER` seconds.
7. **Non-Mutating GET Reads:** `GET` queries never insert `expire` ledger entries or update `credit_lots`. Live available balance during reads filters `expires_at > now_utc`.

---

## 2. Entity-Relationship Overview

```mermaid
erDiagram
    REWARD_POLICIES ||--o{ FOCUS_SESSIONS : "governs"
    REWARD_POLICIES ||--o{ FOCUS_SESSION_POLICY_AUDITS : "reassigned from/to"
    FOCUS_SESSIONS ||--|{ FOCUS_SESSION_SEGMENTS : "tracks active work"
    FOCUS_SESSIONS ||--o{ FOCUS_SESSION_REVIEW_AUDITS : "audited by"
    FOCUS_SESSIONS ||--o{ FOCUS_SESSION_POLICY_AUDITS : "policy changes"
    FOCUS_SESSIONS ||--o| WALLET_TRANSACTIONS : "earns"
    ENTERTAINMENT_SESSIONS ||--|{ ENTERTAINMENT_SESSION_SEGMENTS : "tracks active spend"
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

    FOCUS_SESSION_REVIEW_AUDITS {
        uuid id PK
        uuid focus_session_id FK
        string action
        string previous_status
        int raw_elapsed_seconds
        int approved_active_seconds
        text review_note
        datetime reviewed_at
        datetime created_at
    }

    FOCUS_SESSION_POLICY_AUDITS {
        uuid id PK
        uuid focus_session_id FK
        int sequence_number
        uuid previous_policy_id FK
        uuid new_policy_id FK
        string reason
        datetime reassigned_at
        datetime created_at
    }

    ENTERTAINMENT_SESSIONS {
        uuid id PK
        string activity_label
        text notes
        string status
        datetime started_at
        datetime paused_at
        datetime ended_at
        int total_active_seconds
        int credits_deducted_seconds
        int overdraft_seconds
        datetime created_at
        datetime updated_at
    }

    ENTERTAINMENT_SESSION_SEGMENTS {
        uuid id PK
        uuid entertainment_session_id FK
        int segment_index
        datetime started_at
        datetime ended_at
        int duration_seconds
        datetime created_at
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

> **Milestone 3 Schema Evolution Note:** The diagram above reflects the currently migrated `0001`–`0004` schema (`ENTERTAINMENT_SESSIONS ||--o| WALLET_TRANSACTIONS`). Under accepted [ADR-011](../adr/ADR-011-server-authoritative-entertainment-entitlements.md) and §5 below (not yet migrated), `wallet_transactions` evolves to support multiple `spend` rows per `entertainment_session_id` linked 1:1 to `entertainment_session_leases`, alongside `credit_lot_reservations`, `entertainment_lease_reports`, and separate debt-ledger tables (`ADR-012`).

---

## 3. Table Specifications

### 3.1 `reward_policies`

Versioned reward policies. Updating the policy creates a new active row and marks the prior row inactive so historical sessions retain exact policy provenance.

| Column | SQLAlchemy Type | SQLite Type | Constraints | Notes |
| --- | --- | --- | --- | --- |
| `id` | `Uuid` | `CHAR(36)` | `PRIMARY KEY` | UUIDv4 |
| `earn_ratio_numerator` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (earn_ratio_numerator >= 1 AND <= 2147483647)` | Default `2` |
| `earn_ratio_denominator` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (earn_ratio_denominator >= 1 AND <= 2147483647)` | Default `1` (`1:2` work:entertainment) |
| `max_balance_seconds` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (max_balance_seconds >= 60 AND <= 2147483647)` | Default `10800` (180 min) |
| `credit_expiry_seconds` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (credit_expiry_seconds >= 60 AND <= 2147483647)` | Default `172800` (48 hours) |
| `min_earning_interval_seconds` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (min_earning_interval_seconds >= 1 AND <= 2147483647)` | Default `60` *(cumulative active focus threshold in seconds)* |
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
| `paused_at` | `DateTime(timezone=True)` | `DATETIME` | `NULL` | UTC; populated while `paused`, cleared on `resume`/`complete`/`cancel` |
| `ended_at` | `DateTime(timezone=True)` | `DATETIME` | `NULL` | UTC; populated when terminal (`completed`/`cancelled`) |
| `total_active_seconds` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (total_active_seconds >= 0 AND <= 2147483647)` | Bounded cumulative active seconds (or approved duration after review) |
| `reward_seconds_granted` | `Integer` | `INTEGER` | `NULL`, `CHECK (reward_seconds_granted >= 0)` | Populated on terminal state |
| `interruption_reason` | `String(120)` | `VARCHAR(120)` | `NULL` | e.g., `server_restart_open_segment` \| `segment_exceeded_4h` |
| `reviewed_at` | `DateTime(timezone=True)` | `DATETIME` | `NULL` | UTC; populated when recovery review resolved |
| `created_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |
| `updated_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |

**Constraints & Indexes:**
- `UNIQUE INDEX uq_focus_sessions_single_open ON focus_sessions ((1)) WHERE status IN ('active', 'paused', 'needs_review')`
- `ix_focus_sessions_status` on `(status)`
- `ix_focus_sessions_started_at` on `(started_at DESC)`

---

### 3.3 `focus_session_segments`

Records each continuous active work interval for a `focus_sessions` row. Paused periods do **not** create segments and never earn rewards.

| Column | SQLAlchemy Type | SQLite Type | Constraints | Notes |
| --- | --- | --- | --- | --- |
| `id` | `Uuid` | `CHAR(36)` | `PRIMARY KEY` | UUIDv4 |
| `focus_session_id` | `Uuid` | `CHAR(36)` | `NOT NULL`, `FOREIGN KEY -> focus_sessions(id) ON DELETE CASCADE` | Parent session |
| `segment_index` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (segment_index >= 1)` | 1-based monotonic index |
| `started_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC segment start |
| `ended_at` | `DateTime(timezone=True)` | `DATETIME` | `NULL` | UTC segment end (null while active) |
| `duration_seconds` | `Integer` | `INTEGER` | `NULL`, `CHECK (duration_seconds IS NULL OR (duration_seconds >= 0 AND <= 2147483647))` | Integer seconds when closed (`NULL` while open) |
| `created_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |

**Constraints & Indexes:**
- `UNIQUE (focus_session_id, segment_index)`
- `UNIQUE INDEX uq_focus_segment_single_open ON focus_session_segments (focus_session_id) WHERE ended_at IS NULL`

---

### 3.4 `focus_session_review_audits`

Application-level append-only audit log created whenever an interrupted (`needs_review`) focus session is reviewed ([ADR-008](../adr/ADR-008-interrupted-focus-recovery-and-audit.md)). Enforced via absence of update/delete repository or API methods, removal of `delete-orphan` cascade on `FocusSession.review_audits` (`cascade="save-update, merge"`), and database-level `FOREIGN KEY -> focus_sessions(id)` restriction blocking deletion of referenced parent sessions (`PRAGMA foreign_keys = ON`). *(Note: no database update/delete triggers are installed on this table in v0.1.)*

| Column | SQLAlchemy Type | SQLite Type | Constraints | Notes |
| --- | --- | --- | --- | --- |
| `id` | `Uuid` | `CHAR(36)` | `PRIMARY KEY` | UUIDv4 |
| `focus_session_id` | `Uuid` | `CHAR(36)` | `NOT NULL`, `FOREIGN KEY -> focus_sessions(id)` | Reviewed session |
| `action` | `String(32)` | `VARCHAR(32)` | `NOT NULL` | `adjust_and_complete` \| `discard_session` |
| `previous_status` | `String(20)` | `VARCHAR(20)` | `NOT NULL` | `needs_review` |
| `raw_elapsed_seconds` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (raw_elapsed_seconds >= 0 AND <= 2147483647)` | Bounded pre-review active + interrupted segment baseline |
| `approved_active_seconds` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (approved_active_seconds >= 0 AND <= 2147483647)` | User-confirmed active seconds (`0` for `discard_session`) |
| `review_note` | `Text` | `TEXT` | `NOT NULL` | Mandatory explanation from user |
| `reviewed_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |
| `created_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |

**Indexes:**
- `ix_focus_review_audits_session` on `(focus_session_id, created_at DESC)`

---

### 3.4b `focus_session_policy_audits`

Application-level append-only audit log recording every immediate policy reassignment performed by `PUT /api/v1/policy` (`Migration 0003_focus_policy_reassignment_audit`). Enforced via absence of update/delete repository or API methods, `cascade="save-update, merge"` on `FocusSession.policy_audits` (no `delete-orphan`), and database foreign-key restrictions preventing deletion of referenced `focus_sessions` or `reward_policies` rows (`PRAGMA foreign_keys = ON`). Chronological ordering relies strictly on monotonic per-session `sequence_number` (`ORDER BY sequence_number ASC`), never timestamps or UUIDv4 identifiers.

| Column | SQLAlchemy Type | SQLite Type | Constraints | Notes |
| --- | --- | --- | --- | --- |
| `id` | `Uuid` | `CHAR(36)` | `PRIMARY KEY` | UUIDv4 |
| `focus_session_id` | `Uuid` | `CHAR(36)` | `NOT NULL`, `FOREIGN KEY -> focus_sessions(id)` | Reassigned non-terminal session |
| `sequence_number` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (sequence_number >= 1)` | Per-session monotonic sequence starting at `1` |
| `previous_policy_id` | `Uuid` | `CHAR(36)` | `NOT NULL`, `FOREIGN KEY -> reward_policies(id)` | Prior policy on the session (`!= new_policy_id`) |
| `new_policy_id` | `Uuid` | `CHAR(36)` | `NOT NULL`, `FOREIGN KEY -> reward_policies(id)` | Newly activated policy (`!= previous_policy_id`) |
| `reason` | `String(64)` | `VARCHAR(64)` | `NOT NULL`, `CHECK (length(trim(reason)) >= 1)` | e.g., `policy_updated_immediate_application` |
| `reassigned_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC reassignment timestamp |
| `created_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |

**Constraints:**
- `UNIQUE (focus_session_id, sequence_number)` (`uq_focus_policy_audit_session_seq`)
- `CHECK (previous_policy_id != new_policy_id)` (`ck_focus_policy_audits_distinct_policies`)
- `CHECK (sequence_number >= 1)` (`ck_focus_policy_audits_sequence`)
- `CHECK (length(trim(reason)) >= 1)` (`ck_focus_policy_audits_reason_nonempty`)

---

### 3.5 `entertainment_sessions`

Current v0.1 schema baseline for timed entertainment sessions (`start`, `pause`, `resume`, `stop`; no `cancel`). The Milestone 3 target behavior is defined by [ADR-011](../adr/ADR-011-server-authoritative-entertainment-entitlements.md) and [ADR-012](../adr/ADR-012-explicit-extension-debt-accounting.md); ADR-007 is superseded. Only one non-terminal entertainment session (`active` or `paused`) may exist.

| Column | SQLAlchemy Type | SQLite Type | Constraints | Notes |
| --- | --- | --- | --- | --- |
| `id` | `Uuid` | `CHAR(36)` | `PRIMARY KEY` | UUIDv4 |
| `activity_label` | `String(80)` | `VARCHAR(80)` | `NOT NULL` | e.g., `YouTube`, `Gaming`, `Netflix` |
| `notes` | `Text` | `TEXT` | `NULL` | Optional user notes |
| `status` | `String(20)` | `VARCHAR(20)` | `NOT NULL` | `active` \| `paused` \| `completed` |
| `started_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |
| `paused_at` | `DateTime(timezone=True)` | `DATETIME` | `NULL` | UTC; populated when paused |
| `ended_at` | `DateTime(timezone=True)` | `DATETIME` | `NULL` | UTC; populated on `stop` |
| `total_active_seconds` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (total_active_seconds >= 0)` | Cumulative active configured-app seconds reconciled from accepted lease reports in M3 |
| `credits_deducted_seconds` | `Integer` | `INTEGER` | `NULL`, `CHECK (credits_deducted_seconds >= 0)` | Cumulative normal wallet credits consumed through reconciled leases |
| `overdraft_seconds` | `Integer` | `INTEGER` | `NULL`, `CHECK (overdraft_seconds >= 0)` | Legacy v0.1 compatibility column; new M3 sessions set `0`; never used as debt |
| `created_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |
| `updated_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |

**Constraints & Indexes:**
- `UNIQUE INDEX uq_entertainment_sessions_single_open ON entertainment_sessions ((1)) WHERE status IN ('active', 'paused')`
- `ix_entertainment_sessions_status` on `(status)`
- `ix_entertainment_sessions_started_at` on `(started_at DESC)`

> **Cross-Session Mutual Exclusion (`ADR-010`):** A `paused` focus session and an `active` entertainment session (or vice versa) are permitted to coexist in the database, so separate per-table single-open indexes remain valid. Mutual exclusion between simultaneously `active` focus and entertainment sessions is enforced atomically in the backend service layer inside `BEGIN IMMEDIATE` transactions (returning `HTTP 409`).

---

### 3.6 `entertainment_session_segments`

Records each continuous active entertainment interval so paused periods never consume credits and prior consumption is never erased.

| Column | SQLAlchemy Type | SQLite Type | Constraints | Notes |
| --- | --- | --- | --- | --- |
| `id` | `Uuid` | `CHAR(36)` | `PRIMARY KEY` | UUIDv4 |
| `entertainment_session_id` | `Uuid` | `CHAR(36)` | `NOT NULL`, `FOREIGN KEY -> entertainment_sessions(id) ON DELETE CASCADE` | Parent entertainment session |
| `segment_index` | `Integer` | `INTEGER` | `NOT NULL`, `CHECK (segment_index >= 1)` | 1-based monotonic index |
| `started_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC segment start |
| `ended_at` | `DateTime(timezone=True)` | `DATETIME` | `NULL` | UTC segment end (null while active) |
| `duration_seconds` | `Integer` | `INTEGER` | `NULL`, `CHECK (duration_seconds IS NULL OR (duration_seconds >= 0 AND <= 2147483647))` | Integer seconds when closed (`NULL` while open) |
| `created_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |

**Constraints & Indexes:**
- `UNIQUE (entertainment_session_id, segment_index)`
- `UNIQUE INDEX uq_entertainment_segment_single_open ON entertainment_session_segments (entertainment_session_id) WHERE ended_at IS NULL`

---

### 3.7 `wallet_transactions`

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
- `CHECK (transaction_type IN ('earn', 'spend', 'expire'))` (`ck_wallet_transactions_type`)
- `CHECK (amount_seconds != 0)` (`ck_wallet_transactions_nonzero`)
- `CHECK ((transaction_type = 'earn' AND amount_seconds > 0) OR (transaction_type IN ('spend', 'expire') AND amount_seconds < 0))` (`ck_wallet_transactions_sign`, added in Migration `0002_wallet_tx_sign_invariant`)
- `UNIQUE INDEX uq_wallet_tx_focus_session ON wallet_transactions (focus_session_id) WHERE focus_session_id IS NOT NULL`
- `UNIQUE INDEX uq_wallet_tx_entertainment_session ON wallet_transactions (entertainment_session_id) WHERE entertainment_session_id IS NOT NULL`
- `UNIQUE INDEX uq_wallet_tx_idempotency ON wallet_transactions (transaction_type, idempotency_key) WHERE idempotency_key IS NOT NULL`
- `ix_wallet_transactions_created_at` on `(created_at DESC)`

> **Database & Service Sign Invariant:** `ck_wallet_transactions_sign` is enforced at both the database layer (Migration `0002_wallet_tx_sign_invariant`) and the Stage 3 wallet service layer (`wallet_service.py`: positive `earn`, negative `expire` with positive `WalletAllocation`, zero-credit earns omit ledger/lot inserts). FIFO `spend` allocation remains deferred to Milestone 3.

---

### 3.8 `credit_lots`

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

### 3.9 `wallet_allocations`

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

### 3.10 `idempotency_records`

Stores completed mutation results keyed by `(operation, idempotency_key)`. Replaying the same key with a matching `request_hash` returns the cached response; replaying with a different `request_hash` (changed payload or target resource) returns `HTTP 409 Conflict` (`IDEMPOTENCY_KEY_CONFLICT`).

- **7-Day Cache Retention & Write-Path Pruning:** Records persist with `expires_at = now_utc + 7 days` and are pruned (`expires_at <= now_utc`) only inside write transactions—never during `GET` / read-only paths. Persistence shares the caller's `BEGIN IMMEDIATE` transaction so failed mutations roll back cached responses atomically.
- **Permanent Ledger Key Protection vs. 7-Day Cache (Stage 3 Implemented):**
  - `idempotency_records` (7-day cache) stores complete canonical request fingerprints (`operation`, `target_resource_id`, normalized payload) and cached HTTP responses while retained, and is prunable after 7 days.
  - Permanent ledger-based earning idempotency applies to **positive earnings** only via `wallet_transactions` (`uq_wallet_tx_focus_session`, `uq_wallet_tx_idempotency`):
    - Same `(focus_session_id, idempotency_key)` after cache expiry replays `credited_seconds` from the existing `WalletTransaction` and returns `requested_reward_seconds = null`, `forfeited_seconds = null`, and `replayed = true` (explicitly representing unavailable historical request inputs as unknown rather than computing contradictory numbers from a retried call).
    - Cross-session key reuse raises `409 IDEMPOTENCY_KEY_CONFLICT`; same-session different-key retries raise `409 INVALID_STATE_TRANSITION`.
  - **Zero-Credit Permanent Idempotency Boundary:** Zero-credit earning operations intentionally do **not** create zero-value `wallet_transactions` or `credit_lots` rows. Consequently, no permanent ledger record reserves their idempotency key or earning identity after the 7-day `idempotency_records` response cache expires; their replay protection depends on the 7-day `idempotency_records` cache, and **Stage 5** must make successful focus-session completion terminal and persist its completion/idempotency state atomically in the same transaction so a completed session cannot be rewarded again after cache expiry.

| Column | SQLAlchemy Type | SQLite Type | Constraints | Notes |
| --- | --- | --- | --- | --- |
| `id` | `Uuid` | `CHAR(36)` | `PRIMARY KEY` | UUIDv4 |
| `operation` | `String(40)` | `VARCHAR(40)` | `NOT NULL` | e.g., `focus_complete`, `focus_review`, `entertainment_stop` |
| `idempotency_key` | `String(64)` | `VARCHAR(64)` | `NOT NULL` | Client UUID header |
| `request_hash` | `String(64)` | `VARCHAR(64)` | `NOT NULL` | SHA-256 of canonical request + target ID |
| `response_status` | `Integer` | `INTEGER` | `NOT NULL` | Cached HTTP status code |
| `response_body` | `Text` | `TEXT` | `NOT NULL` | Cached JSON response |
| `created_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | UTC |
| `expires_at` | `DateTime(timezone=True)` | `DATETIME` | `NOT NULL` | Retention window |

**Constraints & Indexes:**
- `UNIQUE (operation, idempotency_key)`

---

## 4. Wallet Ledger, Reward, Expiry & Legacy Overdraft History

### 4.1 Read-Only Balance Calculation (`GET` Paths)

`GET` endpoints **never** write to the database:

$$\text{available\_balance\_seconds} = \sum_{\substack{\text{status='active'} \\ \text{expires\_at} > \text{now\_utc}}} \text{credit\_lots.remaining\_seconds}$$

### 4.2 Expiry Materialization (Write Paths Only)

At the start of v0.1 wallet-mutating write transactions inside `BEGIN IMMEDIATE` (`wallet_service.materialize_expired_lots`). This is the current no-lease behavior; Milestone 3 adds the reservation-aware exception in §5.1:
1. Select `credit_lots` where `status = 'active'` and `expires_at <= now_utc` (ordered deterministically by `expires_at ASC, created_at ASC, id ASC`).
2. For each overdue lot with `remaining_seconds > 0`, append `wallet_transactions` (`expire`, `-lot.remaining_seconds`, `created_at = lot.expires_at`), append `wallet_allocations` (`seconds_deducted = lot.remaining_seconds`, `created_at = now_utc`), and set `lot.remaining_seconds = 0`, `lot.status = 'expired'`.
3. For any zero-remaining active overdue lot (`remaining_seconds == 0`), mark `lot.status = 'expired'` without creating zero-value transactions or allocations.

In Milestone 3, an overdue lot with an unsettled lease reservation must not be expired until the accepted lease report or audited recovery releases/settles that reservation (§5.1).

### 4.2.1 Accounting Reconciliation Identities

- **Materialized Ledger Balance:** $\sum \text{wallet\_transactions.amount\_seconds}$
- **Currently Available Balance:** $\sum \text{credit\_lots.remaining\_seconds}$ over `status = 'active' AND expires_at > now_utc AND remaining_seconds > 0`
- **Pre-materialization gap:** $\text{ledger\_balance} - \text{available\_balance} = \text{overdue active remaining\_seconds}$
- **Post-materialization:** $\text{ledger\_balance} - \text{available\_balance} = 0$, and across all lots (active, depleted, and expired) $\sum \text{wallet\_transactions.amount\_seconds} = \sum \text{credit\_lots.remaining\_seconds}$.

### 4.3 Focus Session Reward Calculation & Policy Versioning

1. **Pure Reward Calculation (`reward_service.calculate_reward`):**
   - Accepts arbitrary non-negative Python integers for `total_active_seconds` (persisted Stage 5 focus duration fields will enforce portable `0 <= value <= 2,147,483,647` bounds separately in Stage 5) and `RewardPolicyRules` (`1 .. 2,147,483,647`). Rejects booleans, non-integers, and negative durations.
   - `total_active_seconds < min_earning_interval_seconds` (default `60`) → `raw_reward_seconds = 0`, `threshold_met = False`.
   - `total_active_seconds >= min_earning_interval_seconds` → `raw_reward_seconds = (total_active_seconds * earn_ratio_numerator) // earn_ratio_denominator` (exact integer floor division).
2. **Policy Versioning & Immediate Reassignment (`PUT /api/v1/policy`):**
   - Identical policy submissions return `200 OK` with the existing active policy and execute zero DB writes.
   - Changed submissions execute atomically inside `BEGIN IMMEDIATE`: deactivate the current active policy, insert and flush the new active policy, reassign all non-terminal focus sessions (`active`, `paused`, `needs_review`) to the new `policy_id`, and insert `focus_session_policy_audits` entries with `sequence_number = MAX(sequence_number) + 1` (or `1`).
   - Terminal focus sessions (`completed`, `cancelled`), existing `wallet_transactions`, `credit_lots`, and lot `expires_at` values remain unchanged. Lowering `max_balance_seconds` below live balance is permitted without modifying existing lots; subsequent Stage 3 `earn_credits` calls clamp to available headroom.
3. **Stage 5 Focus Session Lifecycle, Recovery & Completion (`Implemented in Stage 5`):**
   - Lifespan startup recovery validates segment invariants (non-`active` sessions have zero open segments; `active` sessions have one open segment — failing clearly with `FocusRecoveryIntegrityError` on corruption) and moves open-segment `active` sessions into `needs_review` (`server_restart_open_segment`), preserving `paused` sessions.
   - `pause`, `complete`, and `cancel` enforce the 4-hour (`> 14,400`s) active-segment guard uniformly using Commit-Before-409 semantics (`needs_review` + closed segment + bounded baseline committed before raising `409 SESSION_NEEDS_REVIEW`), while valid-segment cumulative overflow (`> 2,147,483,647`) raises `422 VALIDATION_ERROR` and rolls back atomically.
   - On `complete` (from `active` or `paused`) and `/review` (`adjust_and_complete`), Stage 5 runs atomic 7-step settlement reusing `reward_service.calculate_reward()`, `wallet_service.earn_credits_in_tx()`, and `idempotency_service` (preserving terminal `status = 'completed'` protection even after the 7-day cache expires on zero-credit completions).

### 4.4 Legacy v0.1 Entertainment Stop Settlement (Superseded)

> **Historical only:** The following describes the superseded v0.1 stop-time overdraft design. It is not the Milestone 3 contract. Use ADR-011/012 and §5 for lease-based FIFO credit consumption and explicit extension debt.
>
> Inside an atomic `BEGIN IMMEDIATE` transaction on `stop`:
1. Check `idempotency_records`.
2. Materialize overdue expired lots.
3. Close any open `entertainment_session_segments` row and sum `total_active_seconds`.
4. Compute `available_balance = SUM(active non-expired credit_lots.remaining_seconds)`.
5. Compute `deducted = min(total_active_seconds, available_balance)` and `overdraft_seconds = max(0, total_active_seconds - deducted)`.
6. If `deducted > 0`, insert `spend` ledger transaction (`-deducted`) and deduct across `credit_lots` ordered by `expires_at ASC, created_at ASC`, writing `wallet_allocations`.
7. Close `entertainment_sessions` (`status = 'completed'`, `credits_deducted_seconds = deducted`, `overdraft_seconds = overdraft_seconds`). Wallet balance remains `>= 0`.

---

## 5. Milestone 3 Schema & Accounting Additions (Stages 3.1–3.2 Implemented; Stages 3.3–3.4 Planned)

> Stage 3.1 (`Migration 0005_wallet_fifo_and_lease_reservations`) implemented §5.1 reservation-aware wallet accounting and the core §5.5 persistence foundations. Stage 3.2 (`Migration 0006_debt_accounting_and_extensions`, merged via `PR #14`) implemented §5.2 (`entertainment_policies`), §5.4 (`entertainment_extension_requests`, `extension_authorizations`), `entertainment_session_leases.extension_authorization_id`, `entertainment_lease_reports.settled_debt` constraints, and §5.6 (`debt_lots`, `focus_reward_settlements`, `debt_repayment_allocations`), while enforcing downgrade refusals across all 8 Stage 3.2 artifact categories. §5.3 (`enforcement_enrollment_tokens`, `enforcement_devices`, `enforcement_targets`) and `device_id` lease evolution remain deferred to Stages 3.3–3.4. Existing `0001`–`0005` migrations remain unchanged.

### 5.1 Reservation-aware wallet accounting *(Implemented in Stage 3.1)*

The v0.1 read-only wallet calculation is extended for active entertainment leases:

- `available_balance_seconds` means spendable unreserved unexpired credit, not credit already promised to an unsettled lease.
- `reserved_balance_seconds` is the sum of all `'active'` `credit_lot_reservations` (`reserved_seconds`), including active reservations against overdue lots awaiting report settlement or audited recovery.
- For each eligible lot, `spendable_seconds = remaining_seconds - active_reserved_seconds`; it must never be negative.
- Wallet cap headroom (`earn_credits_in_tx`) uses `cap_occupied_seconds = S + A + O_unreserved` (`sum_all_lot_remaining_seconds` inside `BEGIN IMMEDIATE` after `materialize_expired_lots` at the same `resolved_now`), preserving `S + A + O_unreserved = ledger_balance_seconds = total_lot_remaining_seconds` so unresolved overdue reservations or unmaterialized overdue lots cannot artificially create earning headroom.
- The wallet GET remains strictly read-only. It exposes spendable and reserved amounts without issuing leases, reconciling reports, or materializing expiry.
- The mutually exclusive reconciliation identity is `S` (spendable unexpired unreserved credit) + `A` (all active reserved credit, including overdue) + `O_unreserved` (unreserved overdue credit awaiting materialization) = `ledger_balance_seconds` = `total_lot_remaining_seconds`.
- A reserved portion does not gain extra lifetime. Its lease ends no later than that lot's original `expires_at`; requests crossing lot expiry are rejected (never clamped). Expiry materialization skips any lot with an unsettled reservation until its lease report or audited recovery is finalized; after report settlement, unused reservation is released and any expired remainder is materialized atomically. A missing report transitions the lease to `unsettled_missing`, preserves reservations, and blocks new authorization.

### 5.2 Versioned `entertainment_policies` *(Implemented in Stage 3.2 — `Migration 0006`)*

Keep extension/lease limits separate from the existing focus reward policy (internal only in Stage 3.2 per `Q1`; no public GET/PUT routes).

| Column | Type | Constraints / Meaning |
|---|---|---|
| `id` | UUID | Primary key |
| `max_extension_seconds` | INTEGER | Default `900`; `1 .. 2,147,483,647` |
| `max_outstanding_debt_seconds` | INTEGER | Default `3600`; `1 .. 2,147,483,647` |
| `max_lease_seconds` | INTEGER | Default `30`; `1 .. 2,147,483,647`; initial lease ceiling |
| `is_active` | BOOLEAN | One active row, enforced by partial unique index `uq_entertainment_policies_single_active` (`WHERE is_active = 1`) |
| `created_at` | UTC datetime | Version creation timestamp |

Policy changes are versioned; each extension request and authorization retains the policy version used to validate it.

### 5.3 Device and target configuration *(Contract Frozen for Stages 3.3–3.4 — Not Implemented)*

**`enforcement_enrollment_tokens`** stores one-time enrollment-token verifiers:

- `id` (`token_id`); unique 64-char hex SHA-256 `token_verifier`; nullable `replaces_device_id` FK (**D4**); `created_at`; `expires_at`; nullable `redeemed_at`; nullable `redeemed_device_id` FK; `created_by`.
- A trusted owner-controlled local administrative bootstrap command generates the random token and displays it once; only its SHA-256 verifier is persisted. The token is single-use and short-lived.
- Redemption and device creation occur atomically in one `BEGIN IMMEDIATE` transaction (**D7**; no mandatory `Idempotency-Key`, never cached in `idempotency_records`); expired/redeemed tokens cannot enroll another device.

**`enforcement_devices`** stores one enrolled local agent per device:

- `id` UUID primary key; `display_name` (`VARCHAR(120)`, trimmed 1–120 chars); `credential_ciphertext` (`BLOB`, AES-256-GCM encrypted with an OS-protected master key outside SQLite per [ADR-018](../adr/ADR-018-device-hmac-and-ed25519-lease-signing.md)); `credential_key_id` (`VARCHAR(64)`); `credential_version`; nullable `replaced_device_id` FK (**D4**); `status` (`active` / `revoked`); `created_at`; `last_seen_at`; nullable `revoked_at`; nullable `revoke_reason` (`decommission` / `compromise`); `target_version`; `target_hash`.
- Revoked device rows are never reactivated; every re-enrollment creates a new `device_id` (**D4**). Owner-facing APIs and CLI recovery never expose plaintext secrets, `credential_ciphertext`, or `credential_key_id` (**D7**). The client stores the secret in Windows DPAPI.
- A revoked device cannot obtain or renew a lease.

**`enforcement_targets`** stores the user's explicit Windows application allowlist (paired with immutable `enforcement_target_snapshots`):

- `id`; `device_id` FK; `target_key` (executable/process identity); `display_name`; `enabled` flag; `force_terminate` opt-in; created/updated UTC timestamps.
- No window titles, browser URLs, document content, screenshots, keystrokes, messages, or other content fields are stored.
- Websites and browser content are outside Milestone 3.

### 5.4 Extension request and authorization records *(Implemented in Stage 3.2 — `Migration 0006`)*

**`entertainment_extension_requests`** is a non-binding quote record:

- `id`; `entertainment_session_id` FK; `policy_id` FK (`entertainment_policies`); `reward_policy_id` FK (`reward_policies`); `requested_seconds` (`1 .. 2,147,483,647`); `quoted_outstanding_debt_seconds` (`0 .. 2,147,483,647`); `quoted_productive_repayment_seconds` (`0 .. 2,147,483,647`); `idempotency_key` (`UNIQUE`); `created_at`; `expires_at` (`created_at < expires_at`).
- Creating a quote does not create debt, reserve normal wallet credit, or authorize extra time.

**`extension_authorizations`** is created only by the separate explicit confirmation:

- `id`; `request_id` FK `UNIQUE`; `entertainment_session_id` FK; `policy_id` FK; `approved_seconds` (`1 .. 2,147,483,647`, immutable); `consumed_seconds` (`>= 0`, `<= approved_seconds`); `released_seconds` (`>= 0`, `<= approved_seconds`); `status` (`active` | `consumed` | `released` | `revoked`); `idempotency_key` (`UNIQUE`); `confirmed_at`; nullable `released_at`; nullable `resolved_at`; nullable `revocation_reason`. Partial unique index `uq_ext_auth_single_active_per_session` (`WHERE status = 'active'`).
- Database `CHECK` (`ck_ext_auth_status_consistency`) enforces mutually exclusive state accounting:
  - `active`: `consumed_seconds < approved_seconds`, `released_seconds = 0`, `released_at IS NULL`, `resolved_at IS NULL`, `revocation_reason IS NULL`.
  - `consumed`: `consumed_seconds = approved_seconds`, `released_seconds = 0`, `released_at IS NULL`, `resolved_at IS NOT NULL`, `revocation_reason IS NULL`.
  - `released`: `consumed_seconds < approved_seconds`, `released_seconds = approved_seconds - consumed_seconds`, `released_at IS NOT NULL`, `resolved_at IS NOT NULL`, `revocation_reason IS NULL`.
  - `revoked`: `consumed_seconds < approved_seconds`, `released_seconds = approved_seconds - consumed_seconds`, `released_at IS NOT NULL`, `resolved_at IS NOT NULL`, `length(trim(revocation_reason)) >= 1`.
- The service enforces `<= max_extension_seconds` (`900`) and `outstanding_debt + active_exposure + approved_seconds <= max_outstanding_debt_seconds` (`3600`) inside `BEGIN IMMEDIATE`, and verifies `consumed_seconds == SUM(debt_lots.amount_seconds)` on every authorization mutation.

### 5.5 Sequential lease and report records *(Core Tables Implemented in Stage 3.1; Extension Auth FK & `settled_debt` Added in Stage 3.2 `Migration 0006`; Device Evolution Deferred to Stage 3.3)*

**`entertainment_session_leases`:**

- **Stage 3.1 (`Migration 0005`) + Stage 3.2 (`Migration 0006`):** `id`; `entertainment_session_id` FK; per-session `sequence_number` (`>= 1`); `entitlement_type` (`wallet` / `extension`); nullable `extension_authorization_id` FK (`extension_authorizations`, bound via `ck_lease_entitlement_auth_consistency`: `NULL` when `'wallet'`, `NOT NULL` when `'extension'`); `authorized_seconds` (`1 .. POSTGRES_INT32_MAX`); `status` (`active`, `unsettled_missing`, `settled`, `cancelled`); nullable unique partial `reservation_idempotency_key`; `issued_at`; `expires_at`; `created_at`; `updated_at`.
- Unique `(entertainment_session_id, sequence_number)` (`uq_entertainment_lease_session_seq`) and partial unique `uq_entertainment_lease_single_unsettled` (`WHERE status IN ('active', 'unsettled_missing')`) until Stage 3.3 adds `device_id` (`enforcement_devices` FK), target-policy hash, and evolves uniqueness per device/session.
- Lease duration is at most `30` seconds initially and must not cross the earliest reserved credit-lot expiry boundary (requests crossing expiry are rejected, never silently clamped).
- `wallet_transactions.entertainment_lease_id` (nullable FK to `entertainment_session_leases.id`) replaces `uq_wallet_tx_entertainment_session` with `uq_wallet_tx_entertainment_lease` (`WHERE entertainment_lease_id IS NOT NULL`), preserving legacy pre-`0005` rows and permitting multiple per-lease spend transactions per session.

**`credit_lot_reservations`:**

- `id`; `lease_id` FK; `credit_lot_id` FK; `reserved_seconds` (`1 .. POSTGRES_INT32_MAX`); `consumed_seconds` (`0`); `released_seconds` (`0`); `status` (`active`, `consumed`, `partially_consumed`, `released`); `created_at`; nullable `resolved_at`.
- `CHECK` constraints enforce `consumed_seconds = 0 AND released_seconds = 0 AND resolved_at IS NULL` when `status = 'active'`, and `consumed_seconds + released_seconds = reserved_seconds AND resolved_at IS NOT NULL` when resolved, plus status consistency.
- Unique `(lease_id, credit_lot_id)` (`uq_credit_lot_res_lease_lot`). Aggregate active reservations for a lot cannot exceed its `remaining_seconds`. Reservation rows do not mutate original lot `expires_at` and are retained permanently (never deleted).

**`entertainment_lease_reports`:**

- `id`; `lease_id` FK `UNIQUE`; `reported_active_seconds` (`0 .. POSTGRES_INT32_MAX`, `<= authorized_seconds`); unique `idempotency_key`; `settlement_outcome` (`settled_spend`, `settled_zero`, `settled_debt`); nullable unique `wallet_transaction_id` FK; `reported_at`; `created_at`.
- `CHECK` (`ck_lease_reports_outcome_consistency`) updated in `Migration 0006` binds `reported_active_seconds = 0 <-> settled_zero <-> wallet_transaction_id IS NULL`, `reported_active_seconds > 0 <-> settled_spend <-> wallet_transaction_id IS NOT NULL`, and `reported_active_seconds > 0 <-> settled_debt <-> wallet_transaction_id IS NULL`, ensuring durable idempotency for `0s`, wallet-spend, and debt-grant reports.
- Wallet lease report: consumes reported seconds FIFO across the lease's active reservations, writes one `spend` `WalletTransaction` + `WalletAllocation` rows if `> 0`, resolves reservations, marks lease `settled`, and materializes overdue unreserved lots. Extension lease report: creates one `DebtLot` + updates `ExtensionAuthorization` if `> 0` (`settled_debt`), or records `settled_zero` if `0`. Missing reports (`unsettled_missing`) block subsequent leases until late valid settlement or Stage 3.3 audited recovery and never create debt.

### 5.6 Debt and focus reward settlement records *(Implemented in Stage 3.2 — `Migration 0006`)*

**`debt_lots`** are immutable grants of debt created from accepted extension lease reports:

- `id`; `extension_authorization_id` FK; `lease_report_id` FK `UNIQUE` (`uq_debt_lots_lease_report`); `amount_seconds` (`1 .. 2,147,483,647`); `created_at`. Index `ix_debt_lots_fifo` on `(created_at, id)`.

**`focus_reward_settlements`** records the single durable reward settlement for a completed focus session:

- `id`; `focus_session_id` FK `UNIQUE` (`uq_focus_reward_settlements_session`); `gross_reward_seconds`; `debt_repaid_seconds`; `wallet_requested_seconds`; `wallet_granted_seconds`; `cap_forfeited_seconds` (all `0 .. 2,147,483,647`); `created_at`.
- `CHECK` constraints enforce `gross_reward_seconds = debt_repaid_seconds + wallet_requested_seconds` (`ck_focus_reward_settlements_gross_split`) and `wallet_requested_seconds = wallet_granted_seconds + cap_forfeited_seconds` (`ck_focus_reward_settlements_wallet_split`).

**`debt_repayment_allocations`** is append-only:

- `id`; `settlement_id` FK; `debt_lot_id` FK; `seconds_repaid` (`1 .. 2,147,483,647`); `created_at`.
- Unique `(settlement_id, debt_lot_id)` (`uq_debt_repayment_alloc_settlement_lot`); index `ix_debt_repayment_alloc_lot` on `(debt_lot_id)`; repayment order is FIFO `(created_at ASC, id ASC)`. Fail-closed ledger reads raise `InternalError` if allocations ever exceed a lot or aggregate grants.
- Debt grants and repayments never create `wallet_transactions` rows. Only the post-debt remainder reaches `wallet_service.earn_credits_in_tx()` and `FocusSession.reward_seconds_granted` equals `wallet_granted_seconds`.

### 5.7 Atomic settlement boundaries

- Extension confirmation and authorization creation are atomic.
- Lease usage report, wallet reservation consumption/release or debt-lot creation, and idempotency response persistence are atomic.
- Focus reward calculation, FIFO debt allocations, wallet remainder earning/cap clamping, and `focus_reward_settlements` creation are atomic in the same `BEGIN IMMEDIATE` transaction.
- Repositories receive a `Session` and flush only; services own commits/rollbacks.
- Every new audit/ledger table is append-only at the application layer; no update/delete APIs are exposed for debt grants, repayment allocations, accepted lease reports, or settlements.

### 5.8 Existing `overdraft_seconds` compatibility

The existing `entertainment_sessions.overdraft_seconds` field is retained as a legacy v0.1 schema column for migration compatibility and historical records. New Milestone 3 sessions set it to `0`; it is not a debt balance and is never used to create debt. Enforcement overruns and missing reports are represented by separate lease/recovery audit records.

---

### 5.9 Multi-lease wallet ledger settlement (Milestone 3 migration required)

The current v0.1 schema has a unique partial index `uq_wallet_tx_entertainment_session`, which permits only one spend row per entertainment session. That is incompatible with incremental lease settlement and is superseded for Milestone 3.

- Add nullable `wallet_transactions.entertainment_lease_id` (`Uuid`, FK to `entertainment_session_leases(id)`).
- Add partial unique index `uq_wallet_tx_entertainment_lease` on `wallet_transactions(entertainment_lease_id)` where it is not null.
- In the Milestone 3 Alembic migration, drop `uq_wallet_tx_entertainment_session` so a single entertainment session can have multiple spend transactions. Keep `entertainment_session_id` as a non-unique FK for session history and aggregation.
- Each accepted normal-wallet lease report with `reported_active_seconds > 0` creates exactly one `spend` WalletTransaction (`amount_seconds = -reported_active_seconds`) linked to both `entertainment_session_id` and `entertainment_lease_id`.
- Create `wallet_allocations` for that transaction across the lease's reserved credit lots FIFO. The report, spend transaction, allocations, lot updates, reservation releases, and idempotency response commit atomically.
- A report with zero active seconds creates no zero-value spend transaction or allocation; it releases the entire reservation.
- Extension lease reports create debt lots only and do not create wallet transactions.
- The entertainment session's cumulative `credits_deducted_seconds` equals the sum of its accepted normal-lease spend transactions. The final `stop` reconciles the last lease; it does not create a duplicate aggregate spend.
- Preserve `uq_wallet_tx_focus_session`, `uq_wallet_tx_idempotency`, the earn/spend/expire sign invariant, and the nonzero transaction invariant. Historical v0.1 spend rows remain linked to their entertainment session after the session-level uniqueness index is dropped.

## 6. Related Decisions

See [ADR Index](../adr/README.md) (`ADR-002`, `ADR-003`, `ADR-004`, `ADR-006`, `ADR-008`, `ADR-010`, `ADR-011`, `ADR-012`, `ADR-013`).


## Stage 3.3 Schema Addendum (Migration 0007 Merged in PR #22; PR E–H Unimplemented)

The Migration `0007_stage_3_3_agent_commands_and_recovery` schema, command/event/recovery constraints (`ck_lease_recovery_audits_action`, `ck_lease_recovery_audits_target_action`, `ck_lease_recovery_audits_action_target_consistency`), lowercase 64-char hex SHA-256 CHECK constraints, device enrollment and provenance (`replaces_device_id` / `replaced_device_id`), target snapshot tables, historical-row compatibility, entity-existence FK boundary, and waiver accounting invariants are specified in [STAGE_3_3_DATABASE_ADDENDUM.md](STAGE_3_3_DATABASE_ADDENDUM.md). PR B (T1, `#22` @ `a230614`) and PR C (T2/T3, `#23` @ `b0cb31d`) are merged; PR D (T4 targets and session lifecycle) uses Migration `0007` verbatim (pending review/merge). Lease engine, commands, recovery, and integration (**PR E–H**) remain unimplemented and separately gated.
