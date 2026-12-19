# ADR-002: Synchronous SQLAlchemy 2.x, SQLite WAL Mode, and Python 3.12 Baseline

- **Decision ID:** ADR-002
- **Title:** Synchronous SQLAlchemy 2.x, SQLite WAL Mode, and Python 3.12 Baseline
- **Date:** 2026-12-19
- **Status:** accepted

## Context and Problem

Tymora v0.1 uses SQLite for initial persistence with strict transactional correctness for wallet mutations and Alembic schema migrations, with a possible future migration to PostgreSQL. Additionally, the host machine has Python 3.14.5 installed globally, where third-party binary wheel support may lag.

## Options Considered

1. **Async SQLAlchemy + `aiosqlite`** with `async def` FastAPI endpoints.
2. **Raw `sqlite3` SQL queries** without ORM/Alembic.
3. **Synchronous SQLAlchemy 2.x + SQLite (`WAL`, `foreign_keys=ON`, `busy_timeout`) + Alembic** on a **Python 3.12** baseline.

## Decision Taken

Use **synchronous SQLAlchemy 2.x** (`sqlite3` DBAPI) with Alembic migrations, configuring every SQLite connection with `PRAGMA journal_mode = WAL`, `PRAGMA foreign_keys = ON`, and `PRAGMA busy_timeout`. Standardize on **Python 3.12** as the supported runtime baseline rather than assuming Python 3.14 compatibility for all dependencies.

## Reasoning

- Synchronous SQLAlchemy avoids `aiosqlite` / `greenlet` edge cases with SQLite write locking while FastAPI safely executes `def` endpoints in its worker threadpool.
- `WAL` mode improves concurrent read/write behavior, `foreign_keys = ON` prevents orphaned ledger references, and `busy_timeout` mitigates transient lock contention.
- SQLAlchemy 2.x + Alembic provides a clean migration path to PostgreSQL later.
- Python 3.12 ensures broad prebuilt wheel availability across FastAPI, Pydantic, and SQLAlchemy dependencies.

## Consequences and Trade-Offs

- **Positive:** Predictable transactional behavior (`BEGIN IMMEDIATE` for wallet writes), reliable dependency installation, and straightforward debugging.
- **Trade-off:** Developers must create virtual environments with Python 3.12 explicitly (`py -3.12 -m venv .venv`) if a newer Python (e.g., 3.14) is installed system-wide.
