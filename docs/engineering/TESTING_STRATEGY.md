# Tymora Testing Strategy

> **Verification Rule:** Never claim a test passed unless it was actually executed after the final edit and its output was observed.

---

## 1. Test Pyramid (v0.1)

1. **Unit Tests (`backend/tests/unit/`):**
   - Pure reward math (`< 60s` threshold → `0`, `>= 60s` exact active seconds × 2, `10,800s` max balance cap clamping).
   - Integer-second elapsed duration calculations and earliest-expiring-first lot allocation logic.
2. **Service & Repository Integration Tests (`backend/tests/integration/`):**
   - Real SQLite database (with `WAL`, `foreign_keys = ON`, `busy_timeout`, and Alembic migrations applied).
   - Focus session lifecycle (`start`, `pause`, `resume`, `complete`, `cancel`), single non-terminal session enforcement (`409`), `focus_session_segments` accuracy, and `needs_review` recovery review.
   - Timed entertainment session lifecycle (`start`, `stop`), FIFO credit lot deduction, `48h` expiry boundary (`expires_at <= now`), and ledger invariant verification.
   - Read-only `GET` endpoint assertion (confirming zero DB writes on `GET /api/v1/wallet`).
   - Idempotency key replay (identical payload returns cached response; mismatched payload returns `HTTP 409`).
3. **API & Security Tests (`backend/tests/api/`):**
   - `httpx` / FastAPI `TestClient` tests verifying status codes, error envelopes, `Host`/`Origin` validation, restricted CORS, and CSRF rejection on state-changing requests.
4. **Frontend Build & Smoke Verification (`dashboard/`):**
   - `tsc --noEmit` and `npm run build` clean exit.

---

## 2. Recording Results

All executed test runs must be recorded honestly (command, scope, pass/fail counts, date) in [TEST_RESULTS.md](../testing/TEST_RESULTS.md).
