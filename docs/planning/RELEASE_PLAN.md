# Tymora Release Plan

---

## 1. Documentation & Quality Release Gate

Per Tymora's permanent engineering governance, no milestone or release is complete until:

1. Code implementation is complete for all targeted features.
2. Automated tests are executed and actual results are recorded in [TEST_RESULTS.md](../testing/TEST_RESULTS.md).
3. Affected architecture, API, database, implementation status, changelog, and feature log docs are updated.
4. Known issues are recorded in [KNOWN_ISSUES.md](../testing/KNOWN_ISSUES.md).
5. [CURRENT_HANDOFF.md](../handoffs/CURRENT_HANDOFF.md) is updated.

---

## 2. Release v0.1 — Core Backend, Controlled Entertainment, Windows Cutoff & Dashboard

### Scope Included (`Approved`)
- `FEAT-001` through `FEAT-007` plus the Windows desktop-app enforcement subset `FEAT-103` (see [FEATURE_BACKLOG.md](FEATURE_BACKLOG.md) and [MILESTONE_3_STAGE_0_ARCHITECTURE_REVIEW.md](MILESTONE_3_STAGE_0_ARCHITECTURE_REVIEW.md))

### Scope Explicitly Excluded (Post-Milestone 3)
- Automatic Windows/browser activity telemetry (`FEAT-101`, `FEAT-102`), website/browser blocking (`FEAT-106`), Android app (`FEAT-104`), full offline sync (`FEAT-105`), automatic classification, and advanced analytics.

### Implementation Milestones
1. **Milestone 1 (`FEAT-001` + `FEAT-002`, Complete):** Python `3.12` venv + pinned `requirements.txt`/`requirements-dev.txt`, SQLite WAL + Alembic initial schema, Host/Origin/Sec-Fetch-Site/`X-Tymora-Request` security middleware.
2. **Milestone 2 (`FEAT-003` + `FEAT-004` + partial `FEAT-005`, Complete):** Focus sessions, segments, restart/>4h recovery review + audit records, reward calculation & policy API, wallet earning, expiry materialization, and read-only wallet APIs.
3. **Milestone 3 (`FEAT-005` completion + `FEAT-006` + `FEAT-103` + `FEAT-007`, Stage 0 `PR #11`, Stage 3.1 `PR #12`, Stage 3.2 `T1`–`T6` `PRs #14`–`#19`, Stage 3.3 Architecture Baseline `PR #20`, and Stage 3.3 PR A–G `PRs #21`–`#27` Merged; PR H T8 Merged (`948e5dd`); Stages 3.4–3.5 Unimplemented & Per-Stage Gated):**
   - **Stage 3.1 (Complete — Merged via PR `#12` @ `ebeda64`):** Wallet FIFO spending, lease reservations, trusted issuance timestamps, `S + A + O_unreserved` cap headroom, durable `0s` settlement, `Migration 0005`, and read-only `GET /api/v1/wallet` extensions (`262` passing local backend tests; no GitHub Actions CI configured).
   - **Stage 3.2 (Complete — Merged `T1`–`T6` via PRs `#14`–`#19` @ `be07da5`):** `Migration 0006`, `EntertainmentPolicy` (`900/3600/30`) bootstrap, explicit extension quotes (`POST /api/v1/extension-requests`) & confirmations (`POST /api/v1/extension-requests/{request_id}/confirm`), non-expiring `DebtLot` & `DebtRepaymentAllocation` accounting, atomic FIFO debt repayment + overflow rollback during focus settlement, and read-only `GET /api/v1/debt` + `GET /api/v1/debt/transactions` ([MILESTONE_3_STAGE_2_ARCHITECTURE.md](MILESTONE_3_STAGE_2_ARCHITECTURE.md); `324` passing local backend tests).
   - **Stage 3.3 (PR A–G Merged; PR H T8 Integration & Release Gate Merged (`948e5dd`)):** Architecture baseline merged (`PR #20` @ `11798bc`). PR A–G (`#21`–`#27`, latest `f91ec9f`) are merged into `main`, delivering frozen contracts (**D1–D7**, `ADR-014`–`ADR-018`), Migration `0007`, enrollment & cryptography, targets & session lifecycle, sequential lease engine, durable Pause/Stop commands, and recovery waiver + periodic reconciler + read-only startup integrity scans (#1–#13). PR H (#28, T8) merged as `948e5dd`; completes four cross-component integration tests and release/security audit (`502` local backend tests; no GitHub Actions CI configured).
   - **Stage 3.4 (Gated — Unimplemented):** Least-privilege Windows desktop-app enforcement agent (`FEAT-103`, `ADR-013`).
   - **Stage 3.5 (Gated — Unimplemented):** Vite + React + TypeScript + Tailwind dashboard (`FEAT-007`) with proxy, committed `package-lock.json`, wallet/debt/extension/app-config UX, and E2E verification.

### Exit Criteria for v0.1 Tag
- All v0.1 unit, integration, security, agent-boundary, and E2E tests pass and are recorded in [TEST_RESULTS.md](../testing/TEST_RESULTS.md).
- Clean Alembic upgrade from empty SQLite DB (`alembic upgrade head`).
- `dashboard/` builds cleanly (`npm run build`) with `package-lock.json` committed and zero embedded secrets.
- `IMPLEMENTATION_STATUS.md`, `FEATURE_LOG.md`, `CHANGELOG.md`, and `CURRENT_HANDOFF.md` updated for `v0.1.0`.
