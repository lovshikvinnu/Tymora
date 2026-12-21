# Tymora Testing Strategy

> **Verification Rule:** Never claim a test passed or functionality works unless the test was actually executed and its output was observed.

---

## 1. Test Pyramid (v0.1)

Implemented backend suites under `backend/tests/` (`245` tests total as of Milestone 2 Stage 6; see [TEST_RESULTS.md](../testing/TEST_RESULTS.md) for the exact latest run breakdown):
- `test_core.py` (`36`), `test_database.py` (`19`), `test_lifespan_and_dependencies.py` (`11`), `test_idempotency.py` (`16`), `test_security.py` (`22`), `test_wallet.py` (`32`), `test_reward_engine.py` (`40`), `test_policy.py` (`34`), `test_focus_sessions.py` (`29`), `test_milestone2_integration.py` (`6`).

Upcoming Milestone 3 domain/E2E coverage (Stages 3.1–3.5; Stage 0 accepted 2026-12-20 in `ADR-011`–`ADR-013`; Stage 3.1 authorized 2026-12-21 post-PR `#11` merge, Stages 3.2+ gated per stage; not implemented yet):
1. **Wallet FIFO & Reservations (Stage 3.1):** Deterministic earliest-expiring-first spending, lease reservations (`spendable = remaining - reserved`), reservation-aware expiry materialization, and read-only wallet summaries.
2. **Extensions, Debt & Controlled Entertainment (Stages 3.2–3.3):** Explicit quote + confirmation (`900s`/`3,600s` caps), separate non-expiring debt lots, FIFO focus-reward debt repayment before wallet cap, bounded `<= 30s` leases, per-lease spend transactions, `ADR-010` mutual exclusion, and missing-report recovery.
3. **Windows Enforcement Agent & Dashboard (Stages 3.4–3.5):** Per-device enrollment/revocation, least-privilege app allowlist cutoff, fail-closed outage behavior, plus full local workflow and `tsc --noEmit` + `npm run build` for `dashboard/`.

---

## 2. Recording Results

Every executed test run must be recorded in [TEST_RESULTS.md](../testing/TEST_RESULTS.md) with exact command, scope, and observed output.
