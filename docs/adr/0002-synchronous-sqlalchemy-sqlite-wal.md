# ADR-0002: Synchronous SQLAlchemy 2.x with SQLite WAL Mode and Python 3.12 Baseline

- **Status:** Accepted
- **Date:** 2026-12-19

## Context

Tymora v0.1 targets single-user local execution on SQLite with strict transactional correctness for wallet mutations, while maintaining a clean migration path to PostgreSQL if needed later. Additionally, the host machine has Python 3.14.5 installed globally, where third-party binary wheel support may lag.

## Decision

1. **Synchronous SQLAlchemy 2.x:** Use standard synchronous SQLAlchemy 2.x with Python's built-in `sqlite3` DBAPI (`def` FastAPI routes executed in FastAPI's threadpool) rather than `aiosqlite` / async ORM.
2. **SQLite Pragmas on Every Connection:**
   - `PRAGMA journal_mode = WAL;` for concurrent read/write resilience.
   - `PRAGMA foreign_keys = ON;` to enforce referential integrity.
   - `PRAGMA busy_timeout = 5000;` (configurable) to reduce transient lock errors.
3. **Transactional Discipline:** Manage migrations with Alembic and execute wallet/session state mutations inside explicit atomic transactions (`BEGIN IMMEDIATE` on SQLite write transactions).
4. **Python 3.12 Baseline:** Standardize on **Python 3.12** as the initial supported runtime baseline rather than assuming Python 3.14 compatibility across all dependencies.

## Consequences

- Eliminates async SQLite driver/greenlet complexity while preserving clean SQLAlchemy 2.x patterns compatible with PostgreSQL later.
- Local developers should use a Python 3.12 virtual environment (`py -3.12 -m venv .venv`).
