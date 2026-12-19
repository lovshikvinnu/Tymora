# Tymora Changelog

All notable user-facing changes to **Tymora** will be documented in this file.

---

## [Unreleased] — v0.1 Development

### Added
- **Milestone 1 (`FEAT-001` + `FEAT-002`):**
  - Validated Python `3.12.13` environment and pinned backend runtime (`backend/requirements.txt`) and dev/test (`backend/requirements-dev.txt`) dependencies.
  - Implemented backend core (`config`, `time`, `ids`, `logging`, `exceptions`, FastAPI app factory, `/api/v1/health`).
  - Implemented localhost security middleware (`Host`, `Origin`, `Sec-Fetch-Site`, `X-Tymora-Request` CSRF validation, strict CORS allowlist, browser vs local service separation).
  - Implemented synchronous SQLAlchemy 2.x SQLite `WAL` engine (`PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout`, `BEGIN IMMEDIATE` atomic transaction helper), all 10 v0.1 ORM models, and initial Alembic migration (`89e152c6d99e_initial_v0_1_schema`).
  - Added `ADR-010` (Focus & Entertainment Session Mutual Exclusion).
- Initialized Tymora repository structure and complete Documentation-First ecosystem (`docs/`).
