# Tymora Testing Strategy

> **Verification Rule:** Never claim a test passed or functionality works unless the test was actually executed and its output was observed.

---

## 1. Test Pyramid (v0.1)

1. **Unit Tests (`backend/tests/unit/`):**
   - Reward calculation (`< 60s` → `0`, `>= 60s` exact active seconds × 2, `10,800s` max balance clamping).
   - Integer-second segment math and earliest-expiring-first allocation logic.
2. **Integration Tests (`backend/tests/integration/`):**
   - Real SQLite database (`WAL`, `foreign_keys = ON`, `busy_timeout`, Alembic migrations).
   - Focus sessions: `start`/`pause`/`resume`/`complete`/`cancel`, single non-terminal session (`409`), restart-with-open-segment & `> 4h` `needs_review` triggers, `paused` surviving restart, mandatory review note & `focus_session_review_audits` records.
   - Timed entertainment sessions: single non-terminal session (`409`), `start` with `0` balance (`409`), `pause`/`resume` exclusion, no `cancel` endpoint, `stop` overdraft settlement (`overdraft_seconds`, non-negative wallet balance).
   - Wallet ledger: multi-lot FIFO deduction, `48h` (`172,800s`) expiry, zero DB writes on `GET`, `409` idempotency payload mismatch.
3. **Security Tests (`backend/tests/api/test_security.py`):**
   - Spoofed `Host` (`403`), disallowed `Origin` (`403`), invalid `Sec-Fetch-Site` (`403`), missing `X-Tymora-Request` (`403`), CORS allowlist checks.
4. **End-to-End & Frontend Tests:**
   - Full workflow test (focus start → pause → resume → complete → wallet check → entertainment start → pause → resume → stop → ledger check) against local backend + `tsc --noEmit` + `npm run build` for `dashboard/`.

---

## 2. Recording Results

Every executed test run must be recorded in [TEST_RESULTS.md](../testing/TEST_RESULTS.md) with exact command, scope, and observed output.
