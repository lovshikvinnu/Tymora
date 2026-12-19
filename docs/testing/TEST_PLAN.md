# Tymora Test Plan (v0.1 Planned)

> **Status:** Planned — Automated tests will be written and executed as each v0.1 feature is implemented.

---

## Planned Test Suites

| Suite / Area | Feature ID | Key Test Cases | Target Location |
| --- | --- | --- | --- |
| DB Engine & Migrations | `FEAT-001` | `alembic upgrade head` & `downgrade`; `PRAGMA journal_mode == wal`; `PRAGMA foreign_keys == 1`; `PRAGMA busy_timeout`; unique/check constraints | `backend/tests/integration/test_database.py` |
| Host, Origin, CORS & CSRF | `FEAT-002` | Reject invalid `Host` (`403`); reject disallowed `Origin` (`403`); reject state-changing request missing CSRF check (`403`); allow valid proxy/same-origin requests | `backend/tests/api/test_security.py` |
| Focus Sessions & Segments | `FEAT-003` | `start` creates segment #1; `pause` closes segment; `resume` opens segment #2; paused time excluded; single non-terminal session returns `409`; interrupted session enters `needs_review`; `/review` resolves `needs_review`; `complete` rejects `needs_review` (`409`); manual sessions tagged `self_reported` | `backend/tests/integration/test_focus_sessions.py` |
| Reward Engine & Policy | `FEAT-004` | `59s` → `0` reward; `60s` → `120s`; `90s` → `180s`; cap clamping at `10,800s` (excess forfeited); `GET`/`PUT /api/v1/policy` preserves historical policy provenance | `backend/tests/unit/test_reward_engine.py` |
| Wallet Ledger, Lots & Expiry | `FEAT-005` | Multi-lot FIFO (`expires_at ASC`); `48h` (`172,800s`) boundary expiry; expired lots cannot be spent; `GET /api/v1/wallet` writes zero DB rows; duplicate `Idempotency-Key` replay vs `409` payload mismatch; ledger sum invariant | `backend/tests/integration/test_wallet_ledger.py` |
| Timed Entertainment Sessions | `FEAT-006` | `start` fails with `409` if balance `<= 0`; `stop` computes server UTC duration and deducts FIFO; idempotent `stop`; overdraft behavior per `PD-001` | `backend/tests/integration/test_entertainment_sessions.py` |
| Dashboard Frontend | `FEAT-007` | `tsc --noEmit`; `npm run build`; Vite `/api` proxy smoke test; no hardcoded secrets in bundle | `dashboard/` |
