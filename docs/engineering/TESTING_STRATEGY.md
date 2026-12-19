# Tymora Testing Strategy

> **Verification Rule:** Never claim a test passed or functionality works unless the test was actually executed and its output was observed.

---

## 1. Test Pyramid (v0.1)

Implemented backend suites under `backend/tests/` (`98` tests total as of Milestone 2 Stage 2):
- `test_core.py` (`36`): Settings defaults/overrides, synchronous SQLite URL validation, UTC/UUID helpers.
- `test_database.py` (`13`): SQLite `WAL`/`foreign_keys`/`busy_timeout` pragmas, `BEGIN IMMEDIATE` concurrency, constraints, Migration `0002` populated/invalid-data/offline checks, `env.py` FK lifecycle.
- `test_lifespan_and_dependencies.py` (`11`): FastAPI lifespan engine lifecycle & disposal, `RewardPolicy` startup seeding & failure modes, `app.state` DB dependencies (`get_db_engine`, `get_session_factory`, `get_db_session`).
- `test_idempotency.py` (`16`): UUIDv4 key validation, deterministic SHA-256 request fingerprinting, replay/conflict detection, 7-day boundary pruning, transaction rollback atomicity.
- `test_security.py` (`22`): `Host`, `Origin`, `Sec-Fetch-Site`, `X-Tymora-Request` CSRF, deny-by-default methods (`405`), CORS, trusted local services.

Upcoming v0.1 domain/E2E coverage (Milestone 2 Stages 3–6 & Milestones 3–4):
1. **Reward & Wallet Services (Stages 3–4):** Reward math (`< 60s` → `0`, `>= 60s` × 2, `10,800s` cap clamping), write-path expiry materialization, policy versioning & cap guards.
2. **Focus & Entertainment Lifecycle (Stage 5 & Milestone 3):** Segment accounting, restart/>4h recovery, review audits, overdraft settlement, `ADR-010` mutual exclusion.
3. **End-to-End & Frontend Tests (Milestone 4):** Full workflow against local backend + `tsc --noEmit` + `npm run build` for `dashboard/`.

---

## 2. Recording Results

Every executed test run must be recorded in [TEST_RESULTS.md](../testing/TEST_RESULTS.md) with exact command, scope, and observed output.
