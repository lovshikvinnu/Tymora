# ADR-020: Standard-Library SQLite WAL Persistence for the Standalone Windows Agent

- **Decision ID:** ADR-020
- **Title:** Standard-Library SQLite WAL Persistence for the Standalone Windows Agent
- **Date:** 2026-12-26
- **Status:** proposed (Stage 3.4 Implementation Batch 01 — Slice G; does not alter ADR-002's backend architecture)
- **Related:** ADR-002, ADR-013, ADR-018, ADR-019; [Stage 3.4 Architecture](../planning/MILESTONE_3_STAGE_3_4_ARCHITECTURE.md)

## Context and Problem

The backend service uses synchronous SQLAlchemy 2.x and Alembic with SQLite WAL (`ADR-002`) for authoritative financial, session, device, and lease state. The Windows user-session enforcement agent (`windows_agent/`, `FEAT-103`) must remain strictly independent of `backend.app`, lightweight, zero-extra-dependency where practical, and capable of durable local persistence across restarts for:

1. Minimal non-secret agent metadata.
2. An append-only recovery journal.
3. A durable usage-report outbox enforcing one immutable report payload per lease and unique idempotency identity.

## Options Considered

1. **Reuse backend SQLAlchemy/Alembic stack inside `windows_agent/`:** Rejected because it pulls heavy ORM/migration runtime dependencies into a tiny user-space process, encourages accidental coupling with `backend.app`, and adds unnecessary startup/packaging overhead.
2. **Flat JSON files for local state/outbox:** Rejected because JSON lacks atomic multi-row transactions, WAL crash durability, reliable constraint enforcement (`PRIMARY KEY`, `UNIQUE`, `CHECK`), and append-only triggers.
3. **Python 3.12 standard-library `sqlite3` with `PRAGMA user_version` migrations and explicit `BEGIN IMMEDIATE`:** Selected.

## Decision Taken

1. Use Python 3.12 standard-library `sqlite3` (`isolation_level=None`) exclusively for the independent local agent database at `%LOCALAPPDATA%\Tymora\agent\agent.db`.
2. Enforce on every connection: `PRAGMA journal_mode = WAL`, `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout = 5000`, and `PRAGMA synchronous = FULL`.
3. Use explicit `BEGIN IMMEDIATE` write transactions with guaranteed rollback on error.
4. Manage local schema evolution via `PRAGMA user_version` inside `BEGIN IMMEDIATE` atomic migrations. Reject unknown future schema versions without modifying the database.
5. Enforce structural guarantees directly in SQLite:
   - `agent_metadata`: rejects credential/secret/token/private-key key names via `CHECK` constraint.
   - `recovery_journal`: append-only via `BEFORE UPDATE` and `BEFORE DELETE` triggers.
   - `report_outbox`: `PRIMARY KEY (lease_id)`, `UNIQUE (idempotency_key)`, acknowledgement timestamp consistency `CHECK`, and SQLite triggers prohibiting mutation of `(lease_id, idempotency_key, request_body, created_at)` or row deletion.
6. Preflight existing database files before opening and run `PRAGMA integrity_check` and `PRAGMA foreign_key_check`; preserve corrupt, empty, or truncated files byte-for-byte untouched and fail closed.
7. Restrict NTFS access to the current interactive user SID via `icacls` (not POSIX `chmod`).
8. Do not create wallet, credit-lot, extension, or debt tables in `agent.db`. Those belong exclusively to the backend (`ADR-002`, `ADR-011`, `ADR-012`).

## Reasoning

- Zero third-party runtime dependencies keeps the Windows agent small, auditable, and strictly decoupled from FastAPI/backend packages.
- `sqlite3` with `WAL`, `synchronous = FULL`, `BEGIN IMMEDIATE`, and triggers provides strong local crash durability and tamper-resistant payload immutability within a single-user database.
- `PRAGMA user_version` gives deterministic, zero-dependency, atomic schema versioning suitable for a compact 3-table local store.

## Consequences and Trade-Offs

- **Positive:** Completely standalone agent package, zero runtime dependencies, atomic crash-safe outbox, strict separation from backend database/ORM, and clear corrupt-DB preservation semantics.
- **Trade-off:** Migrations are written as explicit SQL statements in `tymora_agent/storage/migrations.py` rather than Alembic revisions. This ADR applies strictly to `windows_agent/` and does **not** alter `ADR-002` for the FastAPI backend.
